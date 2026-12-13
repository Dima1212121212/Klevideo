"""Shorts-only routes. Existing Klevideo routes and run storage stay separate."""
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "projects" / "shorts_studio"
REF = Path.home() / "Documents/Media_Work/Reels_03_MiniMax/graphics/telegram_previous_reel.png"
LOCK = threading.RLock()
RUNNING = {}
ID = r"[a-f0-9]{32}"
EXT = {".mp4":"video/mp4",".mov":"video/quicktime",".webm":"video/webm",
       ".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp",
       ".wav":"audio/wav",".flac":"audio/flac",".mp3":"audio/mpeg",".m4a":"audio/mp4",".ogg":"audio/ogg"}
HTML = {"/shorts":"shorts.html","/shorts/":"shorts.html","/shorts.js":"shorts.js","/shorts.css":"shorts.css"}


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def save(p, data):
    t = p.with_name(p.name + ".tmp")
    t.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    t.replace(p)


def uid():
    return secrets.token_hex(16)


def select(root, relative):
    p = root / relative
    if not p.resolve().is_relative_to(root.resolve()):
        raise ValueError("Недопустимый файл")
    return p


def asset(root, key, kind=None):
    if not isinstance(key, str) or not re.fullmatch(ID + r"\.[a-z0-9]+", key):
        raise ValueError("Выберите импортированный файл")
    ext = Path(key).suffix
    if ext not in EXT or (kind and not EXT[ext].startswith(kind + "/")):
        raise ValueError("Файл не подходит для этой дорожки")
    p = select(root, "media/" + key)
    if not p.is_file():
        raise ValueError("Файл не найден")
    return p


def num(v, low, high, label):
    if type(v) not in (int, float) or not low <= v <= high:
        raise ValueError(f"{label}: от {low} до {high}")
    return v


def label(v, limit, name, optional=False):
    if not isinstance(v, str) or len(v) > limit or (not optional and not v.strip()):
        raise ValueError(f"{name}: максимум {limit} символов")
    return v


def validate_job(root, data):
    kind = data.get("kind")
    p = data.get("settings")
    if not isinstance(p, dict):
        raise ValueError("Нет настроек")
    if kind in ("h3","voice","music","sfx"):
        seed = num(p.get("seed"), 0, 2**32-1, "Seed")
        if type(seed) is not int:
            raise ValueError("Seed должен быть целым")
        label(p.get("prompt"), {"h3":16000,"voice":4000,"music":420,"sfx":4000}[kind], "Описание")
        if kind == "h3":
            mode = p.get("mode")
            refs = p.get("refs", [])
            if not isinstance(refs, list) or mode not in ("text","ref","first","first_last"):
                raise ValueError("Выберите режим MiniMax")
            if {"text":len(refs)==0,"ref":1<=len(refs)<=9,"first":len(refs)==1,"first_last":len(refs)==2}[mode] is False:
                raise ValueError("Проверьте число изображений для режима")
            for f in refs: asset(root, f, "image")
            if p.get("quality") not in ("fast4","high8") or p.get("ref_size") not in ("match","max") or p.get("size") not in ("544","576","704"):
                raise ValueError("Проверьте качество и размер MiniMax")
            if mode in ("first","first_last") and p["quality"]!="high8":
                raise ValueError("Подтверждённый режим старт/финиш работает с 8 шагами")
            num(p.get("seconds"),5,15,"Длительность MiniMax")
        elif kind == "voice":
            v = p.get("voice")
            if not isinstance(v,str) or not re.fullmatch(r"[\w .()-]{1,140}\.(wav|flac|ogg|mp3|m4a)",v,re.I) or ".." in v:
                raise ValueError("Укажите имя звукового референса из ComfyUI/input")
            num(p.get("tempo"), .75, 1.5, "Темп")
        else:
            num(p.get("seconds"), 5, 15 if kind=="sfx" else 180, "Длительность")
    elif kind == "export":
        from shorts_render import plan
        plan(root, p)
    else:
        raise ValueError("Неизвестный тип задания")
    return kind,p


def jobs(root):
    result = []
    with LOCK:
        for folder in (root / "jobs").glob("*"):
            try:
                status = read(folder/"status.json")
                proc = RUNNING.get(folder)
                if (not proc or proc.poll() is not None) and status["state"] in ("queued","running"):
                    # A detached worker may still be alive after re-opening the server.
                    stamp = status.get("heartbeat", 0)
                    if __import__("time").time() - stamp > 120 or proc:
                        status.update(state="interrupted", message="Можно продолжить то же задание.")
                payload = read(folder/"request.json")
                result.append(dict(status,id=folder.name,kind=payload["kind"],target=payload.get("target")))
            except (OSError,ValueError,KeyError):
                continue
    return sorted(result,key=lambda x:x.get("created",0),reverse=True)


