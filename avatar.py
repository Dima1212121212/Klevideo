"""Experimental MiniMax avatar submission and collection."""
import base64
import re
import secrets
from pathlib import Path
from types import SimpleNamespace

from adapters import ComfyAdapter, StageBlocked
from comfy_route import collect, graph_for, submit, upload, upload_input
from remote_worker import RemoteWorker
from state import Journal

ENDPOINT = "http://127.0.0.1:18189"
MAX_IMAGES = 9
SIZES = {(512, 896), (896, 512), (704, 704), (1024, 576), (576, 1024), (896, 896)}


def avatar_graph(prompt, seconds, size, seed, images, prefix, audio=None, *, quality="fast4", ref_size="match", lip_sync=True):
    if audio and lip_sync:
        prompt = "<Audio 1>: fully_copy. Match the speaker's lips to this audio.\n\n" + prompt
    graph = graph_for(prompt, seconds, *size, seed, images, prefix, quality=quality)
    graph["8"]["inputs"]["ref_image_size"] = ref_size
    if audio and not lip_sync:
        graph["30"] = {"class_type": "LoadAudio", "inputs": {"audio": audio}}
        graph["16"]["inputs"]["audio"] = ["30", 0]
        return graph
    if audio:
        graph.update({
            "30": {"class_type": "LoadAudio", "inputs": {"audio": audio}},
            "31": {"class_type": "VAEEncodeAudio", "inputs": {"audio": ["30", 0], "vae": ["7", 0]}},
            "32": {"class_type": "SolidMask", "inputs": {"value": 0.0, "width": 32, "height": 32}},
            "33": {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["31", 0], "mask": ["32", 0]}},
            "34": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["8", 1]}},
            "35": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["34", 0], "audio_latent": ["33", 0]}},
        })
        graph["8"]["inputs"]["ref_audios.ref_audio_0"] = ["30", 0]
        graph["13"]["inputs"]["latent_image"] = ["35", 0]
        graph["16"]["inputs"]["audio"] = ["30", 0]
    return graph


def avatar_job(folder, data=None):
    entity = folder.name
    prefix = f"klevideo_avatar/{entity}"
    if data is not None:
        prompt = data["prompt"].strip()
        seconds = float(data["seconds"])
        size = (data["width"], data["height"])
        images = data["images"]
        quality = data.get("quality", "fast4")
        ref_size = data.get("ref_size", "match")
        seed = data.get("seed")
        if quality not in ("fast4", "high8") or ref_size not in ("match", "max"):
            raise ValueError("Недопустимый режим MiniMax")
        if seed is not None and (type(seed) is not int or not 0 <= seed < 2**32):
            raise ValueError("Seed должен быть целым числом от 0 до 4294967295")
        if not prompt or len(prompt) > 16000 or not 5 <= seconds <= 15 or size not in SIZES:
            raise ValueError("Укажите описание, размер из списка и длительность от 5 до 15 секунд")
        if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
            raise ValueError("Нужно от 1 до 9 изображений")
        folder.mkdir(parents=True, exist_ok=False)
        paths = []
        for index, image in enumerate(images):
            suffix = Path(image["name"]).suffix.lower()
            if suffix not in {".png", ".jpg", ".jpeg"}:
                raise ValueError("Используйте PNG или JPEG")
            path = folder / f"reference_{index}{suffix}"
            path.write_bytes(base64.b64decode(image["data"], validate=True))
            paths.append(path)
        audio = data.get("audio")
        if audio:
            suffix = Path(audio["name"]).suffix.lower()
            if not re.fullmatch(r"\.(wav|flac|mp3|m4a|ogg)", suffix):
                raise ValueError("Используйте WAV, FLAC, MP3, M4A или OGG")
            audio_bytes = base64.b64decode(audio["data"], validate=True)
    journal = Journal(folder / "jobs.sqlite", scope=entity)
    worker = RemoteWorker(folder, None)
    try:
        worker.start_tunnel(None, ENDPOINT)
        pipeline = SimpleNamespace(engine=ComfyAdapter(journal, ENDPOINT), journal=journal, comfy=ENDPOINT)
        if data is not None:
            names = [upload(ENDPOINT, path) for path in paths]
            audio_name = upload_input(ENDPOINT, audio_bytes, suffix) if audio else None
            graph = avatar_graph(prompt, seconds, size, secrets.randbits(32) if seed is None else seed,
                                 names, prefix, audio_name, quality=quality, ref_size=ref_size)
            return {"id": entity, "prompt_id": submit(pipeline, entity, 1, graph, folder)}
        job = journal.get(entity, 1, "comfy")
        if not job:
            raise StageBlocked("Задание не было отправлено")
        pid = job["external_id"] or pipeline.engine.reconcile(job)
        if not (folder / "scene.mp4").is_file():
            if job["state"] != "completed" and pipeline.engine.poll(entity, 1, pid) is None:
                return {"id": entity, "prompt_id": pid, "ready": False}
            collect(pipeline, entity, 1, pid, folder, prefix)
        return {"id": entity, "prompt_id": pid, "ready": True}
    finally:
        journal.db.close()
        worker.close()
