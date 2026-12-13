"""Resume a standalone Drama 3 → MiniMax avatar sequence and assemble an MP4."""
import argparse
import json
import shutil
import subprocess
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from urllib.request import urlopen

from adapters import ComfyAdapter
from autonomous import PILOT, read, write
from avatar import ENDPOINT, avatar_graph
from comfy_route import collect, submit, upload, upload_input
from remote_worker import RemoteWorker
from state import Journal


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def wait(engine, journal, entity, pid):
    for _ in range(1440):
        state = journal.get(entity, 1, "comfy")
        if state["state"] == "completed":
            return json.loads(state["output"])
        if result := engine.poll(entity, 1, pid):
            return result
        time.sleep(5)
    raise TimeoutError(f"ComfyUI: {pid}")


def run(root):
    plan = read(root / "plan.json")
    if (root / "final.mp4").is_file() and (root / "status.json").is_file():
        if read(root / "status.json").get("status") == "completed":
            return
    shots = plan["shots"]
    worker = RemoteWorker(root, None)
    journal = Journal(root / "jobs.sqlite", scope=root.name)
    engine = ComfyAdapter(journal, ENDPOINT)
    pipeline = SimpleNamespace(engine=engine, journal=journal, comfy=ENDPOINT)
    speech_ids, video_ids = {}, {}

    def status(stage, **fields):
        value = {"status": stage, "speech": speech_ids, "video": video_ids, **fields}
        write(root / "status.json", value)
        print(value, flush=True)

    try:
        worker.start_tunnel(None, ENDPOINT)
        for shot in shots:
            name = shot["id"]
            folder = root / name
            folder.mkdir(exist_ok=True)
            if shot.get("audio"):
                continue
            graph = read(PILOT / "drama_history.json")["prompt"][2]
            graph.pop("11", None)
            graph["4"]["inputs"]["audio"] = plan["voice"]
            graph["6"]["inputs"].update(text="<|speaker:0|> " + shot["speech"], seed=shot["seed"])
            graph["8"]["inputs"]["filename_prefix"] = f"klevideo_avatar/{root.name}/{name}_voice"
            write(folder / "speech_graph.json", graph)
            speech_ids[name] = engine.submit(name + "_speech", 1, graph)
            status("speech_queued")
        for shot in shots:
            name = shot["id"]
            folder = root / name
            graph_file = folder / "graph.json"
            if graph_file.is_file():
                graph = read(graph_file)
            else:
                audio = root / shot["audio"] if shot.get("audio") else folder / "voice.flac"
                if not audio.is_file():
                    if shot.get("audio"):
                        raise FileNotFoundError(audio)
                    outputs = wait(engine, journal, name + "_speech", speech_ids[name])
                    item = outputs["8"]["audio"][0]
                    if (item["type"] != "output" or item["subfolder"].replace(chr(92), "/") != f"klevideo_avatar/{root.name}"
                            or Path(item["filename"]).name != item["filename"]):
                        raise ValueError("Unexpected Drama 3 output")
                    query = urlencode({key: item[key] for key in ("filename", "subfolder", "type")})
                    partial = audio.with_suffix(".partial")
                    with urlopen(ENDPOINT + "/view?" + query, timeout=90) as response, partial.open("wb") as target:
                        shutil.copyfileobj(response, target)
                    partial.replace(audio)
                normalized = folder / "input.wav"
                tempo = shot.get("tempo", 1)
                for _ in range(2):
                    ffmpeg("-i", audio, "-af", f"atempo={tempo}", "-ac", 1, "-ar", 44100, normalized)
                    with wave.open(str(normalized), "rb") as track:
                        voice_seconds = track.getnframes() / track.getframerate()
                    tail = shot.get("action_tail", 0.3)
                    if voice_seconds <= 15 - tail or tempo >= 1.5:
                        break
                    tempo = min(1.5, tempo * voice_seconds / (14.9 - tail))
                if voice_seconds > 15 - tail:
                    raise ValueError(f"{name}: реплика длится {voice_seconds:.1f} с при темпе ×{tempo:.2f}. "
                                     "Для MiniMax нужна более короткая реплика.")
                write(folder / "timing.json", {"tempo": tempo, "voice_seconds": voice_seconds})
                seconds = max(shot["seconds"], voice_seconds + tail)
                frames = 5 + 17 * ((round(seconds * 24) - 5 + 16) // 17)
                padded = folder / "padded.wav"
                ffmpeg("-i", normalized, "-af", "apad", "-t", frames / 24, padded)
                sound = upload_input(ENDPOINT, padded.read_bytes(), ".wav")
                refs = [upload(ENDPOINT, root / ref) for ref in shot["images"]]
                prompt = shot["prompt"].replace("{voice_end}", f"{voice_seconds:.1f}")
                graph = avatar_graph(prompt, seconds, tuple(plan["size"]), shot["seed"],
                                     refs, f"klevideo_avatar/{root.name}/{name}", sound,
                                     quality=plan["quality"], ref_size=plan.get("ref_size", "match"),
                                     lip_sync=shot.get("show_avatar", True))
            video_ids[name] = submit(pipeline, name, 1, graph, folder)
            status("video_queued")
        for shot in shots:
            name = shot["id"]
            wait(engine, journal, name, video_ids[name])
            collect(pipeline, name, 1, video_ids[name], root / name,
                    f"klevideo_avatar/{root.name}/{name}")
            status("video_collected", scene=name)
        clips = ([root / clip for clip in plan.get("intro", [])]
                 + [root / shot["id"] / "scene.mp4" for shot in shots]
                 + [root / clip for clip in plan.get("outro", [])])
        inputs = [arg for clip in clips for arg in ("-i", clip)]
        width, height = plan["size"]
        speeds = ([1] * len(plan.get("intro", []))
                  + [shot.get("export_tempo", 1) for shot in shots]
                  + [1] * len(plan.get("outro", [])))
        filters = [item for i, speed in enumerate(speeds) for item in (
            f"[{i}:v]setpts=PTS/{speed},scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v{i}]",
            f"[{i}:a]atempo={speed},aformat=sample_rates=44100:channel_layouts=mono[a{i}]")]
        filters.append("".join(f"[v{i}][a{i}]" for i in range(len(clips))) +
                       f"concat=n={len(clips)}:v=1:a=1[v][a]")
        ffmpeg(*inputs, "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
               "-c:v", "libx264", "-crf", 18, "-c:a", "aac", "-movflags", "+faststart", root / "final.partial.mp4")
        (root / "final.partial.mp4").replace(root / "final.mp4")
        status("completed", file="final.mp4")
    except Exception as error:
        status("blocked", reason=str(error))
        raise
    finally:
        journal.db.close()
        worker.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    run(parser.parse_args().project.resolve())
