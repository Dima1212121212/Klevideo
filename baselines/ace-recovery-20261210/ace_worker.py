"""Use the pinned ACE-Step environment and weights already verified by the pilot."""
from __future__ import annotations

import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path


def main():
    job = Path(__file__).resolve().parent
    response = job / "result.json"
    try:
        body = json.loads((job / "request.json").read_text(encoding="utf-8"))["body"]
        repo = Path.home() / "Desktop/video-projects/volcano_pipeline_20261122/ACE-Step-1.5"
        # This runtime belongs to the interactive worker on 4090, not to the laptop.
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.chdir(repo)
        sys.path.insert(0, str(repo))
        from acestep.handler import AceStepHandler
        from acestep.inference import GenerationConfig, GenerationParams, generate_music
        from acestep.llm_inference import LLMHandler

        duration = float(body["duration"])
        seed = int(body["seed"])
        if not 5 <= duration <= 240 or not 0 <= seed < 2**32:
            raise ValueError("ACE-Step: invalid duration or seed")
        with urllib.request.urlopen("http://127.0.0.1:8188/queue", timeout=10) as stream:
            queue = json.load(stream)
        if queue["queue_running"] or queue["queue_pending"]:
            raise RuntimeError("ACE-Step: ComfyUI queue is busy")
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=10) as stream:
                if json.load(stream)["models"]:
                    raise RuntimeError("ACE-Step: Ollama holds a model")
        except urllib.error.URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise
        handler = AceStepHandler()
        handler.initialize_service(project_root=str(repo), config_path="acestep-v15-turbo", device="cuda")
        params = GenerationParams(
            caption=str(body["caption"])[:420], lyrics="[Instrumental]", instrumental=True,
            bpm=90, duration=duration, inference_steps=8, seed=seed, shift=3.0, thinking=False,
            use_cot_metas=False, use_cot_caption=False, use_cot_language=False,
        )
        output_dir = job / "music"
        result = generate_music(handler, LLMHandler(), params,
                                GenerationConfig(batch_size=1, use_random_seed=False, seeds=[seed], audio_format="wav"),
                                save_dir=str(output_dir))
        candidates = sorted(output_dir.glob("*.wav"))
        if not result.success or len(candidates) != 1:
            raise RuntimeError(f"ACE-Step: {result.error or 'expected exactly one WAV'}")
        shutil.copyfile(candidates[0], job / "music.wav")
        data = {"ok": True, "data": {"file": "music.wav", "model": "acestep-v15-turbo"}}
    except Exception as error:
        data = {"ok": False, "error": str(error)}
    output = response.with_suffix(".tmp")
    output.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    output.replace(response)


if __name__ == "__main__":
    main()