def launch(root, folder):
    import time
    rec = read(folder/"request.json")
    if any(j["state"] in ("queued","running") and j["id"] != folder.name
           and ((j["kind"]!="export") == (rec["kind"]!="export")) for j in jobs(root)):
        raise ValueError("Дождитесь завершения текущего задания этого типа в проекте")
    stamp=time.time()
    save(folder/"status.json",{"state":"queued","heartbeat":stamp,"created":rec["created"],"message":"Запуск"})
    try:
        with (folder/"worker.log").open("ab") as log:
            RUNNING[folder] = subprocess.Popen([sys.executable,"-u",str(HERE/"shorts_worker.py"),str(root),str(folder)],
                stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                env={**os.environ,"PYTHONUTF8":"1","PYTHONDONTWRITEBYTECODE":"1"},
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except OSError:
        save(folder/"status.json",{"state":"interrupted","created":rec["created"],"message":"Не удалось запустить процесс"})
        raise


def get(handler,path,static,token):
    if path in HTML:
        handler.file(static / HTML[path])
        return True
    if not path.startswith(("/api/shorts","/media/shorts")):
        return False
    try:
        if path == "/api/shorts":
            items=[]
            for f in ROOT.glob("*/project.json"):
                if re.fullmatch(ID,f.parent.name) and f.resolve().is_relative_to(ROOT.resolve()):
                    try: items.append({k:read(f)[k] for k in ("id","title")})
                    except (OSError,ValueError,KeyError): pass
            handler.json({"token":token,"projects":items,"telegram":REF.is_file()})
        elif m:=re.fullmatch(r"/api/shorts/("+ID+r")",path):
            root = select(ROOT,m[1])
            proj=read(root/"project.json")
            handler.json({"project":proj,"assets":asset_index(root),"jobs":jobs(root)})
        elif m:=re.fullmatch(r"/media/shorts/("+ID+r")/("+ID+r"\.[a-z0-9]+)",path):
            root=select(ROOT,m[1]);handler.file(asset(root,m[2]))
        elif m:=re.fullmatch(r"/media/shorts/("+ID+r")/export/("+ID+r")",path):
            folder=select(select(ROOT,m[1]),"jobs/"+m[2])
            if read(folder/"status.json")["state"]!="done": raise ValueError("Экспорт не готов")
            handler.file(folder/"final.mp4")
        else:
            handler.json({"error":"Не найдено"},404)
    except (OSError,ValueError,KeyError):
        handler.json({"error":"Проект или файл недоступен"},404)
    return True


def body(h, max_len=1024*1024):
    n=int(h.headers.get("Content-Length","0"))
    if not 0<n<=max_len: raise ValueError("Слишком большой запрос")
    p=json.loads(h.rfile.read(n))
    if not isinstance(p,dict): raise ValueError("Ожидался объект JSON")
    return p


def register(root, path, title):
    save(path.with_suffix(path.suffix + ".json"), {"title":title})
    return path.name


def asset_index(root):
    result = read(root/"assets.json")
    for entry in (root/"media").glob("*.json"):
        name=entry.stem
        if re.fullmatch(ID + r"\.[a-z0-9]+",name) and (entry.parent/name).is_file():
            try:
                result[name]=read(entry)["title"]
            except (OSError,ValueError,KeyError):
                pass
    return result


def post(h):
    import time
    path=urlsplit(h.path).path
    if not path.startswith("/api/shorts"):
        return False
    try:
        if path == "/api/shorts/music-connection":
            data = body(h, 512)
            if set(data) != {"repair"} or type(data["repair"]) is not bool:
                raise ValueError("Ожидался режим проверки подключения")
            from shorts_music_connection import connection
            h.json(connection(data["repair"]))
            return True
        if path == "/api/shorts":
            title=label(body(h).get("title"),100,"Название")
            key=uid(); root=ROOT/key
            (root/"media").mkdir(parents=True)
            (root/"jobs").mkdir()
            save(root/"assets.json",{})
            save(root/"project.json",dict(id=key,title=title,scenes=[],tracks=[],resolution="1080"))
            h.json({"id":key},201)
            return True
        m=re.fullmatch(r"/api/shorts/("+ID+r")/(save|upload|telegram|run|resume)",path)
        if not m:
            h.json({"error":"Не найдено"},404)
            return True
        root=select(ROOT,m[1]); op=m[2]
        if not (root/"project.json").is_file(): raise ValueError("Проект не найден")
        if op=="upload":
            from urllib.parse import unquote
            name=unquote(h.headers.get("X-File-Name",""))
            ext=Path(name).suffix.lower()
            n=int(h.headers.get("Content-Length","0"))
            if ext not in EXT or not 0<n<=1024**3: raise ValueError("Нужен файл поддерживаемого формата, до 1 ГБ")
            h.connection.settimeout(45)
            p=root/"media"/(uid()+ext);tmp=p.with_suffix(".partial")
            try:
                with tmp.open("xb") as out:
                    left=n
                    while left:
                        chunk=h.rfile.read(min(left,1024*1024))
                        if not chunk: raise ValueError("Загрузка оборвалась")
                        out.write(chunk);left-=len(chunk)
                tmp.replace(p)
            finally: tmp.unlink(missing_ok=True)
            h.json({"asset":register(root,p,name[:180])},201)
        elif op=="telegram":
            import shutil
            if not REF.is_file(): raise ValueError("Плашка из Reels 03 не найдена")
            p=root/"media"/(uid()+".png")
            shutil.copyfile(REF,p)
            h.json({"asset":register(root,p,"Telegram · Reels 03")},201)
        else:
            data=body(h)
            with LOCK:
                if op=="save":
                    cur=read(root/"project.json")
                    cur.update({k:data[k] for k in ("scenes","tracks","resolution","voiceDraft","musicDraft","sfxDraft") if k in data})
                    save(root/"project.json",cur)
                    h.json({"saved":True})
                elif op=="run":
                    kind,p=validate_job(root,data)
                    folder=root/"jobs"/uid()
                    folder.mkdir()
                    save(folder/"request.json",dict(kind=kind,settings=p,target=data.get("target"),created=time.time()))
                    launch(root,folder)
                    h.json({"job":folder.name},202)
                else:
                    key=data.get("id","")
                    if not isinstance(key,str) or not re.fullmatch(ID,key): raise ValueError("Неверный ID")
                    existing=next((j for j in jobs(root) if j["id"]==key),None)
                    if not existing or existing["state"] not in ("interrupted","error"): raise ValueError("Нельзя возобновить это задание")
                    launch(root,root/"jobs"/key)
                    h.json({"job":key},202)
    except (OSError,ValueError,KeyError,TypeError) as err:
        h.json({"error":str(err)},400)
    return True
