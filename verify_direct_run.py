"""Audit the completed direct test and compare it with the read-only Mago result."""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from autonomous import HERE, read, write
from remote_worker import sha
from vision import contact_sheet


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    run, baseline = args.run.resolve(), args.baseline.resolve()
    output = run.parent / f"{run.name}_comparison"
    output.mkdir(exist_ok=True)
    write(output / "status.json", {"status": "waiting_for_production"})
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        if (run / "result.json").exists() and read(run / "status.json").get("status") == "completed":
            break
        time.sleep(5)
    else:
        write(output / "status.json", {"status": "blocked", "reason": "Production did not finish within one hour"})
        return
    paths = [run / name for name in ("video.mp4", "result.json", "worker.sqlite", "checkpoints.sqlite")]
    paths.extend(sorted((run / "h3").rglob("*.json")))
    paths.extend(sorted((run / "mago_receipts").rglob("*.json")))
    before = {str(path.relative_to(run)): sha(path) for path in paths}
    result = read(run / "result.json")
    old = read(baseline / "result.json")
    if sha(baseline / "video.mp4") != old["sha256"]:
        raise ValueError("Baseline Mago hash mismatch")
    resume = subprocess.run([sys.executable, HERE / "cli.py", "resume", "--project", run.parent,
                             "--run-id", run.name], capture_output=True, text=True, encoding="utf-8", check=True)
    after = {str(path.relative_to(run)): sha(path) for path in paths}
    if before != after or sha(run / "video.mp4") != result["sha256"]:
        raise ValueError("Completed resume changed output or receipts")
    ffmpeg = HERE / "win32/ffmpeg.exe"
    subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", run / "video.mp4", "-map", "0:v:0",
                    "-map", "0:a:0", "-f", "null", "-"], check=True)
    plan = read(run / "direct_plan.json")
    for shot in plan["shots"]:
        start, end = shot["start_s"], shot["end_s"]
        times = [start + delta * (end - start) for delta in (.03, .47, .49, .51, .53, .96)]
        contact_sheet(ffmpeg, run / "video.mp4", times, output / f"export_{shot['id']}.jpg")
    contact_sheet(ffmpeg, baseline / "video.mp4", [1.555, 6.239, 6.359, 6.479, 6.599, 11.274],
                  output / "mago_baseline.jpg")
    fields = ("duration", "frames", "assembly", "qa", "audio_loudness", "music_under_speech", "speech", "asr", "codex")
    write(output / "comparison.json", {"direct": {k: result.get(k) for k in fields},
           "mago": {k: old.get(k) for k in fields}, "resume_stdout": resume.stdout.strip(),
           "resume_preserved_hashes": True, "resume_preserved_cloud_usage": True,
           "full_decode": True, "sha256_before_and_after_resume": before})
    write(output / "status.json", {"status": "completed"})


if __name__ == "__main__":
    main()
