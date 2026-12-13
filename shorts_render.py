"""Deterministic 9:16 compositing and audio mixing for Shorts."""
import math
import re
import shutil
import subprocess
from pathlib import Path

from shorts_studio import asset, num, save

FPS=24
SIZES={"540":(540,960),"1080":(1080,1920)}


def ff(*args, timeout=600, cwd=None):
    pinned=Path(__file__).with_name("win32")/"ffmpeg.exe"
    exe=str(pinned) if pinned.is_file() else shutil.which("ffmpeg")
    if not exe: raise ValueError("FFmpeg не найден в PATH")
    return subprocess.run([exe,"-nostdin","-hide_banner",*map(str,args)],capture_output=True,
                          text=True,encoding="utf-8",errors="replace",timeout=timeout,cwd=cwd)


def execute(*args,cwd=None):
    r=ff("-v","error","-y",*args,cwd=cwd)
    if r.returncode:
        raise ValueError("FFmpeg: "+r.stderr.strip()[-900:])


def probe(path, kind):
    r=ff("-i",path,timeout=25)
    s=r.stderr
    if not re.search(r"Stream #.*: "+("Video" if kind=="video" else "Audio")+":",s):
        raise ValueError("Не читается "+path.name)
    m=re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)",s)
    if not m: raise ValueError("Не определена длительность "+path.name)
    h,mn,sec=map(float,m.groups())
    return 3600*h+60*mn+sec,bool(re.search(r"Stream #.*: Audio:",s))


def fit(w,h,crop=True):
    mode="increase" if crop else "decrease"
    finish=f"crop={w}:{h}" if crop else f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
    return f"scale={w}:{h}:force_original_aspect_ratio={mode},{finish},setsar=1"


def check_window(start,end,limit,label):
    num(start,0,limit,label)
    num(end,0,limit+.001,label)
    if end-start < .01: raise ValueError(label+": конец должен быть после начала")


def gain(base, bands, duration):
    num(base,-60,24,"Громкость, дБ")
    if not isinstance(bands,list) or len(bands)>16: raise ValueError("До 16 интервалов громкости на дорожку")
    expr=str(base)
    last=0
    for b in sorted(bands,key=lambda a:a["start"]):
        a,z,v=(b[k] for k in ("start","end","db"))
        check_window(a,z,duration,"Интервал громкости")
        if a<last: raise ValueError("Интервалы громкости не должны перекрываться")
        last=z
        expr+=f"+if(gte(t,{a})*lt(t,{z}),{num(v,-60,24,'Поправка, дБ')},0)"
    return f"volume='pow(10,({expr})/20)':eval=frame"


