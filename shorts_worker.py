"""Detached Shorts jobs; uses the existing ComfyUI and ACE-Step adapters."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from shorts_studio import ROOT, asset, read, register, save, uid


def music_key(folder):
    """Advance only past a definite failure before generation, not lost receipts."""
    version = 0
    while True:
        key = "music" if version == 0 else f"music_retry_{version:04d}"
        receipt = folder / "mago_receipts" / key / "result.json"
        if not receipt.is_file():
            return key
        data = read(receipt)
        error = data.get("error", "")
        legacy = version == 0 and isinstance(error, str) and (
            error.startswith("<urlopen error [WinError 10061] ")
            or error in {"ACE-Step: ComfyUI queue is busy", "ACE-Step: Ollama holds a model"})
        if data.get("ok") is not False or not (legacy or data.get("retryable_before_music") is True):
            return key
        version += 1


def produce(root, folder, rec, status):
    kind=rec["kind"]; p=rec["settings"]
    out_ext={"h3":".mp4","voice":".wav","music":".wav","sfx":".wav"}[kind]
    output=root/"media"/(folder.name+out_ext)
    names={"h3":"MiniMax · ","voice":"Drama 3 · ","music":"ACE-Step · ","sfx":"Эффекты H3 · "}
    if output.is_file():
        register(root,output,names[kind]+p["prompt"][:65])
        return output.name
    from remote_worker import RemoteWorker
    progress=SimpleNamespace(heartbeat=lambda:None)
    worker=RemoteWorker(folder,progress)
    if kind=="music":
        status("ACE-Step · генерация музыки")
        worker.initialize()
        r=worker.call("music",music_key(folder),{"caption":p["prompt"],"seed":p["seed"],"duration":p["seconds"]})
        source=Path(r["path"])
    else:
        from adapters import ComfyAdapter, StageBlocked, request
        from comfy_route import collect, graph_for, submit, upload
        from state import Journal
        from avatar_batch import wait
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            endpoint=f"http://127.0.0.1:{sock.getsockname()[1]}"
        journal=Journal(folder/"jobs.sqlite",scope=folder.name)
        try:
            worker.start_tunnel(None,endpoint)
            try:
                health = request(endpoint, "/queue", timeout=5)
                if not all(isinstance(health[k], list) for k in ("queue_running", "queue_pending")):
                    raise ValueError("Invalid ComfyUI queue response")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise StageBlocked("ComfyUI на RTX 4090 не отвечает. В блоке ACE-Step нажмите «Восстановить подключение», затем продолжите это задание.") from exc
            engine=ComfyAdapter(journal,endpoint)
            pipe=SimpleNamespace(engine=engine,journal=journal,comfy=endpoint,progress=progress)
            prefix=f"klevideo_shorts/{folder.name}/take"
            status("MiniMax H3 · очередь 4090" if kind in ("h3","sfx") else "Drama 3 · очередь 4090")
            gp=folder/"graph.json"
            if gp.is_file():
                graph=read(gp)
            elif kind=="sfx":
                graph=graph_for("Short foley recording, no speech or music. Audio foreground: "+p["prompt"],p["seconds"],544,960,p["seed"],[],prefix)
            elif kind=="h3":
                from PIL import Image
                refs=[]
                for i,f in enumerate(p["refs"]):
                    source=asset(root,f,"image")
                    if source.suffix.lower()==".webp":
                        target=folder/f"ref_{i}.png"
                        with Image.open(source) as im: im.convert("RGB").save(target)
                        source=target
                    refs.append(upload(endpoint,source))
                width,height={"544":(544,960),"576":(576,1024),"704":(704,1248)}[p["size"]]
                graph=graph_for(p["prompt"],p["seconds"],width,height,p["seed"],refs,prefix,
                                probe=p["mode"] if p["mode"] in ("first","first_last") else None,quality=p["quality"])
                if p["mode"] in ("ref","text"): graph["8"]["inputs"]["ref_image_size"]=p["ref_size"]
            else:
                from autonomous import PILOT
                graph=read(PILOT/"drama_history.json")["prompt"][2]
                graph.pop("11",None)
                graph["4"]["inputs"]["audio"]=p["voice"]
                graph["6"]["inputs"].update(text="<|speaker:0|> "+p["prompt"],seed=p["seed"])
                graph["8"]["inputs"]["filename_prefix"]=prefix
            if kind in ("h3","sfx"):
                pid=submit(pipe,"take",1,graph,folder)
                status(f"MiniMax H3 · заявка {pid}")
                collect(pipe,"take",1,pid,folder,prefix)
                source=folder/"scene.mp4"
                if kind=="sfx":
                    from shorts_render import execute
                    execute("-i",source,"-map","0:a:0","-vn","-ar",48000,folder/"effects.wav")
                    source=folder/"effects.wav"
            else:
                if not gp.is_file(): save(gp,graph)
                pid=engine.submit("take",1,graph)
                status(f"Drama 3 · заявка {pid}")
                outputs=wait(engine,journal,"take",pid)
                items=outputs.get("8",{}).get("audio",[])
                if len(items)!=1: raise ValueError("Drama 3: ожидалась одна дорожка")
                item=items[0]; name=item["filename"]
                if (not re.fullmatch(r"take_[\w.-]+\.(?:flac|wav)",name) or item["type"]!="output"
                     or item["subfolder"].replace(chr(92),"/")!=prefix.rsplit("/",1)[0]):
                    raise ValueError("Drama 3 вернула неожиданный путь")
                query=urlencode({k:item[k] for k in ("filename","subfolder","type")})
                with urlopen(endpoint+"/view?"+query,timeout=90) as stream, (folder/"voice_input").open("wb") as dst:
                    shutil.copyfileobj(stream,dst)
                from shorts_render import execute
                source=folder/"voice.wav"
                execute("-i",folder/"voice_input","-af",f"atempo={p['tempo']}","-ar",48000,source)
        finally:
            journal.db.close()
            worker.close()
    from shorts_render import probe
    probe(source,"video" if kind=="h3" else "audio")
    temp=output.with_suffix(".partial")
    shutil.copyfile(source,temp)
    temp.replace(output)
    return register(root,output,names[kind]+p["prompt"][:65])


@contextlib.contextmanager
def gpu_lock():
    # Serializes the three engines across Shorts projects; the legacy tools keep their own queue.
    import msvcrt
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/".shorts-gpu.lock").open("a+b") as lock:
        lock.seek(0)
        try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc: raise ValueError("Другой проект Shorts использует очередь GPU. Продолжите это задание позже.") from exc
        try: yield
        finally:
            lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


def run(root,folder):
    rec=read(folder/"request.json")
    value=dict(state="running",created=rec["created"],message="Подготовка")
    lock=threading.Lock(); stop=threading.Event()
    def status(message=None,**updates):
        with lock:
            if message is not None: value["message"]=message
            now=time.time()
            if updates.get("state") in ("done","error"):
                value["finished_at"]=now
            value.update(updates,heartbeat=now)
            save(folder/"status.json",value)
    def pulse():
        while not stop.wait(12): status()
    beat=threading.Thread(target=pulse,daemon=True)
    status();beat.start()
    try:
        if rec["kind"]=="export":
            from shorts_render import render
            result=render(root,folder,rec["settings"],status)
        else:
            with gpu_lock(): result={"asset":produce(root,folder,rec,status)}
        status("Готово",state="done",result=result)
    except Exception as exc:
        status(str(exc)[-900:],state="error")
        raise
    finally:
        stop.set();beat.join()


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
