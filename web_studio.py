"""Loopback-only browser interface for the existing video CLI."""
import argparse
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from adapters import StageBlocked
from cli import ASPECT_SIZES, read, save
from models import VOICES, VideoBrief, duration_bounds
import shorts_studio

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROJECT = HERE.parent / "projects/local_video_runs"
STATIC = HERE / "web"
LOCK = threading.Lock()
TOKEN = secrets.token_urlsafe(32)
JOBS = PROJECT / ".web_jobs"
ACTIVE = {}
FILE_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
              ".js": "text/javascript; charset=utf-8", ".mp4": "video/mp4"}
FILE_TYPES.update(shorts_studio.EXT)
RESOLUTION_PRESETS = {
    "720": {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720)},
    "1080": {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)},
}


def voice_options():
    from adapters import StageBlocked
    from remote_worker import RemoteWorker

    result = {"presets": list(VOICES.values()), "folder": "ComfyUI/input на RTX 4090", "files": []}
    try:
        raw = RemoteWorker(PROJECT, None).ssh(r"""
$folder = Join-Path $env:USERPROFILE 'ComfyUI\input'
$names = @(Get-ChildItem -LiteralPath $folder -File | Where-Object { $_.Extension -in '.wav','.m4a','.flac','.mp3','.ogg' } | Sort-Object Name | Select-Object -ExpandProperty Name)
@{folder=$folder;files=$names} | ConvertTo-Json -Compress
""")
        inventory = json.loads(raw)
        result["folder"] = inventory["folder"]
        for name in inventory["files"]:
            try:
                result["files"].append(VideoBrief.voice_reference_valid(name))
            except ValueError:
                continue
    except (StageBlocked, OSError, ValueError, KeyError, subprocess.SubprocessError):
        result["error"] = "Папка на 4090 недоступна. Можно ввести имя файла вручную."
    return result


def avatar_comfy_status():
    from adapters import StageBlocked, request
    from remote_worker import RemoteWorker

    endpoint = "http://127.0.0.1:18189"
    worker = RemoteWorker(PROJECT, None)
    required = ("MiniMaxH3ReferenceToVideo", "LoadImage", "LoadAudio",
                "VAEEncodeAudio", "SetLatentNoiseMask", "SolidMask",
                "LTXVSeparateAVLatent", "LTXVConcatAVLatent")
    try:
        worker.start_tunnel(None, endpoint)
        missing = [node for node in required
                   if node not in request(endpoint, f"/object_info/{node}", timeout=5)]
        return {"missing": missing}
    except (StageBlocked, OSError, ValueError, subprocess.SubprocessError):
        return {"error": "ComfyUI на RTX 4090 недоступен. Черновик можно сохранить."}
    finally:
        worker.close()


def start_avatar_batch(name, data):
    from avatar import MAX_IMAGES, SIZES

    frames, shots = data["images"], data["shots"]
    size = (data["width"], data["height"])
    quality, ref_size = data["quality"], data["ref_size"]
    if (size not in SIZES or quality not in ("fast4", "high8") or ref_size not in ("match", "max")
            or not isinstance(frames, list) or not 1 <= len(frames) <= MAX_IMAGES
            or not isinstance(shots, list) or not 1 <= len(shots) <= 12):
        raise ValueError("Проверьте размер, качество, число сцен и референсов")
    root = PROJECT / f"avatar_{name}"
    seed = data.get("seed")
    if seed is not None and (type(seed) is not int or not 0 <= seed < 2**32):
        raise ValueError("Недопустимый сид")
    seed = secrets.randbits(32) if seed is None else seed
    plan = {"size": size, "quality": quality, "ref_size": ref_size,
            "voice": "klenov_4.ogg", "shots": []}
    for i, shot in enumerate(shots, 1):
        prompt, speech = shot["prompt"].strip(), shot["speech"].strip()
        seconds, tempo = float(shot["seconds"]), float(shot["tempo"])
        if not (0 < len(prompt) <= 16000 and 0 < len(speech) <= 1000
                and 5 <= seconds <= 15 and 1 <= tempo <= 1.5):
            raise ValueError(f"Сцена {i}: требуется описание, реплика, 5–15 секунд и темп 1–1,5")
        plan["shots"].append({"id": f"scene_{i:02}", "prompt": prompt, "speech": speech,
                              "show_avatar": shot.get("show_avatar", True) is not False,
                              "seconds": seconds, "tempo": tempo, "seed": (seed + i - 1) % 2**32})
    root.mkdir(exist_ok=False)
    names = []
    for i, frame in enumerate(frames):
        suffix = Path(frame["name"]).suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg"):
            raise ValueError("Референсы должны быть PNG или JPEG")
        path = root / f"reference_{i}{suffix}"
        path.write_bytes(base64.b64decode(frame["data"], validate=True))
        names.append(path.name)
    for shot in plan["shots"]:
        shot["images"] = names if shot["show_avatar"] else names[1:]
    save(root / "plan.json", plan)
    save(root / "status.json", {"status": "starting"})
    with (root / "worker.log").open("ab") as log:
        subprocess.Popen([sys.executable, "-u", str(HERE / "avatar_batch.py"), str(root)],
                         cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"id": root.name}


