"""Check three Drama 3 input forms against the same Russian line and voice."""
import argparse
import json
import shutil
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from autonomous import PILOT, Pipeline, read, write
from models import Script, VideoBrief, VOICES
from remote_worker import sha

PHRASE = "при замерзании"
TEXT = "При замерзании вода занимает больше места. Поэтому лёд плавает."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path, help="Completed comparison run or a run still in progress")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run, output = args.run.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    write(output / "status.json", {"status": "waiting_for_production"})
    deadline = time.monotonic() + 3600
    while not (run / "result.json").is_file() and time.monotonic() < deadline:
        time.sleep(10)
    if not (run / "result.json").is_file():
        write(output / "status.json", {"status": "blocked", "reason": "Production did not finish within one hour"})
        return
    brief = VideoBrief.model_validate(read(run / "resolved_settings.json")["brief"])
    pipeline = Pipeline(output, brief, Script.model_validate(read(run / "script.json")),
                        {"ollama": "http://127.0.0.1:11435", "comfy": "http://127.0.0.1:8189"})
    try:
        pipeline.worker.start_tunnel(pipeline.ollama, pipeline.comfy)
        pipeline.wait_gpu()
        graph = read(PILOT / "drama_history.json")["prompt"][2]
        graph.pop("11", None)
        graph["4"]["inputs"]["audio"] = brief.voice_reference or VOICES[brief.voice]["reference"]
        generate, decode, save = (graph.pop(node) for node in ("6", "7", "8"))
        variants = {"plain": TEXT, "speaker": "<|speaker:0|> " + TEXT,
                    "pause": "<|speaker:0|> " + TEXT.replace(". Поэтому", ". [pause] Поэтому")}
        for i, (name, text) in enumerate(variants.items(), 1):
            g, d, o = (str(i * 10 + suffix) for suffix in (6, 7, 8))
            graph[g] = {**generate, "inputs": {**generate["inputs"], "text": text, "seed": brief.seed}}
            graph[d] = {**decode, "inputs": {**decode["inputs"], "codes": [g, 0]}}
            graph[o] = {**save, "inputs": {**save["inputs"], "audio": [d, 0],
                                           "filename_prefix": f"slvideo_{pipeline.worker.run_id}/{name}"}}
        write(output / "request.json", graph)
        pipeline.progress.report("probe", "Drama 3: plain, speaker, speaker + pause")
        pid = pipeline.engine.submit("drama_contract", 1, graph)
        write(output / "submission.json", {"prompt_id": pid, "inputs": variants})
        outputs = None
        deadline = time.monotonic() + 1800
        while not outputs and time.monotonic() < deadline:
            outputs = pipeline.engine.poll("drama_contract", 1, pid)
            if not outputs:
                time.sleep(5)
        if not outputs:
            raise RuntimeError("Drama 3 probe still pending; resume the same command")
        comparison = {"prompt_id": pid, "variants": {}}
        for i, name in enumerate(variants, 1):
            item = outputs[str(i * 10 + 8)]["audio"][0]
            if item["type"] != "output" or item["subfolder"] != f"slvideo_{pipeline.worker.run_id}":
                raise ValueError("Unexpected output path in Drama 3 receipt")
            path = output / (name + Path(item["filename"]).suffix)
            query = urlencode({key: item[key] for key in ("filename", "subfolder", "type")})
            if not path.is_file():
                with urlopen(pipeline.comfy + "/view?" + query, timeout=90) as response, path.open("wb") as target:
                    shutil.copyfileobj(response, target)
            comparison["variants"][name] = {"sha256": sha(path), "seconds": float(pipeline.media_info(path)["format"]["duration"]),
                "asr": pipeline.verify_speech(path, TEXT, label=f"asr_{name}", keywords=[PHRASE])}
        result = read(run / "result.json")
        expected = " ".join(line["narration"] for line in result["narration"])
        comparison["final"] = pipeline.verify_speech(run / "video.mp4", expected, label="asr_final", keywords=[PHRASE])
        comparison["raw"] = {}
        for i, line in enumerate(result["narration"], 1):
            if PHRASE not in line["narration"].casefold():
                continue
            paths = sorted(run.glob(f"voice_{i}_take2.*")) or sorted(run.glob(f"voice_{i}.*"))
            if paths:
                comparison["raw"][str(i)] = pipeline.verify_speech(paths[0], line["narration"], label=f"asr_raw_{i}", keywords=[PHRASE])
        write(output / "comparison.json", comparison)
        write(output / "status.json", {"status": "completed", "prompt_id": pid})
    except Exception as error:
        write(output / "status.json", {"status": "blocked", "reason": str(error)})
        raise
    finally:
        pipeline.close()


if __name__ == "__main__":
    main()