def plan(root,p):
    w,h=SIZES.get(p.get("resolution"),(0,0))
    if not w: raise ValueError("Выберите разрешение экспорта")
    scenes=p.get("scenes"); tracks=p.get("tracks",[])
    if not isinstance(scenes,list) or not 1<=len(scenes)<=24: raise ValueError("От 1 до 24 сцен")
    if not isinstance(tracks,list) or len(tracks)>16: raise ValueError("До 16 аудиодорожек")
    checked=[]
    for i,s in enumerate(scenes,1):
        src=asset(root,s.get("source"),"video")
        actual,has_audio=probe(src,"video")
        start=num(s.get("start",0),0,actual,f"Сцена {i}, начало")
        requested=s.get("end")
        end=num(requested,0,actual+.015,f"Сцена {i}, конец") if requested not in ("",None) else actual
        speed=num(s.get("speed",1),.5,2,"Скорость")
        frames=round((end-start)*FPS/speed)
        if frames<3: raise ValueError(f"Сцена {i} слишком короткая")
        duration=frames/FPS
        mode=s.get("layout","fill")
        if mode not in ("fill","blur","inset","chroma"): raise ValueError("Неизвестный вид фона")
        bg=asset(root,s["background"]) if s.get("background") and mode in ("inset","chroma") else None
        if bg and bg.suffix not in {".png",".jpg",".jpeg",".webp",".mp4",".mov",".webm"}: raise ValueError("Фон: изображение или видео")
        if mode in ("inset","chroma") and not bg: raise ValueError(f"Сцена {i}: выберите файл фона")
        key=s.get("color","#00ff00")
        if not isinstance(key,str) or not re.fullmatch(r"#[0-9a-fA-F]{6}",key): raise ValueError("Выберите цвет хромакея")
        overlays=[]
        items=s.get("overlays",[])
        if not isinstance(items,list) or len(items)>8: raise ValueError("До 8 плашек в сцене")
        for o in items:
            f=asset(root,o.get("file"),"image")
            a=o.get("start",0); z=o.get("end")
            z=duration if z in ("",None) else z
            check_window(a,z,duration,"Плашка")
            x=num(o.get("x",50),0,100,"Положение X")
            y=num(o.get("y",88),0,100,"Положение Y")
            width=num(o.get("width",64),5,100,"Ширина")
            overlays.append((f,a,z,x,y,width))
        volume=gain(s.get("db",0),s.get("bands",[]),duration)
        checked.append(dict(src=src,start=start,speed=speed,duration=duration,frames=frames,mode=mode,bg=bg,
                            key=key,overlays=overlays,volume=volume,bg_offset=num(s.get("backgroundOffset",0),0,180,"Смещение фона"),audio=has_audio and not s.get("mute",False)))
    duration=sum(x["frames"] for x in checked)/FPS
    if duration>180: raise ValueError("Ролик не должен превышать 180 секунд")
    audio=[]
    for t in tracks:
        f=asset(root,t.get("file"),"audio")
        actual,_=probe(f,"audio")
        begin=num(t.get("start",0),0,duration,"Позиция аудио")
        offset=num(t.get("offset",0),0,actual,"Обрезка аудио")
        length=t.get("length")
        length=min(actual-offset,duration-begin) if length in ("",None) else num(length,0,min(actual-offset+.015,duration-begin+.001),"Длина дорожки")
        if length<.03: raise ValueError("Аудиодорожка находится за пределами ролика")
        audio.append((f,begin,offset,length,gain(t.get("db",0),t.get("bands",[]),length)))
    return w,h,checked,audio,duration