def run_path(name):
    path = PROJECT / name
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or path.is_symlink() or not path.resolve().is_relative_to(PROJECT):
        raise ValueError("Недопустимый ID прогона")
    return path


def record(path):
    settings = path / "resolved_settings.json"
    brief = read(settings)["brief"] if settings.is_file() else read(path / "brief.json")
    status = read(path / "status.json") if (path / "status.json").is_file() else {"status": "planning"}
    if status.get("stage") in {"visual_qa", "scene_qa"}:
        requested = [decision.parent.name.replace("_take1", "_take2")
                     for decision in (path / "h3").glob("*_take1/decision.json") if read(decision).get("retry")]
        rendered = sum((path / "h3" / name / "output.json").is_file() for name in requested)
        if rendered < len(requested):
            status.update(message="Рендер исправленных сцен", done=rendered, total=len(requested),
                          percent=round(100 * rendered / len(requested)))
    if status.get("stage") in {"visual_qa", "scene_qa"} and "total" not in status:
        qa = path / "local_visual_qa"
        for key, label in (("direct_scenes_second_dense", "Уточнение вторых дублей"),
                           ("direct_scenes_second", "Проверка вторых дублей"),
                           ("direct_scenes_initial_dense", "Уточнение спорных кадров"),
                           ("direct_scenes_initial", "Первая проверка сцен")):
            folder = qa / key
            total = len(list(folder.glob("*_frames.jpg")))
            if not total:
                continue
            reviewed = {}
            for answer in qa.glob(key + "*/answer.json"):
                suffix = answer.parent.name[len(key):]
                if not re.fullmatch(r"(?:_[ab])*", suffix):
                    continue
                unavailable = (answer.parent / "unavailable.json").is_file()
                reviewed.update({item["id"]: unavailable for item in read(answer)["result"]["items"]})
            done = min(total, len(reviewed))
            status.update(message=label, done=done, total=total, percent=round(100 * done / total),
                          unavailable=sum(reviewed.values()))
            break
    result = read(path / "result.json") if (path / "result.json").is_file() else None
    video = path / "video.mp4"
    return {"id": path.name, "idea": brief["idea"], "state": status, "result": result,
            "video": bool(result and video.is_file() and video.resolve().is_relative_to(path)),
            "cloud_qa_limit": brief.get("cloud_qa_limit", 3), "qa_backend": brief.get("qa_backend"),
            "resumable": brief.get("assembly") == "comfy" and status.get("status") not in {"completed", "running", "planning"}}


