"""Finish the ice test's audio correction from its existing takes and original music."""
import argparse
import time
from pathlib import Path

from autonomous import Pipeline, command, read, write
from mix_video import assemble
from models import Script, VideoBrief


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=Path)
    parser.add_argument("revision", type=Path)
    args = parser.parse_args()
    original, revision = args.original.resolve(), args.revision.resolve()
    revision.mkdir(parents=True, exist_ok=True)
    write(revision / "status.json", {"status": "waiting_for_original_result"})
    deadline = time.monotonic() + 3600
    while not (original / "result.json").exists() and time.monotonic() < deadline:
        time.sleep(5)
    old = read(original / "result.json")
    saved = read(original / "resolved_settings.json")
    brief = VideoBrief.model_validate(saved["brief"])
    script = Script.model_validate(read(original / "script.json"))
    pipeline = Pipeline(revision, brief, script, {"ollama": "", "comfy": ""})
    try:
        music = original / "media/music/music.wav"
        voices = {}
        for segment in old["speech"]:
            i = segment["scene"]
            candidates = sorted(original.glob(f"voice_{i}_take2.*")) or sorted(original.glob(f"voice_{i}.*"))
            voices[i], = candidates
        write(revision / "status.json", {"status": "mixing"})
        audio_result = assemble(pipeline, original / "comfy_master.mp4", music, voices, old["qa"])
        if not audio_result["music_preparation"]:
            raise ValueError("No sustained bed could be recovered from the original music")
        if any(entry["post_duck_music_relative_db"] is None or entry["post_duck_music_relative_db"] < -28
               for entry in audio_result["music_under_speech"]):
            raise ValueError("Measurement shows music still falls too far behind the voice")

        def video_hash(path):
            return command([pipeline.ffmpeg, "-v", "error", "-i", path, "-map", "0:v:0", "-f", "framemd5", "-"]).stdout

        if video_hash(original / "video.mp4") != video_hash(revision / "video.mp4"):
            raise ValueError("Audio correction changed decoded video frames")
        expected = " ".join(line["narration"] for line in old["narration"])
        asr = pipeline.verify_speech(revision / "video.mp4", expected, keywords=["при замерзании"])
        revised = {**old, **audio_result, "asr": asr, "source_run": str(original), "video_frames_unchanged": True,
                   "additional_cloud_calls": 0, "mix_revision": "sustained music bed"}
        write(revision / "brief.json", read(original / "brief.json"))
        write(revision / "resolved_settings.json", saved)
        write(revision / "result.json", revised)
        write(revision / "status.json", {"status": "completed"})
    except Exception as error:
        write(revision / "status.json", {"status": "blocked", "reason": str(error)})
        raise
    finally:
        pipeline.close()


if __name__ == "__main__":
    main()
