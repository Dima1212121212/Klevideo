"""Direct RTX 4090 rendering with a pinned MiniMax H3 graph."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import re
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from adapters import StageBlocked
from autonomous import command, read, write
from remote_worker import sha

TEMPLATE = Path(__file__).with_name("schemas") / "h3_fast4_v1.json"
TEMPLATE_VERSION = "h3_fast4_v1"
QA_UNAVAILABLE = "Локальная проверка недоступна"


def upload(endpoint, path):
    with Image.open(path) as source:
        source.verify()
    content = path.read_bytes()
    ext = path.suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg"}:
        raise StageBlocked("H3: референс должен быть PNG или JPEG")
    return upload_input(endpoint, content, ext)


def upload_input(endpoint, content, ext):
    name = "slvideo_" + hashlib.sha256(content).hexdigest() + ext
    separator = "slvideo-" + name[8:40]
    data = (f'--{separator}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n').encode() + content + (
            f'\r\n--{separator}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f'--{separator}--\r\n').encode()
    with urlopen(Request(endpoint + "/upload/image", data=data,
                         headers={"Content-Type": "multipart/form-data; boundary=" + separator}), timeout=90) as stream:
        receipt = json.load(stream)
    if receipt.get("name") != name or receipt.get("subfolder") or receipt.get("type") != "input":
        raise StageBlocked("ComfyUI не подтвердил адрес референса")
    return name


def graph_for(prompt, seconds, width, height, seed, images, prefix, *, probe=None, quality="fast4"):
    if not 5 <= seconds <= 15 or len(images) > 9 or (probe and not images):
        raise StageBlocked("H3 fast4: 5–15 секунд и до 9 изображений")
    graph = read(TEMPLATE)
    graph["12"]["inputs"]["steps"] = {"fast4": 4, "high8": 8}[quality]
    length = 5 + 17 * math.ceil((round(seconds * 24) - 5) / 17)
    node = graph["8"]
    node["inputs"].update(prompt=prompt, width=round(width / 32) * 32,
                          height=round(height / 32) * 32, length=length)
    graph["9"]["inputs"]["noise_seed"] = seed
    graph["17"]["inputs"]["filename_prefix"] = prefix
    for index, image in enumerate(images):
        key = str(20 + index)
        graph[key] = {"class_type": "LoadImage", "inputs": {"image": image}}
        node["inputs"][f"ref_images.ref_image_{index}"] = [key, 0]
    if probe in {"first", "first_last"}:
        graph["1"]["inputs"]["unet_name"] = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
        graph["3"]["inputs"]["model"] = ["1", 0]
        del graph["2"]
        graph["12"]["inputs"]["steps"] = 8
        node["class_type"] = "MiniMaxH3ImageToVideo"
        node["inputs"] = {k: node["inputs"][k] for k in ("clip", "vae", "prompt", "width", "height", "length")}
        node["inputs"]["first_frame"] = ["20", 0]
        if probe == "first_last":
            node["inputs"]["last_frame"] = ["21", 0]
    return graph


def submit(pipeline, entity, attempt, graph, folder):
    folder.mkdir(parents=True, exist_ok=True)
    saved = folder / "graph.json"
    if saved.is_file():
        if read(saved) != graph:
            raise StageBlocked(f"Изменён граф ранее подготовленного задания {entity}, дубль {attempt}")
    else:
        write(saved, graph)
    prompt_id = pipeline.engine.submit(entity, attempt, graph)
    write(folder / "submission.json", {"template": TEMPLATE_VERSION, "template_sha256": sha(TEMPLATE),
                                      "steps": graph["12"]["inputs"]["steps"], "prompt_id": prompt_id})
    return prompt_id


def collect(pipeline, entity, attempt, prompt_id, folder, prefix):
    destination = folder / "scene.mp4"
    deadline = time.monotonic() + 3600
    prior = pipeline.journal.get(entity, attempt, "comfy")
    outputs = json.loads(prior["output"]) if prior["state"] == "completed" else None
    while outputs is None and time.monotonic() < deadline:
        outputs = pipeline.engine.poll(entity, attempt, prompt_id)
        if outputs is None:
            pipeline.progress.heartbeat()
            time.sleep(5)
    if outputs is None:
        raise StageBlocked(f"H3 ожидает {prompt_id}. Resume проверит ту же заявку")
    items = outputs.get("17", {}).get("images", [])
    if len(items) != 1:
        raise StageBlocked(f"H3 {prompt_id}: ожидался один MP4")
    item = items[0]
    filename = item["filename"]
    if (Path(filename).name != filename or not filename.startswith(prefix.split("/")[-1] + "_")
            or not filename.lower().endswith(".mp4") or item["type"] != "output"
            or item["subfolder"].replace(chr(92), "/") != prefix.rsplit("/", 1)[0]):
        raise StageBlocked("H3 вернул файл вне каталога запроса")
    if not destination.exists():
        partial = destination.with_suffix(".partial")
        query = urlencode({key: item[key] for key in ("filename", "subfolder", "type")})
        with urlopen(pipeline.comfy + "/view?" + query, timeout=180) as stream, partial.open("wb") as output:
            shutil.copyfileobj(stream, output)
        partial.replace(destination)
    receipt = {"prompt_id": prompt_id, "output": item, "sha256": sha(destination)}
    evidence = folder / "output.json"
    if evidence.is_file() and read(evidence) != receipt:
        raise StageBlocked(f"Файл результата {prompt_id} изменился")
    if not evidence.is_file():
        write(evidence, receipt)
    return destination


def corrections(entries, reviewed):
    from vision import Review, material_findings

    fixes = {}
    for i, entry in enumerate(entries):
        assessment = reviewed[entry["id"]]
        reasons = [check.fix for check in assessment.checks if check.status == "fail"]
        findings = material_findings(Review(score=assessment.score, findings=assessment.findings),
                                     len(entry["times"]), entry["times"], entry["cuts"])
        reasons.extend(finding.fix for finding in findings if finding.fix and finding.category != "wrong_text")
        if reasons:
            fixes[i] = " ".join(reasons)[:1000]
    return fixes


class DirectShot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    start_s: float
    end_s: float
    description: str = Field(min_length=1, max_length=600)
    action: str = Field(min_length=1, max_length=600)
    camera: str = Field(min_length=1, max_length=250)
    required_visuals: list[str] = Field(min_length=1, max_length=8)
    references: dict[str, str]
    mode: str = Field(pattern="^ref2v$")


class DirectPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shots: list[DirectShot]


class ComfyRoute:
    def __init__(self, pipeline):
        self.p = pipeline
        self.prepared = {}

    def prepare(self):
        from cli import qwen

        p = self.p
        local = {f"ref_{i}": Path(path) for i, path in enumerate(p.brief.references, 1)}
        if not local:
            shot = p.script.shots[0]
            description = f"{p.brief.style}. {shot.subject}. {shot.environment}. {shot.action_start}. {shot.light}."
            if p.journal.get("direct_composition", 1, "imagegen"):
                local["ref_1"] = p.imagegen.request("direct_composition", description[:750])
            elif p.brief.reference_backend == "codex" and (
                p.journal.get("direct_reference_batch", 1, "imagegen_batch")
                or not p.journal.get("qwen_image_composition", 1, "comfy")
            ):
                p.progress.report("reference", "Codex: подбираю и создаю необходимые референсы")
                paths = p.imagegen.plan_references({"idea": p.brief.idea, "style": p.brief.style,
                    "aspect": p.brief.aspect, "scenario": p.script.model_dump()})
                local = {f"ref_{i}": path for i, path in enumerate(paths, 1)}
            else:
                from qwen_image import generate
                p.progress.report("reference", "Qwen Image 2512: генерирую опорное изображение")
                local["ref_1"] = generate(p, "Single coherent composition for video. " + description)
        cursor = 0.0
        timings = []
        for shot in p.script.shots:
            end = round(cursor + shot.duration, 3)
            timings.append({"id": shot.id, "start_s": cursor, "end_s": end})
            cursor = end
        payload = {"scenario": p.script.model_dump(), "timing": timings, "available":
                   {key: path.stem for key, path in local.items()}, "idea": p.brief.idea}
        raw = qwen(p.root, "06_direct_plan", "Подготовь технически нейтральный план по данным. "
               "Верни точные id и тайминги из timing. Разрешён только ref2v: это референс образа и композиции, "
               "начальный и конечный кадры не задаются. Для каждого плана нужен хотя бы один existing available ID. "
               "Для каждого укажи, что референс закрепляет. Обязательные признаки формулируй как проверяемые факты. "
               "Действие опиши по времени. Не меняй сценарий.\n" + json.dumps(payload, ensure_ascii=False),
               DirectPlan.model_json_schema(), p.qwen_endpoint)
        plan = DirectPlan.model_validate(raw)
        if len(plan.shots) != len(timings):
            raise StageBlocked("План H3 изменил число сцен")
        bindings_file = p.root / "reference_bindings.json"
        bindings = read(bindings_file) if bindings_file.is_file() else None
        if bindings is not None and set(bindings) != {shot.id for shot in plan.shots}:
            raise StageBlocked("Привязка референсов должна содержать все ID сохранённого плана")
        for shot, expected in zip(plan.shots, timings, strict=True):
            if bindings is not None:
                shot.references = bindings[shot.id]
            if ({name: getattr(shot, name) for name in expected} != expected or (bindings is None and not shot.references)
                    or not shot.references.keys() <= local.keys() or len(shot.references) > 9):
                raise StageBlocked(f"Недопустимый тайминг или референс в плане {shot.id}")
        write(p.root / "direct_plan.json", {"template": TEMPLATE_VERSION, **plan.model_dump(), "sources":
              {key: {"path": str(path), "sha256": sha(path)} for key, path in local.items()}})
        uploaded = {key: upload(p.comfy, path) for key, path in local.items()}
        return plan.shots, uploaded, local

    def enqueue(self, index, binding, attempt, fix=""):
        p = self.p
        shot = binding["plan"]
        entity = f"h3_{index + 1:03d}"
        name = f"{entity}_take{attempt}"
        folder = p.root / "h3" / name
        prefix = f"slvideo_{p.worker.run_id}/{name}"
        labels = " ".join(f"<Picture {i}> anchors {role}." for i, role in enumerate(shot.references.values(), 1))
        prompt = f"{labels}\n{shot.description}\n{shot.action}\nCamera: {shot.camera}. " + " ".join(shot.required_visuals)
        prompt += ("\nRender only illustrative footage. No visible lettering, place names, numbers, labels, "
                   "data charts, diagram axes, or factual map borders. Exact graphics belong in post-production.")
        if fix:
            prompt += "\nCorrect this in the whole shot: " + fix
        graph = graph_for(prompt, shot.end_s - shot.start_s, p.brief.width, p.brief.height,
                          (p.brief.seed + index + attempt - 1) % 2**32, [binding["images"][k] for k in shot.references],
                          prefix, quality=p.brief.quality)
        prompt_id = submit(p, entity, attempt, graph, folder)
        self.prepared[index, attempt] = entity, prompt_id, folder, prefix

    def take(self, index, binding, attempt, fix=""):
        if (index, attempt) not in self.prepared:
            self.enqueue(index, binding, attempt, fix)
        entity, prompt_id, folder, prefix = self.prepared[index, attempt]
        path = collect(self.p, entity, attempt, prompt_id, folder, prefix)
        seconds = float(self.p.media_info(path)["format"]["duration"])
        cut_probe = command([self.p.ffmpeg, "-hide_banner", "-i", path, "-an", "-vf",
                             "select='gt(scene,0.35)',showinfo", "-f", "null", "-"])
        cuts = tuple(float(t) for t in re.findall(r"pts_time:([0-9.]+)", cut_probe.stderr.decode("utf-8", "replace")))
        return {"asset_id": prompt_id, "path": path}, seconds, cuts

    def local_review(self, key, entries):
        from urllib.error import HTTPError

        # Read-only inference can safely be retried. Keep successful smaller
        # batches on disk so a subsequent resume doesn't repeat them.
        split = self.p.root / "local_visual_qa" / key / "split.json"
        if not split.is_file():
            try:
                return self._local_review(key, entries)
            except (OSError, ValueError) as error:
                if isinstance(error, HTTPError) and error.code < 500 and error.code not in (408, 429):
                    raise
                if len(entries) == 1:
                    time.sleep(3)
                    try:
                        return self._local_review(key, entries, retry=True)
                    except (OSError, ValueError) as retry_error:
                        if isinstance(retry_error, HTTPError) and retry_error.code < 500 and retry_error.code not in (408, 429):
                            raise
                        return self._local_review(key, entries, unavailable=str(retry_error))
                write(split, {"reason": str(error), "ids": [entry["id"] for entry in entries]})
        if read(split)["ids"] != [entry["id"] for entry in entries]:
            raise StageBlocked("Изменился список сцен резервной проверки")
        self.p.progress.report("visual_qa", "Qwen: перепроверяю кадры меньшими пакетами")
        middle = len(entries) // 2
        return {**self.local_review(key + "_a", entries[:middle]),
                **self.local_review(key + "_b", entries[middle:])}

    def _local_review(self, key, entries, *, retry=False, unavailable=None):
        from codex_qa import FACT_INSTRUCTIONS, BatchReview, FactBatchReview, previews, validate_checks
        from state import digest

        p = self.p
        folder = p.root / "local_visual_qa" / key
        folder.mkdir(parents=True, exist_ok=True)
        factual = "required_visuals" in entries[0]
        schema = FactBatchReview if factual else BatchReview
        metadata = [{k: v for k, v in e.items() if k != "path"} for e in entries]
        signature = digest([metadata, [sha(e["path"]) for e in entries]])
        saved = folder / "answer.json"
        if saved.exists():
            audit = read(saved)
            if audit["signature"] != signature:
                raise StageBlocked("Изменены кадры ранее проверенного плана")
            result = schema.model_validate(audit["result"])
        elif unavailable is not None:
            entry, = entries
            item = {"id": entry["id"], "score": 1, "reason": QA_UNAVAILABLE,
                    "findings": [], "revised_prompt": ""}
            if factual:
                item["checks"] = [{"index": i, "status": "uncertain", "evidence": QA_UNAVAILABLE, "fix": ""}
                                  for i, _ in enumerate(entry["required_visuals"])]
            result = schema.model_validate({"items": [item]})
            write(folder / "unavailable.json", {"reason": unavailable})
        else:
            pages = previews(folder, entries, p.ffmpeg)
            prompt = ("Review all IDs in order, matching indexed frames in the attached sheets. "
                      "Use the full schema. Findings require direct frame evidence. " + (FACT_INSTRUCTIONS if factual else "")
                      + json.dumps(metadata, ensure_ascii=False))
            if retry:
                prompt += " Keep evidence descriptions short. Return the complete JSON without commentary."
                smaller = []
                for page in pages:
                    with Image.open(page) as image:
                        image.thumbnail((640, 480))
                        target = page.with_name(page.stem + "_small.jpg")
                        image.save(target, quality=86)
                        smaller.append(target)
                pages = smaller
            response = p.qwen_endpoint({"model": "qwen3.8:27b-q4_K_M", "stream": False,
                "keep_alive": 0, "think": False, "format": schema.model_json_schema(),
                "options": {"num_ctx": 8192 if retry else 16384, "num_predict": 850 if retry else 4200, "temperature": 0},
                "messages": [{"role": "user", "content": prompt}]}, pages)
            write(folder / "response.json", response)
            content = response.get("message", {}).get("content")
            if not isinstance(content, str) or not content.strip() or content.lstrip().startswith("❌"):
                raise ValueError(f"Qwen QA {key}: {str(content or 'пустой ответ')[:240]}")
            try:
                decoded = json.loads(content)
            except json.JSONDecodeError as error:
                raise ValueError(f"Qwen QA {key}: некорректный JSON ({error.msg})") from error
            # Keep the full response in the audit above. This field is a short
            # summary; scores, findings and required checks still validate strictly.
            if isinstance(decoded, dict) and isinstance(decoded.get("items"), list):
                for item in decoded["items"]:
                    if isinstance(item, dict) and isinstance(item.get("reason"), str) and len(item["reason"]) > 420:
                        item["reason"] = item["reason"][:419].rstrip() + "…"
            result = schema.model_validate(decoded)
        mapped = {item.id: item for item in result.items}
        if len(mapped) != len(result.items) or mapped.keys() != {item["id"] for item in entries}:
            raise ValueError("Некорректный список ID визуальной проверки")
        if factual:
            validate_checks(mapped, entries)
        if not saved.exists():
            write(saved, {"signature": signature, "result": result.model_dump()})
        return mapped

    def review(self, key, entries):
        p = self.p
        if p.brief.qa_backend == "codex":
            existing = p.journal.get(key, 1, "codex_qa")
            local = p.root / "local_visual_qa" / key
            local_saved = (local / "answer.json").is_file() or (local / "split.json").is_file()
            count = sum(row["kind"] == "codex_qa" for row in p.journal.rows())
            if not local_saved and (existing or count < p.brief.cloud_qa_limit):
                return p.batch_review(key, entries)
            p.progress.report("visual_qa", "Лимит Codex QA исчерпан. Проверяю локально через Qwen")
        return self.local_review(key, entries)

    def entry(self, binding, result, seconds, cuts, dense=False):
        plan = binding["plan"]
        duration = min(seconds, plan.end_s - plan.start_s)
        fractions = (.06, .24, .42, .50, .58, .76, .94) if dense else (.03, .50, .96)
        anchors = [duration * f for f in fractions]
        adjacency = (-.16, -.08, 0, .08, .16) if dense else (-.08, .08)
        times = sorted({round(max(.03, min(duration - .06, value)), 3) for value in
                        anchors + [duration * .5 + d for d in adjacency]})
        return {"id": plan.id, "path": result["path"], "times": times, "cuts": cuts,
                "start_s": plan.start_s, "end_s": plan.end_s, "target": f"{plan.description}. {plan.action}. {plan.camera}",
                "required_visuals": [*plan.required_visuals,
                    "Footage has no generated lettering, place labels, numbers, data charts or precise map borders."]}

    def review_takes(self, key, bindings, takes):
        entries = [self.entry(binding, *take) for binding, take in zip(bindings, takes, strict=True)]
        results = self.review(key, entries)
        dense = [self.entry(binding, *take, dense=True) for binding, take, entry in zip(bindings, takes, entries, strict=True)
                 if results[entry["id"]].reason != QA_UNAVAILABLE
                 and any(check.status == "uncertain" for check in results[entry["id"]].checks)]
        if dense:
            self.p.wait_gpu()
            refined = self.local_review(key + "_dense", dense)
            for entry in dense:
                original, newer = results[entry["id"]], refined[entry["id"]]
                checks = {check.index: check for check in newer.checks}
                results[entry["id"]] = original.model_copy(update={"checks": [
                    checks[check.index] if check.status == "uncertain" else check for check in original.checks]})
        return entries, results

    def run(self):
        p = self.p
        p.progress.report("direct_plan", "Qwen: готовлю планы H3 и проверяю источники")
        if not (p.root / "direct_plan.json").is_file() and not (p.root / "qwen/06_direct_plan.json").is_file():
            p.wait_gpu()
        shots, images, refs = self.prepare()
        asset_entries = [{"id": key, "path": path, "subject": path.stem, "prompt": " ".join(
            shot.references[key] for shot in shots if key in shot.references)[:640]} for key, path in refs.items()]
        assets = self.review("direct_assets", asset_entries)
        write(p.root / "reference_reviews.json", {key: review.model_dump() for key, review in assets.items()})
        rejected = {}
        for entry in asset_entries:
            key = entry["id"]
            review = assets[key]
            if review.score > 7:
                continue
            if review.reason == QA_UNAVAILABLE:
                rejected[key] = {"reason": QA_UNAVAILABLE, "review": review.model_dump()}
                continue
            repair_key = f"direct_repair_{key}"
            if (not p.journal.get(repair_key, 1, "imagegen")
                    and p.imagegen.consumed() >= p.brief.imagegen_limit):
                rejected[key] = {"reason": "Лимит ImageGen исчерпан", "review": review.model_dump()}
                continue
            try:
                fixed = p.imagegen.request(repair_key, review.revised_prompt or
                                           f'{entry["prompt"]}. Correct this issue: {review.reason}', (entry["path"],))
            except StageBlocked as error:
                rejected[key] = {"reason": str(error), "review": review.model_dump()}
                continue
            repaired = self.review(f"direct_repair_{key}", [{**entry, "path": fixed}])[key]
            write(fixed.with_name("review.json"), repaired.model_dump())
            if repaired.score <= 7:
                rejected[key] = {"reason": "Исправленный референс не прошёл проверку", "review": repaired.model_dump()}
                continue
            images[key] = upload(p.comfy, fixed)
        bindings = [{"plan": shot.model_copy(update={"references": {
            key: role for key, role in shot.references.items() if key not in rejected
        }}), "images": images} for shot in shots]
        if rejected:
            write(p.root / "reference_fallbacks.json", rejected)
        p.progress.report("render", "H3: ставлю независимые планы в очередь", 0, len(bindings))
        for i, binding in enumerate(bindings):
            self.enqueue(i, binding, 1)
        takes = []
        for i, binding in enumerate(bindings):
            takes.append(self.take(i, binding, 1))
            p.progress.report("render", "H3: первые дубли", i + 1, len(bindings))
        p.progress.report("scene_qa", "Пакетная проверка фактов и движения")
        entries, reviewed = self.review_takes("direct_scenes_initial", bindings, takes)
        fixes = corrections(entries, reviewed)
        for i, entry in enumerate(entries):
            assessment = reviewed[entry["id"]]
            write(takes[i][0]["path"].with_name("decision.json"), {"assessment": assessment.model_dump(), "retry": fixes.get(i)})
        retried = list(fixes)
        for i in retried:
            self.enqueue(i, bindings[i], 2, fixes[i])
        for i in retried:
            takes[i] = self.take(i, bindings[i], 2, fixes[i])
        if retried:
            _, second = self.review_takes("direct_scenes_second", [bindings[i] for i in retried], [takes[i] for i in retried])
            reviewed.update(second)
        details = []
        for i, (binding, take) in enumerate(zip(bindings, takes, strict=True)):
            plan = binding["plan"]
            item = reviewed[plan.id]
            unresolved = [check.model_dump() for check in item.checks if check.status != "pass"]
            review_key = "direct_scenes_second" if i in fixes else "direct_scenes_initial"
            local = p.root / "local_visual_qa" / review_key
            backend = "qwen" if (local / "answer.json").is_file() or (local / "split.json").is_file() else p.brief.qa_backend
            review = {"backend": backend, "review": item.model_dump(), "confirmed": unresolved,
                      "status": "needs_review" if unresolved else None}
            details.append({"id": plan.id, "comfy_prompt_id": take[0]["asset_id"], "take": 2 if i in fixes else 1,
                            "duration": take[1], "qa": review})
            write(take[0]["path"].with_name("selected_review.json"), review)
        write(p.root / "shot_reviews.json", details)
        p.progress.report("export", "FFmpeg: собираю выбранные планы")
        master = self.assemble(bindings, details)
        cast = {"shots": [{"video_prompt": f"{shot.description} {shot.action}"} for shot in shots]}
        return cast, master, details

    def assemble(self, bindings, details):
        p = self.p
        args, filters = [], []
        for i, (binding, detail) in enumerate(zip(bindings, details, strict=True)):
            source = p.root / "h3" / f"h3_{i+1:03d}_take{detail['take']}" / "scene.mp4"
            args.extend(["-i", source])
            length = binding["plan"].end_s - binding["plan"].start_s
            filters.append(f"[{i}:v]fps={p.brief.fps},trim=duration={length},setpts=PTS-STARTPTS[v{i}]")
            detail["duration"] = length
        inputs = "".join(f"[v{i}]" for i in range(len(details)))
        filters.append(f"{inputs}concat=n={len(details)}:v=1:a=0[master]")
        output = p.root / "comfy_master.mp4"
        command([p.ffmpeg, "-v", "error", "-y", *args, "-filter_complex", ";".join(filters),
                 "-map", "[master]", "-c:v", "libx264", "-pix_fmt", "yuv420p", output])
        return {"path": output}
