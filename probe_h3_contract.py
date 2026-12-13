"""Render the two isolated first/last-frame contract probes on the 4090."""
import argparse
from pathlib import Path
from types import SimpleNamespace

from adapters import ComfyAdapter, request
from autonomous import Progress, write
from comfy_route import collect, graph_for, submit, upload
from remote_worker import RemoteWorker
from state import Journal


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("first", type=Path)
    parser.add_argument("last", type=Path)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    progress = Progress(root)
    worker = RemoteWorker(root, progress)
    comfy = "http://127.0.0.1:8189"
    journal = Journal(root / "worker.sqlite")
    pipeline = SimpleNamespace(comfy=comfy, engine=ComfyAdapter(journal, comfy), journal=journal, progress=progress)
    try:
        worker.start_tunnel("http://127.0.0.1:11435", comfy)
        ids = [upload(comfy, path) for path in (args.first, args.last)]
        write(root / "contract.json", {
            "version": request(comfy, "/system_stats")["system"]["comfyui_version"],
            **{name: request(comfy, "/object_info/" + name)[name] for name in
               ("MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo", "Drama3Generate", "SaveVideo")},
        })
        for mode, images in (("first", ids[:1]), ("first_last", ids)):
            progress.report(mode, f"H3: {mode}")
            prefix = f"slvideo_{worker.run_id}/{mode}"
            graph = graph_for("Realistic locked-off macro with transparent ice in a glass of water. Subtle natural movement.",
                              5, 448, 256, 2462026, images, prefix, probe=mode)
            try:
                pid = submit(pipeline, mode, 1, graph, root / mode)
                collect(pipeline, mode, 1, pid, root / mode, prefix)
            except (ValueError, RuntimeError, OSError) as error:
                write(root / mode / "error.json", {"error": str(error)})
        write(root / "status.json", {"status": "finished", "modes": {
            name: (root / name / "output.json").is_file() for name in ("first", "first_last")}})
    finally:
        journal.db.close()
        worker.close()


if __name__ == "__main__":
    main()
