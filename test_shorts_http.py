"""Local HTTP acceptance test; --demo imports the user's sample reel files by copy."""
import argparse
import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request,urlopen


def main(demo,gpu=False):
    host="http://127.0.0.1:8765"
    def get(path):
        with urlopen(host+path,timeout=20) as r: return r.read()
    def req(path,data=None,headers=None,token=None):
        if data is None: return json.loads(get(path))
        h={"Origin":host,"X-Studio-Token":token or auth,
           "Content-Type":"application/json",**(headers or {})}
        raw=json.dumps(data).encode() if isinstance(data,dict) else data
        try:
            with urlopen(Request(host+path,data=raw,headers=h),timeout=45) as r: return json.load(r)
        except HTTPError as e:
            raise RuntimeError(f"{e.code} {e.read().decode()}") from e
    assert b"Shorts Studio" in get("/")
    assert b"id=\"editor\"" in get("/shorts")
    legacy=req("/api/runs"); assert "runs" in legacy and "token" in legacy
    auth=req("/api/shorts")["token"]
    try: req("/api/shorts",{"title":"must not exist"},token="wrong")
    except RuntimeError as err: assert "403" in str(err)
    else: raise AssertionError("mutation without valid token")
    if gpu:
        from remote_worker import RemoteWorker
        raw=RemoteWorker(Path.cwd(),None).ssh("""
$gpu = (nvidia-smi --query-gpu=memory.free,utilization.gpu --format=csv,noheader,nounits) -split ','
$q=Invoke-RestMethod http://127.0.0.1:8188/queue -TimeoutSec 5
$o=@()
try {$o=@((Invoke-RestMethod http://127.0.0.1:11434/api/ps -TimeoutSec 5).models)} catch {}
@{free=[int]$gpu[0];util=[int]$gpu[1];active=@($q.queue_running).Count+@($q.queue_pending).Count;ollama=$o.Count} | ConvertTo-Json -Compress
""")
        state=json.loads(raw)
        if state["free"]<19000 or state["util"]>=10 or state["active"] or state["ollama"]:
            print(json.dumps({"gpu_smoke":"deferred_busy",**state}));return
        pid=req("/api/shorts",{"title":"Проверка генерации · 4090"})["id"]
        url="/api/shorts/"+pid
        cases=[
            ("h3",dict(prompt="A single small white ceramic sphere sits on a dark table. Slow dolly in, no lettering.",mode="text",quality="fast4",size="544",ref_size="match",refs=[],seconds=5,seed=17)),
            ("voice",dict(prompt="Это проверка звуковой дорожки.",voice="klenov_4.ogg",tempo=1,seed=17)),
            ("sfx",dict(prompt="A single brief wooden door knock followed by silence.",seconds=5,seed=17)),
            ("music",dict(prompt="Soft short ambient synth sting. Instrumental, no voice.",seconds=5,seed=17))]
        for kind,settings in cases:
            job=req(url+"/run",{"kind":kind,"settings":settings})["job"]
            print(json.dumps({"kind":kind,"project":pid,"job":job}),flush=True)
            for _ in range(150):
                j=next(x for x in req(url)["jobs"] if x["id"]==job)
                if j["state"]=="done":
                    assert j["result"]["asset"] in req(url)["assets"]
                    print(json.dumps({"kind":kind,"result":j["result"]}),flush=True)
                    break
                if j["state"]=="error": raise RuntimeError(j["message"])
                time.sleep(2)
            else: raise TimeoutError("This job may still be active; collect its existing result: "+job)
        return
    if not demo: print("Legacy routes, Shorts, and mutation protection OK");return
    base=Path.home()/"Documents/Media_Work"
    reel=base/"Reels_03_MiniMax"
    pid=req("/api/shorts",{"title":"Демо · монтаж на материалах Reels 02 и 03"})["id"]
    url="/api/shorts/"+pid
    def upload(f): return req(url+"/upload",f.read_bytes(),{"Content-Type":"application/octet-stream","X-File-Name":quote(f.name)})["asset"]
    host_clip=upload(base/"Reels_02/reel_parts/01.mp4")
    b_roll=upload(reel/"video/04_tech_ocean.mp4")
    music=upload(reel/"audio/ACE-Step_Instrumental.wav")
    still=upload(reel/"generation/reel3_hook_start.png")
    badge=req(url+"/telegram",{})["asset"]
    scenes=[
       dict(id="intro",name="Авторская запись",source=host_clip,start=0,end=1.5,speed=1,
            layout="inset",background=still,db=0,overlays=[]),
       dict(id="ocean",name="MiniMax · океан",source=b_roll,start=.5,end=3,speed=1,
            layout="fill",db=0,mute=True,overlays=[dict(file=badge,start=.4,end=2.4,width=60,x=50,y=85)])]
    tracks=[dict(name="Музыка ACE-Step",file=music,start=0,offset=0,length=4,db=-10,bands=[dict(start=0,end=1.5,db=-12)])]
    p=dict(scenes=scenes,tracks=tracks,resolution="540")
    req(url+"/save",p)
    q=req(url)
    assert q["project"]["scenes"]==scenes and len(q["assets"])==5
    ticket=req(url+"/run",{"kind":"export","settings":p})["job"]
    for _ in range(110):
        q=req(url)
        j=next(j for j in q["jobs"] if j["id"]==ticket)
        if j["state"]=="done": break
        if j["state"]=="error": raise RuntimeError(j["message"])
        time.sleep(.6)
    else: raise TimeoutError("Export did not finish")
    assert abs(j["result"]["seconds"]-4)<.08,j
    assert {k:v for k,v in j["result"].items() if k!="seconds"}==dict(width=540,height=960,fps=24,scenes=2,audio_tracks=1),j
    with urlopen(Request(host+"/media/shorts/"+pid+"/export/"+ticket,headers={"Range":"bytes=0-4095"})) as r:
        assert r.status==206 and b"ftyp" in r.read()
    print(json.dumps(dict(project=pid,export=ticket,verification=j["result"]),ensure_ascii=False))


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--demo",action="store_true")
    p.add_argument("--gpu",action="store_true");args=p.parse_args();main(args.demo,args.gpu)