def render(root,folder,p,status):
    w,h,scenes,tracks,duration=plan(root,p)
    temp=folder/"final.partial.mp4"
    parts=[]
    for i,s in enumerate(scenes,1):
        status(f"Сборка сцены {i}/{len(scenes)}")
        d=s["duration"]; speed=s["speed"]; st=s["start"]
        args=["-ss",st,"-i",s["src"]]
        layout=s["mode"]; bg=s["bg"]; input_index=1
        head=f"[0:v]setpts=(PTS-STARTPTS)/{speed},fps={FPS},tpad=stop_mode=clone:stop_duration=0.2"
        if layout=="fill":
            filters=[head+","+fit(w,h)+"[v0]"]
        elif layout=="blur":
            filters=[head+",split[b][f]",f"[b]{fit(w,h)},scale=135:240,boxblur=7:2,scale={w}:{h}[back]",
                     f"[f]scale={w}:{h}:force_original_aspect_ratio=decrease,setsar=1[front]",
                     "[back][front]overlay=(W-w)/2:(H-h)/2[v0]"]
        else:
            if bg.suffix.lower() in (".png",".jpg",".jpeg",".webp"):
                args+=["-loop","1","-i",bg]
            else:
                origin=s["bg_offset"]
                if origin:
                    period=probe(bg,"video")[0]
                    origin=origin%period if period>0 else 0
                args+=["-stream_loop","-1","-ss",origin,"-i",bg]
            input_index+=1
            filters=[f"[1:v]fps={FPS},{fit(w,h)}[back]"]
            if layout=="inset":
                iw=(round(w*.80)//2)*2; ih=(round(h*.80)//2)*2
                filters.append(head+f",scale={iw}:{ih}:force_original_aspect_ratio=decrease,setsar=1[front]")
            else:
                filters.append(head+","+fit(w,h)+f",chromakey=0x{s['key'][1:]}:0.16:0.06[front]")
            filters.append("[back][front]overlay=(W-w)/2:(H-h)/2[v0]")
        prev="v0"
        for k,(path,a,z,x,y,width) in enumerate(s["overlays"],1):
            args+=["-loop","1","-i",path]
            filters.extend([f"[{input_index}:v]format=rgba,scale={round(w*width/100)}:-1[o{k}]",
                            f"[{prev}][o{k}]overlay=x='(W-w)*{x/100}':y='(H-h)*{y/100}':enable='gte(t,{a})*lt(t,{z})'[v{k}]"])
            input_index+=1;prev=f"v{k}"
        filters.append(f"[{prev}]trim=end_frame={s['frames']},setpts=PTS-STARTPTS,format=yuv420p[v]")
        if s["audio"]:
            filters.append(f"[0:a]asetpts=PTS-STARTPTS,atempo={speed},aformat=sample_rates=48000:channel_layouts=stereo,apad,atrim=duration={d},{s['volume']}[a]")
        else:
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d}[a]")
        part=folder/f"part_{i:02}.mkv"
        execute(*args,"-filter_complex_threads",1,"-filter_complex",";".join(filters),"-map","[v]","-map","[a]","-t",d,
                "-c:v","libx264","-preset","veryfast","-threads",4,"-crf",18,"-c:a","pcm_s16le",part)
        parts.append(part.name)
    cuts=folder/"cuts.txt";cuts.write_text("".join(f"file '{x}'\n" for x in parts),encoding="ascii")
    status("Сведение звука и проверка MP4")
    args=["-f","concat","-safe","1","-i",cuts.name]
    filters=[]
    for i,(f,begin,offset,length,volume) in enumerate(tracks,1):
        args+=["-i",f]
        # ADTS AAC can carry a different or missing packet clock even when named
        # .m4a. Trim and position against the decoded 48 kHz sample clock, not
        # that clock: a time-based atrim after adelay could discard its silence.
        delay=round(begin*48000)
        start_sample=round(offset*48000)
        stop_sample=start_sample+round(length*48000)
        total_samples=round(duration*48000)
        filters.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                       f"atrim=start_sample={start_sample}:end_sample={stop_sample},asetpts=N/SR/TB,{volume},"
                       f"adelay={delay}S|{delay}S,asetpts=N/SR/TB,"
                       f"apad=whole_len={total_samples},atrim=end_sample={total_samples}[t{i}]")
    if tracks:
        filters.append(f"[0:a]apad,atrim=duration={duration}[base]")
        filters.append("[base]"+"".join(f"[t{i}]" for i in range(1,len(tracks)+1))+
                       f"amix=inputs={len(tracks)+1}:duration=first:dropout_transition=0,volume={len(tracks)+1},alimiter=limit=0.96:level=0[a]")
        args+=["-filter_complex",";".join(filters),"-map","0:v","-map","[a]"]
    else:
        args+=["-map","0:v","-map","0:a","-af","alimiter=limit=0.96:level=0"]
    execute(*args,"-c:v","copy","-c:a","aac","-b:a","256k","-t",duration,"-movflags","+faststart",temp,cwd=folder)
    got,has=probe(temp,"video")
    if not has or abs(got-duration)>.12: raise ValueError(f"Экспорт: неожиданная длительность {got}/{duration}")
    execute("-xerror","-i",temp,"-map","0:v","-map","0:a","-f","null","-")
    temp.replace(folder/"final.mp4")
    result=dict(seconds=round(got,3),width=w,height=h,fps=FPS,scenes=len(scenes),audio_tracks=len(tracks))
    save(folder/"verification.json",result)
    return result
