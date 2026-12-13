"""Generate a composition reference with the local ComfyUI Qwen Image 2512 graph."""
import json
import re
import shutil
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from adapters import StageBlocked, request


def graph_for(models, prompt, width, height, seed, prefix):
    unet, clip, vae = models
    loader = ({"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet}}
              if unet.casefold().endswith(".gguf") else
              {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}})
    return {
        "1": loader,
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "collage, lettering, watermark"}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "7": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["7", 0], "positive": ["4", 0], "negative": ["5", 0],
                "latent_image": ["6", 0], "seed": seed, "steps": 30, "cfg": 4.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }


def generate(pipeline, prompt):
    from PIL import Image
    from autonomous import read, write

    p = pipeline
    entity = "qwen_image_composition"
    folder = p.root / entity
    folder.mkdir(exist_ok=True)
    graph_path = folder / "graph.json"
    prefix = f"slvideo_{p.worker.run_id}/{entity}"
    if graph_path.is_file():
        graph = read(graph_path)
    else:
        models = []
        def matching(node, field, pattern):
            schema = request(p.comfy, "/object_info/" + node)
            choices = schema.get(node, {}).get("input", {}).get("required", {}).get(field, [[]])[0]
            return [name for name in choices if re.fullmatch(pattern, name.replace("\\", "/").split("/")[-1], re.I)]

        unets = matching("UNETLoader", "unet_name", r"qwen_image_2512(?:_fp8_e4m3fn|_bf16)?\.safetensors")
        if not unets:
            unets = matching("UnetLoaderGGUF", "unet_name", r"qwen[-_]image[-_]2512[-_]Q[\w]+\.gguf")
        if not unets:
            raise StageBlocked("Qwen Image 2512: ComfyUI не видит веса Safetensors или GGUF.")
        models.append(sorted(unets, key=lambda name: ("fp8" not in name.lower(), name))[0])
        for node, field, pattern in (
            ("CLIPLoader", "clip_name", r"qwen_2\.5_vl_7b_fp8_scaled\.safetensors"),
            ("VAELoader", "vae_name", r"qwen_image_vae\.safetensors"),
        ):
            matches = matching(node, field, pattern)
            if not matches:
                raise StageBlocked(f"Qwen Image 2512: ComfyUI loader {node} has no matching model ({pattern}). Supply a PNG/JPEG or install the model.")
            models.append(sorted(matches, key=lambda name: ("fp8" not in name.lower(), name))[0])
        width, height = (max(64, round(value / max(p.brief.width, p.brief.height) * 1024 / 16) * 16)
                         for value in (p.brief.width, p.brief.height))
        graph = graph_for(models, prompt, width, height, p.brief.seed, prefix)
        write(graph_path, graph)
    pid = p.engine.submit(entity, 1, graph)
    row = p.journal.get(entity, 1, "comfy")
    outputs = json.loads(row["output"]) if row["state"] == "completed" else None
    end = time.monotonic() + 1800
    while outputs is None and time.monotonic() < end:
        outputs = p.engine.poll(entity, 1, pid)
        if outputs is None:
            p.progress.heartbeat()
            time.sleep(5)
    if outputs is None:
        raise StageBlocked(f"Qwen Image 2512 timeout: {pid}; resume will use the same job.")
    images = outputs.get("10", {}).get("images", [])
    if len(images) != 1:
        raise StageBlocked(f"Qwen Image 2512 expected one PNG: {pid}")
    item = images[0]
    if (item["type"] != "output" or item["subfolder"] != prefix.rsplit("/", 1)[0]
            or not re.fullmatch(entity + r"_\d+_?\.png", item["filename"])):
        raise StageBlocked(f"Qwen Image 2512 returned an unexpected output: {pid}")
    target = folder / "reference.png"
    if not target.is_file():
        temporary = target.with_suffix(".partial")
        query = urlencode({key: item[key] for key in ("filename", "subfolder", "type")})
        with urlopen(p.comfy + "/view?" + query, timeout=120) as stream, temporary.open("wb") as file:
            shutil.copyfileobj(stream, file)
        with Image.open(temporary) as image:
            image.verify()
        temporary.replace(target)
    write(folder / "output.json", {"prompt_id": pid, "output": item})
    return target
