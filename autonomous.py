"""Laptop controller for a bounded Mago/Drama/ACE production run."""
from __future__ import annotations

import hashlib
import json
import msvcrt
import re
import subprocess
import time
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageFont

from adapters import ComfyAdapter, StageBlocked, request
from codex_qa import review_batch
from imagegen_adapter import ImageGenAdapter
from models import Reference, VOICES
from remote_worker import RemoteWorker, sha
from state import Journal, choose_reference
from vision import Review, inspect_sheet, material_findings, review_shot

HERE = Path(__file__).resolve().parent
PILOT = HERE.parent / "projects/olympus_local_pilot"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class Progress:
    def __init__(self, root):
        self.root = root
        self.last = 0
        self.message = ""
        self.info = {}

    def report(self, stage, message, done=None, total=None):
        self.info = {"run_id": self.root.name, "status": "running", "stage": stage,
                     "message": message, "simulated": False}
        if total is not None:
            self.info.update(done=done, total=total, percent=round(100 * done / max(1, total)))
            message = f"{message} — {done} из {total} ({self.info['percent']}%)"
        self.message = message
        write(self.root / "status.json", self.info)
        with (self.root / "production_events.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"timestamp": time.time(), **self.info}, ensure_ascii=False) + "\n")
        print(message, flush=True)
        self.last = time.monotonic()

    def heartbeat(self):
        if self.message and time.monotonic() - self.last >= 45:
            print(self.message + " · в работе", flush=True)
            self.last = time.monotonic()


def command(args, timeout=600):
    result = subprocess.run([str(x) for x in args], capture_output=True, timeout=timeout)
    if result.returncode:
        raise StageBlocked(result.stderr.decode("utf-8", "replace")[-950:])
    return result


class Pipeline:
    def __init__(self, root, brief, script, endpoints):
        self.root, self.brief, self.script = root, brief, script
        self.ollama, self.comfy = endpoints["ollama"], endpoints["comfy"]
        self.progress = Progress(root)
        self.worker = RemoteWorker(root, self.progress)
        self.journal = Journal(root / "worker.sqlite", scope=self.worker.run_id)
        self.engine = ComfyAdapter(self.journal, self.comfy)
        from native_qwen import NativeQwen
        self.qwen_endpoint = NativeQwen(self.worker, self.engine) if brief.assembly == "comfy" else self.ollama
        self.imagegen = ImageGenAdapter(root, self.journal, brief.imagegen_limit, effort=brief.codex_effort)
        self.ffmpeg = HERE / "win32/ffmpeg.exe"
        self.ffprobe = HERE / "win32/ffprobe.exe"
        self.duration = sum(shot.duration for shot in script.shots)
        settings = root / "resolved_settings.json"
        self.legacy = settings.is_file() and "qa_backend" not in read(settings)["brief"]

    def batch_review(self, key, entries):
        return review_batch(self.root, self.journal, self.brief.cloud_qa_limit,
                            self.brief.codex_effort, key, entries, self.ffmpeg)

    def media_info(self, file):
        return json.loads(command([self.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", file]).stdout)

    def write_reference(self, image, text, dest):
        with Image.open(image) as base:
            canvas = base.convert("RGB")
        draw_caption(canvas, text)
        canvas.save(dest)
        return dest

    def wait_gpu(self, release=True):
        end = time.monotonic() + 1800
        while time.monotonic() < end:
            queue = request(self.comfy, "/queue")
            ollama_busy = self.brief.assembly != "comfy" and request(self.ollama, "/api/ps")["models"]
            if not (queue["queue_running"] or queue["queue_pending"] or ollama_busy):
                if release:
                    request(self.comfy, "/free", {"unload_models": True, "free_memory": True})
                    time.sleep(2)
                return
            self.progress.heartbeat()
            time.sleep(5)
        raise StageBlocked("GPU не освободилась. Текущие задания не прерывались.")

    def asset_plan(self, cast):
        mapping = {}
        values = {r.id: r for r in self.script.references}
        for planned, rendered in zip(self.script.shots, cast["shots"]):
            tags = {token for tokens in rendered.get("tags", {}).values() for token in tokens}
            references = [values[ref] for ref in planned.reference_ids if values[ref].exact_text]
            if planned.screen_text and not references:
                references = [Reference(id=planned.id + "_text", role=planned.subject,
                                        reason=planned.environment, exact_text=planned.screen_text)]
            for ref in references:
                def normalized(text):
                    return re.sub(r"[\W_]", "", text.lower())
                keys = [x["token"] for x in cast["assets"] if x["token"] in tags
                        and (normalized(ref.id) == normalized(x["token"])
                             or normalized(ref.role) == normalized(x["name"]))]
                if not keys and len(tags) == 1:
                    keys = list(tags)
                token = keys[0] if len(keys) == 1 else None
                if token and token in mapping and mapping[token].exact_text != ref.exact_text:
                    token = None
                if token:
                    mapping[token] = ref
                else:
                    # An ambiguous Mago cast can still use an exact-text overlay without
                    # assigning the wrong asset to the production timeline.
                    image = self.reference(ref, None, ())
                    write(self.root / f"text_reference_{ref.id}.json", {"file": str(image), "shot": planned.id})
        return mapping

    def reference(self, ref, asset, inputs):
        context = f"{self.brief.style}. {ref.role}. {ref.reason}."
        if asset:
            context += f" Subject: {asset['name']}. {asset.get('description', '')[:350]}."
        if ref.exact_text:
            context += f' Include exactly this visible text: "{ref.exact_text}". Keep every glyph legible.'
        else:
            context += " Fix the subject layout and geometry shown in the latest attempt. No lettering."
        key = ("text_" if ref.exact_text else "repair_") + ref.id
        return self.imagegen.request(key, context[:850], inputs)

    def prepare_assets(self, cast):
        if self.brief.qa_backend == "codex":
            return self.prepare_assets_batch(cast)
        overrides = self.asset_plan(cast)
        keys = [x for x in cast["assets"] if x.get("enabled", True)]
        count = len(keys)
        self.progress.report("assets", "Готовлю ассеты", 0, count)
        for index, asset in enumerate(keys, 1):
            token = asset["token"]
            ref = overrides.get(token) or Reference(id=f"asset_{index:03d}", role=asset["name"],
                                                     reason=asset.get("description", ""))
            scores = []
            inputs = ()
            for attempt in (1, 2, 3):
                route = choose_reference(ref, scores)
                payload = {"token": token, "attempt": attempt}
                if route.startswith("imagegen:"):
                    why = "точная надпись" if ref.exact_text else "две неудачные локальные генерации"
                    self.progress.report("assets", f"ImageGen: {asset['name']} · {why}", index-1, count)
                    image = self.reference(ref, asset, inputs)
                    # Preserve the generated image and add exact lettering to the imported
                    # copy when a shot needs a literal label.
                    if ref.exact_text:
                        image = self.write_reference(image, ref.exact_text, image.with_name("exact_reference.png"))
                    payload["reference"] = self.worker.upload_reference(image)
                    payload["reference_only"] = not ref.exact_text
                key = f"asset_{index:03d}_{attempt}"
                generated = self.worker.call("asset", key, payload)
                with Image.open(generated["path"]) as sample:
                    sample.verify()
                if not ref.exact_text:
                    self.record_asset_history(generated["path"])
                score_path = generated["path"].with_name("review.json")
                if payload.get("reference") and not self.legacy:
                    score = None
                elif score_path.exists():
                    score = read(score_path)["score"]
                else:
                    self.wait_gpu()
                    result = inspect_sheet(self.ollama, generated["path"],
                        "This is one reference image, not a video. Score the usability of the subject, clean shapes and absence of stray text. Minor stylistic variation is acceptable.",
                        str(asset.get("prompt") or asset["name"])[:700], "asset")
                    score = result.score
                    write(score_path, result.model_dump())
                if score is not None:
                    scores.append(score)
                inputs = (generated["path"],)
                retry = not payload.get("reference") and score <= 7 and attempt < 3
                write(generated["path"].with_name("decision.json"), {
                    "token": token, "attempt": attempt, "asset_id": generated.get("asset_id"),
                    "route": route, "reference": payload.get("reference"),
                    "score": score, "regenerate": retry,
                })
                if not retry:
                    break
            self.progress.report("assets", "Ассеты готовы", index, count)

    def prepare_assets_batch(self, cast):
        overrides = self.asset_plan(cast)
        assets = [asset for asset in cast["assets"] if asset.get("enabled", True)]
        records = {}
        self.progress.report("assets", "Генерирую первый комплект ассетов", 0, len(assets))

        def generate(key, attempt, asset, reference=None, prompt="", inputs=()):
            token = asset["token"]
            payload = {"token": token, "attempt": attempt}
            if prompt:
                payload["prompt"] = prompt.strip()
            if reference:
                image = self.reference(reference, {**asset, "description": prompt or asset.get("description", "")}, inputs)
                if reference.exact_text:
                    image = self.write_reference(image, reference.exact_text, image.with_name("exact_reference.png"))
                payload.update(reference=self.worker.upload_reference(image), reference_only=not reference.exact_text)
            path = self.worker.call("asset", f"{key}_{attempt}", payload)["path"]
            with Image.open(path) as image:
                image.verify()
            if not (reference and reference.exact_text):
                self.record_asset_history(path)
            write(path.with_name("generation.json"), {"token": token, "attempt": attempt,
                  "prompt": prompt or asset.get("prompt"), "reference": bool(reference)})
            return {"id": key, "path": path, "subject": asset["name"],
                    "prompt": prompt or asset.get("prompt") or asset.get("description", "")}

        initial = []
        for index, asset in enumerate(assets, 1):
            key = f"asset_{index:03d}"
            records[key] = asset
            supplied = overrides.get(asset["token"])
            entry = generate(key, 1, asset, supplied)
            if not supplied:
                initial.append(entry)
            self.progress.report("assets", "Первые версии ассетов готовы", index, len(assets))

        self.progress.report("asset_qa", "Codex: проверяю комплект ассетов")
        reviewed = self.batch_review("assets_initial", initial)
        second = []
        for entry in initial:
            key = entry["id"]
            review = reviewed[key]
            write(entry["path"].with_name("review.json"), review.model_dump())
            if review.score <= 7:
                self.progress.report("assets", f"Перегенерирую ассет: {entry['subject']}")
                second.append(generate(key, 2, records[key], prompt=review.revised_prompt))

        if second:
            self.progress.report("asset_qa", "Codex: проверяю только исправленные ассеты")
        reviewed = self.batch_review("assets_second", second) if second else {}
        for entry in second:
            key = entry["id"]
            review = reviewed[key]
            write(entry["path"].with_name("review.json"), review.model_dump())
            if review.score <= 7:
                self.progress.report("assets", f"ImageGen: референс для третьей попытки · {entry['subject']}")
                ref = Reference(id=key, role=entry["subject"], reason=review.reason)
                generate(key, 3, records[key], ref, review.revised_prompt, (entry["path"],))

    def record_asset_history(self, path):
        output = path.with_name("comfy_history.json")
        if output.is_file():
            return
        digest = sha(path)
        try:
            with urlopen(self.comfy + "/history?max_items=12", timeout=15) as stream:
                history = json.load(stream)
            for prompt_id, job in reversed(tuple(history.items())):
                images = [image for result in job.get("outputs", {}).values()
                          for image in result.get("images", [])]
                for image in images:
                    query = urlencode({field: image[field] for field in ("filename", "subfolder", "type")})
                    try:
                        with urlopen(self.comfy + "/view?" + query, timeout=8) as stream:
                            compared = hashlib.sha256(stream.read(32 * 1024 * 1024)).hexdigest()
                    except OSError:
                        continue
                    if compared == digest:
                        write(output, {prompt_id: job})
                        return
        except (OSError, ValueError, KeyError):
            # Mago's own job receipt still identifies the selected asset.
            return

    def render_take(self, i, binding, attempt, fix=""):
        if "plan" in binding:
            return self.direct.take(i, binding, attempt, fix)
        key = f"shot_{i+1:03d}_{attempt}"
        result = self.worker.call("shot", key, {
            "index": i, "timeline_id": binding["timeline_id"], "fix": fix,
        })
        duration = float(self.media_info(result["path"])["format"]["duration"])
        command([self.ffmpeg, "-v", "error", "-xerror", "-i", result["path"], "-map", "0:v:0", "-f", "null", "-"])
        receipt_file = self.root / "mago_receipts" / key / "result.json"
        receipt = read(receipt_file) if receipt_file.is_file() else {}
        steps = [step for plan in receipt.get("new_mago_plans", {}).values()
                 for step in plan.get("steps", [])]
        context = next(((step.get("result") or {}).get("raw_video_prompt") for step in steps
                        if step.get("tool_name") == "shot_context"), None)
        render_prompt = next(((step.get("result") or {}).get("prompt") for step in steps
                              if step.get("tool_name") == "submit_video_render"), None)
        history_file = result["path"].with_name("comfy_history.json")
        if render_prompt and not history_file.is_file():
            try:
                with urlopen(self.comfy + "/history?max_items=100", timeout=20) as stream:
                    history = json.load(stream)
                matches = {key: job for key, job in history.items()
                           if json.dumps(render_prompt) in json.dumps(job.get("prompt"))}
                if len(matches) == 1:
                    write(history_file, matches)
            except (OSError, ValueError):
                pass
        starts = re.findall(r"\[Shot \d+\]\s*\(([\d.]+)\s*[-–]", context or binding.get("video_prompt", ""))
        cuts = tuple(float(value) for value in starts if 0 < float(value) < duration)
        return result, duration, cuts

    def render(self, cast):
        if self.brief.qa_backend == "codex":
            return self.render_batch(cast)
        selected, details = [], []
        count = len(self.script.shots)
        self.progress.report("render", "Рендер: завершено сцен", 0, count)
        for i, (shot, binding) in enumerate(zip(self.script.shots, cast["shots"])):
            self.progress.report("render", f"Рендер сцены {i+1}/{count}", i, count)
            fix = ""
            for attempt in (1, 2):
                result, duration, cuts = self.render_take(i, binding, attempt, fix)
                self.wait_gpu()
                try:
                    qa = review_shot(self.ollama, self.ffmpeg, result["path"], shot, result["path"].parent, duration, cuts)
                except (KeyError, ValueError, OSError) as exc:
                    qa = {"confirmed": [], "status": "vision_unavailable", "reason": str(exc)}
                finding = next(iter(qa["confirmed"]), None)
                fix = (finding["fix"] or finding["observation"]).strip() if finding else ""
                retry = bool(attempt < 2 and fix and finding["category"] != "wrong_text")
                write(result["path"].with_name("decision.json"), {
                    "shot": shot.id, "timeline_id": binding["timeline_id"], "take": attempt,
                    "asset_id": result["asset_id"], "duration": duration, "qa": qa,
                    "rerender": retry, "correction": fix if retry else None,
                })
                if not retry:
                    break
                self.progress.report("render", f"Повтор сцены {i+1}/{count}: подтверждён визуальный дефект", i, count)
            selected.append(result["asset_id"])
            details.append({"id": shot.id, "mago_asset_id": result["asset_id"], "take": attempt,
                            "duration": duration, "qa": qa})
            self.progress.report("render", "Рендер: завершено сцен", i+1, count)
        write(self.root / "shot_reviews.json", details)
        return selected, details

    def render_batch(self, cast):
        entries, takes = [], []
        cursor = 0.0
        count = len(self.script.shots)
        for i, (shot, binding) in enumerate(zip(self.script.shots, cast["shots"], strict=True)):
            self.progress.report("render", f"Рендер сцены {i+1}/{count}", i, count)
            result, duration, cuts = self.render_take(i, binding, 1)
            takes.append((result, duration))
            middle = duration / 2
            step = min(.12, duration * .02)
            times = [round(value, 3) for value in
                     (.12 * duration, middle - 2 * step, middle - step, middle, middle + step, .87 * duration)]
            entries.append({"id": shot.id, "path": result["path"], "times": times, "cuts": cuts,
                            "start_s": round(cursor, 3), "end_s": round(cursor + shot.duration, 3),
                            "target": " ".join((shot.subject, shot.action_start, shot.action_end, shot.camera))})
            cursor += shot.duration
        self.progress.report("scene_qa", "Codex: отсматриваю все сцены по ключевым кадрам", count, count)
        reviewed = self.batch_review("scenes_initial", entries)
        selected, details = [], []
        for i, (entry, (result, duration), shot, binding) in enumerate(
            zip(entries, takes, self.script.shots, cast["shots"], strict=True)
        ):
            review = reviewed[shot.id]
            verified = material_findings(Review(score=review.score, findings=review.findings),
                                         len(entry["times"]), entry["times"], entry["cuts"])
            verified = [item for item in verified if item.category != "flicker" or any(
                entry["times"][right] - entry["times"][left] <= .125
                for left, right in pairwise(sorted(set(item.frames)))
            )]
            finding = next((item for item in verified if item.category != "wrong_text" and item.fix.strip()), None)
            fix = finding.fix.strip() if finding else ""
            qa = {"backend": "codex", "review": review.model_dump(),
                  "confirmed": [item.model_dump() for item in verified]}
            write(result["path"].with_name("decision.json"), {"shot": shot.id, "take": 1, "qa": qa,
                                                              "rerender": bool(fix), "correction": fix})
            attempt = 1
            if fix:
                self.progress.report("render", f"Повтор сцены {i+1}/{count}: подтверждён визуальный дефект")
                result, duration, cuts = self.render_take(i, binding, 2, fix)
                attempt = 2
                self.wait_gpu()
                try:
                    qa = review_shot(self.ollama, self.ffmpeg, result["path"], shot, result["path"].parent, duration, cuts)
                    qa["backend"] = "qwen_advisory_after_final_take"
                except (KeyError, ValueError, OSError, StageBlocked) as error:
                    qa = {"confirmed": [], "status": "vision_unavailable", "reason": str(error)}
                write(result["path"].with_name("decision.json"), {"shot": shot.id, "take": 2, "qa": qa,
                                                                  "rerender": False, "correction": fix})
            selected.append(result["asset_id"])
            details.append({"id": shot.id, "mago_asset_id": result["asset_id"], "take": attempt,
                            "duration": duration, "qa": qa})
        write(self.root / "shot_reviews.json", details)
        return selected, details

    def narration(self, lines=None, attempt=1):
        self.wait_gpu()
        saved = PILOT / "drama_history.json"
        graph = read(saved)["prompt"][2]
        reference_file = self.brief.voice_reference or VOICES[self.brief.voice]["reference"]
        graph["4"]["inputs"]["audio"] = reference_file
        graph.pop("11", None)
        generate, decode, output = (graph.pop(i) for i in ("6", "7", "8"))
        keys = {}
        for index, shot in enumerate(self.script.shots, 1):
            if lines is not None and index not in lines:
                continue
            line = lines[index] if lines is not None else shot
            narration = line.pronunciation or line.narration
            if not narration:
                continue
            g, d, o = (str(index * 10 + suffix) for suffix in (6, 7, 8))
            filename = f"slvideo_{self.worker.run_id}/voice_{index:03d}"
            delivery = re.sub(r"[<>\[\]{}]", "", line.delivery).strip()[:90]
            direction = f"[{delivery}] " if delivery and self.brief.speech_format == "legacy" else ""
            graph[g] = {**generate, "inputs": {**generate["inputs"], "seed": (self.brief.seed + index) % 2**32,
                                                "text": "<|speaker:0|> " + direction + narration}}
            graph[d] = {**decode, "inputs": {**decode["inputs"], "codes": [g, 0]}}
            graph[o] = {**output, "inputs": {**output["inputs"], "audio": [d, 0], "filename_prefix": filename}}
            keys[index] = o
        if not keys:
            raise StageBlocked("Сценарий не содержит дикторского текста")
        speech_folder = self.root / "speech" / f"attempt_{attempt}"
        speech_folder.mkdir(parents=True, exist_ok=True)
        write(speech_folder / "request.json", graph)
        self.progress.report("speech", "Озвучка Drama 3")
        prior = self.journal.get("narration", attempt, "comfy")
        if prior and prior["state"] == "completed":
            outputs = json.loads(prior["output"])
        else:
            prompt_id = self.engine.submit("narration", attempt, graph)
            deadline = time.monotonic() + 2700
            outputs = None
            while not outputs and time.monotonic() < deadline:
                outputs = self.engine.poll("narration", attempt, prompt_id)
                self.progress.heartbeat()
                if not outputs:
                    time.sleep(5)
            if not outputs:
                raise StageBlocked("Озвучка ожидает квитанцию ComfyUI. Resume проверит тот же prompt_id.")
        narr = {}
        for index, node in keys.items():
            items = outputs[node]["audio"]
            if len(items) != 1 or not re.fullmatch(rf"voice_{index:03d}_[\w.-]+\.(?:flac|wav)", items[0]["filename"]):
                raise StageBlocked("Недопустимый путь аудио в истории ComfyUI")
            item = items[0]
            if item.get("type") != "output" or item.get("subfolder") != f"slvideo_{self.worker.run_id}":
                raise StageBlocked("Аудиофайл не принадлежит текущему прогону")
            suffix = "" if attempt == 1 else f"_take{attempt}"
            path = self.root / (f"voice_{index}{suffix}" + Path(item["filename"]).suffix)
            if not path.exists():
                temp = path.with_suffix(".partial")
                with urlopen(self.comfy + "/view?" + urlencode({k: item[k] for k in ("filename", "subfolder", "type")}), timeout=90) as stream:
                    temp.write_bytes(stream.read())
                temp.replace(path)
            narr[index] = path
        write(speech_folder / "outputs.json", {"raw": {i: {"path": str(path), "sha256": sha(path)}
                                                        for i, path in narr.items()}, "comfy": outputs})
        return narr

    def run(self):
        # A fixed single worker/GPU is shared by all projects on this laptop.
        with (HERE / ".4090_worker.lock").open("a+b") as lock:
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise StageBlocked("Другой локальный прогон уже использует worker 4090") from error
            try:
                return self.run_locked()
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def run_locked(self):
        if self.brief.assembly == "mago" and self.brief.quality != "fast4":
            raise StageBlocked("У автономного драйвера Mago проверен профиль fast4. Выбери его для этого прогона.")
        if not 5 <= self.duration <= 240 or any(not 5 <= shot.duration <= 15 for shot in self.script.shots):
            raise StageBlocked("Поддерживаются ролики 5–240 с с планом сцен по 5–15 с")
        if not (self.ffmpeg.is_file() and self.ffprobe.is_file()):
            raise StageBlocked("Локальные ffmpeg/ffprobe отсутствуют")
        self.progress.report("preflight", "Проверяю подключение к 4090")
        if self.brief.assembly != "comfy":
            self.worker.ensure_ollama()
        self.worker.start_tunnel(self.ollama if self.brief.assembly != "comfy" else None, self.comfy)
        self.worker.initialize()
        if self.brief.assembly == "comfy":
            from comfy_route import ComfyRoute
            self.direct = ComfyRoute(self)
            cast, master, details = self.direct.run()
        else:
            self.worker.call("doctor", "check", {}, timeout=35)
            self.wait_gpu()
            cast, master, details = self.mago_master()
        return self.finish_production(cast, master, details)

    def mago_master(self):
        self.progress.report("mago_cast", "Mago: создаю проект и готовлю сцены")
        cast = self.worker.setup({
            "script": (self.root / "mago_script.txt").read_text(encoding="utf-8"),
            "aspect": self.brief.aspect,
            "shots": [{"id": shot.id, "duration": shot.duration} for shot in self.script.shots],
        })
        write(self.root / "mago_cast.json", cast)
        write(self.root / "scene_bindings.json", [
            {"script_id": shot.id, "project_id": cast["project_id"],
             "timeline_id": binding["timeline_id"], "target_duration_s": shot.duration,
             "editor_duration_s": binding.get("editor_duration_s")}
            for shot, binding in zip(self.script.shots, cast["shots"], strict=True)
        ])
        self.prepare_assets(cast)
        selected, details = self.render(cast)
        self.progress.report("export", "Mago: собираю и экспортирую выбранные дубли")
        master = self.worker.call("export", "export", {"selected": selected}, timeout=1200)
        return cast, master, details

    def finish_production(self, cast, master, details):
        from narration import revise, word_count
        from mix_video import SpeechTooLong
        lines = None
        if not self.legacy:
            self.wait_gpu()
            self.progress.report("narration_edit", "Qwen: редактирую дикторский текст по сценарию и монтажу")
            lines = revise(self, cast)
        narr = self.narration(lines)
        self.wait_gpu()
        self.progress.report("music", "ACE-Step: генерирую инструментальную подложку")
        music = self.worker.call("music", "music", {
            "duration": max(5, self.duration), "seed": self.brief.seed,
            "caption": "Instrumental documentary underscore, restrained and spacious, gradual progression, no vocals or speech. "
                       + self.brief.style[:160],
        })
        self.progress.report("mix", "Свожу звук, накладываю текст и проверяю MP4")
        try:
            return self.finish(master["path"], music["path"], narr, details, lines)
        except SpeechTooLong as error:
            if lines is None:
                raise
            for index, measurement in error.measurements.items():
                words = word_count(lines[index].pronunciation)
                ratio = measurement["available_s"] * 1.18 / measurement["measured_s"]
                measurement["max_words"] = max(1, min(words - 1, int(words * ratio)))
            write(self.root / "speech_overflow.json", error.measurements)
            self.wait_gpu()
            self.progress.report("narration_edit", "Qwen: сокращаю реплики, которые не помещаются")
            revised = revise(self, cast, lines, error.measurements)
            narr.update(self.narration({index: revised[index] for index in error.measurements}, attempt=2))
            self.progress.report("mix", "Повторно свожу звук и проверяю MP4")
            return self.finish(master["path"], music["path"], narr, details, revised)

    def finish(self, master, music, narration, details, lines=None):
        from mix_video import assemble
        result = assemble(self, master, music, narration, details)
        expected = " ".join(line.narration for line in (lines.values() if lines is not None else self.script.shots))
        keyword_path = self.root.parent / "speech_keywords.json"
        keywords = read(keyword_path) if keyword_path.is_file() else []
        result["asr"] = self.verify_speech(Path(result["file"]), expected, keywords=keywords)
        if keywords:
            authored = lines if lines is not None else {i: shot for i, shot in enumerate(self.script.shots, 1)}
            result["asr_raw"] = {i: self.verify_speech(path, authored[i].narration, label=f"asr_raw_{i:03d}",
                                                       keywords=[term for term in keywords if term.casefold() in authored[i].narration.casefold()])
                                 for i, path in narration.items()}
        result["codex"] = {
            "imagegen_calls": sum(row["kind"] in {"imagegen", "imagegen_batch"} for row in self.journal.rows()),
            "imagegen_images": self.imagegen.consumed(),
            "imagegen_usage": [json.loads(row["output"]).get("usage", {})
                               for row in self.journal.rows() if row["kind"] in {"imagegen", "imagegen_batch"} and row["output"]],
            "model": "gpt-6.2-sol", "reasoning_effort": self.brief.codex_effort,
            "weekly_quota_enforced": False,
            "qa_backend": self.brief.qa_backend,
            "codex_review_calls": sum(row["kind"] == "codex_qa" for row in self.journal.rows()),
            "codex_review_usage": [json.loads(row["output"]).get("usage", {})
                                   for row in self.journal.rows() if row["kind"] == "codex_qa" and row["output"]],
        }
        if lines is not None:
            result["narration"] = [line.model_dump() for line in lines.values()]
        fallbacks = self.root / "reference_fallbacks.json"
        if fallbacks.is_file():
            result["reference_fallbacks"] = read(fallbacks)
        write(self.root / "result.json", result)
        return result

    def verify_speech(self, file, expected, *, label="asr", keywords=()):
        model = HERE.parents[1] / ".scratch/audio_review/model-large-v3-turbo"
        if not (model / "model.bin").is_file():
            return {"status": "local_model_unavailable"}
        self.progress.report("speech_qa", "Проверяю разборчивость речи локальным ASR")
        output = self.root / f"{label}.json"
        alignment = self.root / ("align_request.json" if label == "asr" else f"{label}_request.json")
        import sys
        import sysconfig
        write(alignment, {"model": str(model), "ffmpeg": str(self.ffmpeg), "audio": str(file),
                          "expected": expected,
                          "result": str(output), "packages": sysconfig.get_paths()["purelib"]})
        try:
            command([sys.executable, HERE.parent / "workers/align.py", alignment], timeout=600)
        except (StageBlocked, subprocess.SubprocessError) as error:
            return {"status": "local_asr_error", "reason": str(error)}
        data = read(output)
        words = " ".join(re.findall(r"\w+", data["recognized"].casefold()))
        phrase_checks = {term: f" {' '.join(re.findall(r'\w+', term.casefold()))} " in f" {words} " for term in keywords}
        return {"status": "verified" if data["similarity"] >= .85 else "possible_transcription_mismatch",
                "similarity": data["similarity"], "keywords": phrase_checks, "report": str(output)}

    def close(self):
        try:
            self.worker.close()
        finally:
            self.journal.db.close()


def draw_caption(canvas, text, transparent=False):
    draw = ImageDraw.Draw(canvas, "RGBA" if not transparent else None)
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    size = max(17, int(canvas.height * .054))
    font = ImageFont.truetype(str(font_path), size)
    max_width = int(canvas.width * .86)
    width = draw.textlength(text, font=font)
    if width > max_width:
        size = max(10, int(size * max_width / width))
        font = ImageFont.truetype(str(font_path), size)
    bottom = int(canvas.height * .88)
    draw.rounded_rectangle((canvas.width*.05, bottom-size*1.25, canvas.width*.95, bottom+size*.22),
                           radius=max(4, size//5), fill=(16,18,23,215))
    draw.text((canvas.width*.5, bottom-size*.52), text, font=font, anchor="mm", fill=(250,247,241,255))