def launch(name, command, args):
    folder = JOBS / name
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / f"{uuid.uuid4().hex[:8]}.log"
    with log.open("wb") as output:
        proc = subprocess.Popen([sys.executable, "-u", str(HERE / "cli.py"), command,
                                 "--project", str(PROJECT), "--run-id", name, *args],
                                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONUTF8": "1"},
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    ACTIVE[name] = (proc, log)


def start(data):
    fields = {k: data[k] for k in ("idea", "duration", "aspect", "style", "audience", "purpose", "voice", "voice_reference",
                                   "quality", "qa_backend", "reference_backend", "cloud_qa_limit", "imagegen_limit") if k in data}
    if not isinstance(fields.get("idea"), str) or not fields["idea"].strip():
        raise ValueError("Заполните бриф")
    for key, label in (("mood", "Настроение"), ("delivery", "Подача диктора")):
        value = data.get(key, "").strip()
        if value:
            fields["idea"] = f"{fields.get('idea', '')}\n\n{label}: {value}"
    fields.update(assembly="comfy", speech_format="clean_v1", language="ru")
    aspect = fields.get("aspect", "16:9")
    preset = data.get("resolution", "standard")
    if preset == "standard":
        width, height = ASPECT_SIZES.get(aspect, ASPECT_SIZES["16:9"])
    else:
        try:
            width, height = RESOLUTION_PRESETS[preset][aspect]
        except (KeyError, TypeError) as error:
            raise ValueError("Выберите формат и разрешение из списка") from error
    brief = VideoBrief.model_validate({**fields, "width": width, "height": height})
    bounds = duration_bounds(brief.duration)
    if bounds and not 5 <= bounds[0] <= bounds[1] <= 240:
        raise ValueError("Длительность должна быть от 5 до 240 секунд")
    name = "web_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    folder = JOBS / name
    folder.mkdir(parents=True)
    files = data.get("uploads", [])
    if not isinstance(files, list) or len(files) > 4:
        raise ValueError("Можно приложить до четырёх референсов")
    refs = []
    for index, file in enumerate(files):
        content = base64.b64decode(file, validate=True)
        from PIL import Image
        from io import BytesIO
        with Image.open(BytesIO(content)) as picture:
            kind = picture.format
            if kind not in ("PNG", "JPEG"):
                raise ValueError("Допустимы PNG и JPEG")
            picture.verify()
        dest = folder / f"reference_{index + 1}.{kind.lower()}"
        dest.write_bytes(content)
        refs.append(str(dest))
    payload = brief.model_dump(exclude={"idea"})
    payload["references"] = refs
    save(folder / "config.json", payload)
    (folder / "brief.txt").write_text(brief.idea, encoding="utf-8")
    launch(name, "run", ["--non-interactive", "--route", "comfy", "--config", str(folder / "config.json"),
                         "--brief-file", str(folder / "brief.txt")])
    return name


class Handler(BaseHTTPRequestHandler):
    def valid_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def json(self, value, status=200):
        raw = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def file(self, path):
        total = path.stat().st_size
        start, stop = 0, total - 1
        header = self.headers.get("Range")
        if header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
            if match and any(match.groups()):
                lo, hi = match.groups()
                start, stop = (int(lo), min(stop, int(hi)) if hi else stop) if lo else (max(0,total-int(hi)), stop)
            else:
                start = total
            if not 0 <= start <= stop < total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers()
                return
        self.send_response(206 if header else 200)
        self.send_header("Content-Type", FILE_TYPES.get(path.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(stop-start+1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        if header:
            self.send_header("Content-Range", f"bytes {start}-{stop}/{total}")
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = stop-start+1
            while remaining:
                chunk = stream.read(min(remaining, 256 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        if not self.valid_host():
            return self.json({"error": "Недопустимый адрес"}, 403)
        path = urlsplit(self.path).path
        try:
            if shorts_studio.get(self, path, STATIC, TOKEN):
                return
            if path in ("/", "/app.js", "/style.css"):
                return self.file(STATIC / ("index.html" if path == "/" else path[1:]))
            if path == "/api/voices":
                return self.json(voice_options())
            if path == "/api/avatar/comfy":
                result = avatar_comfy_status()
                return self.json(result, 503 if "error" in result else 200)
            batch = re.fullmatch(r"/(api|media)/avatar-batch/(avatar_[a-z0-9_]+)(/final\.mp4)?", path)
            if batch:
                root = run_path(batch[2])
                if batch[1] == "api" and not batch[3] and (root / "plan.json").is_file():
                    return self.json(read(root / "status.json"))
                if batch[1] == "media" and batch[3] and (root / "final.mp4").is_file():
                    return self.file(root / "final.mp4")
            match = re.fullmatch(r"/(api|media)/avatar/([a-f0-9]{32})(/avatar\.mp4)?", path)
            if match:
                from avatar import avatar_job

                folder = JOBS / "avatars" / match[2]
                if match[1] == "api" and not match[3] and (folder / "jobs.sqlite").is_file():
                    return self.json(avatar_job(folder))
                if match[1] == "media" and match[3] and (folder / "scene.mp4").is_file():
                    return self.file(folder / "scene.mp4")
            if path == "/api/runs":
                with LOCK:
                    runs = {}
                    for child in PROJECT.iterdir():
                        if child.is_dir() and not child.is_symlink() and (child / "brief.json").is_file():
                            try:
                                runs[child.name] = record(child)
                            except (ValueError, OSError, KeyError):
                                continue
                    for name, (proc, log) in ACTIVE.items():
                        item = runs.setdefault(name, {"id": name, "idea": (JOBS / name / "brief.txt").read_text(encoding="utf-8")
                                                       if (JOBS / name / "brief.txt").exists() else name, "state": {"status": "planning"}})
                        if proc.poll() not in (None, 0) and item["state"].get("status") != "blocked":
                            with log.open("rb") as stream:
                                stream.seek(max(0, log.stat().st_size - 3000))
                                item["state"] = {"status": "blocked", "reason": stream.read().decode("utf-8", "replace").strip()}
                            item["resumable"] = (child_settings := run_path(name) / "brief.json").is_file() and read(child_settings).get("assembly") == "comfy"
                    busy = any(proc.poll() is None for proc, _ in ACTIVE.values())
                return self.json({"token": TOKEN, "busy": busy, "runs": sorted(runs.values(), key=lambda x: x["id"], reverse=True)})
            match = re.fullmatch(r"/media/([A-Za-z0-9_-]+)/video.mp4", path)
            if match:
                run = run_path(match[1])
                if record(run)["video"]:
                    return self.file(run / "video.mp4")
        except (BrokenPipeError, ConnectionResetError):
            return
        except StageBlocked as error:
            return self.json({"error": str(error)}, 409)
        except (ValueError, OSError, KeyError):
            return self.json({"error": "Данные прогона пока недоступны"}, 404)
        return self.json({"error": "Страница не найдена"}, 404)

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (not self.valid_host() or origin != f"http://{self.headers.get('Host')}"
                or not secrets.compare_digest(self.headers.get("X-Studio-Token", ""), TOKEN)):
            return self.json({"error": "Обновите страницу и повторите действие"}, 403)
        try:
            if shorts_studio.post(self):
                return
            size = int(self.headers.get("Content-Length", "0"))
            max_size = 96 if self.path in ("/api/avatar", "/api/avatar-batch") else 24
            if not 0 < size <= max_size * 1024 * 1024:
                raise ValueError("Запрос слишком большой или пустой")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Некорректный запрос")
            if self.path == "/api/avatar-batch":
                return self.json(start_avatar_batch(uuid.uuid4().hex, data), 202)
            if self.path == "/api/avatar":
                from avatar import avatar_job

                name = data["id"]
                if not re.fullmatch(r"[a-f0-9]{32}", name):
                    raise ValueError("Недопустимый ID аватара")
                return self.json(avatar_job(JOBS / "avatars" / name, data), 202)
            with LOCK:
                if any(proc.poll() is None for proc, _ in ACTIVE.values()):
                    return self.json({"error": "Дождитесь завершения текущего прогона"}, 409)
                if self.path == "/api/runs":
                    name = start(data)
                else:
                    match = re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/resume", self.path)
                    if not match:
                        return self.json({"error": "Действие не найдено"}, 404)
                    run = run_path(match[1])
                    prior = ACTIVE.get(run.name)
                    failed_here = prior and prior[0].poll() not in (None, 0) and read(run / "brief.json").get("assembly") == "comfy"
                    if not record(run)["resumable"] and not failed_here:
                        return self.json({"error": "Этот прогон нельзя возобновить через веб-интерфейс"}, 409)
                    if "cloud_qa_limit" in data:
                        settings = run / "resolved_settings.json"
                        current = read(settings)
                        limit = data["cloud_qa_limit"]
                        if type(limit) is not int or not current["brief"].get("cloud_qa_limit", 3) <= limit <= 10:
                            raise ValueError("Новый лимит должен быть от текущего значения до 10")
                        current["brief"]["cloud_qa_limit"] = limit
                        current["cloud_qa_limit"] = limit
                        current.setdefault("fields", {})["cloud_qa_limit"] = {"value": limit, "source": "web_resume"}
                        save(settings, current)
                    name = run.name
                    launch(name, "resume", [])
            return self.json({"id": name}, 202)
        except (ValueError, OSError, KeyError, TypeError, StageBlocked) as error:
            return self.json({"error": str(error)}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open the studio in the default browser")
    args = parser.parse_args()
    PROJECT.mkdir(parents=True, exist_ok=True)
    JOBS.mkdir(exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"VideoTech Studio · {url}", flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
