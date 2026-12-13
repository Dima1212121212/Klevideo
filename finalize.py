"""Postprocess the verified Mago master; never rebuild its cut outside Mago."""
import hashlib,json,pathlib,re,subprocess,sys
from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image,ImageDraw
root=pathlib.Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
version=int(sys.argv[1]) if len(sys.argv)>1 else 1
tag=f'v{version}'
render=root/'renders';render.mkdir(exist_ok=True);qa=root/'qa';qa.mkdir(exist_ok=True)
output=render/f'Olympus_local_pilot_{tag}.mp4';ff=get_ffmpeg_exe()
if output.exists():raise SystemExit('Version already exists; create a new version explicitly')
def run(args):return subprocess.run([ff,'-hide_banner','-nostdin',*map(str,args)],capture_output=True,check=True)
vf='scale=768:432:force_original_aspect_ratio=decrease,pad=768:432:(ow-iw)/2:(oh-ih)/2:black,fps=24,trim=duration=15,setpts=PTS-STARTPTS'
run(['-i',root/f'mago_master_{tag}.mp4','-i',root/'audio/mix_master_v1.wav','-map','0:v:0','-map','1:a:0','-vf',vf,'-af','atrim=duration=15,asetpts=PTS-STARTPTS','-c:v','libx264','-preset','slow','-crf','18','-pix_fmt','yuv420p','-r','24','-video_track_timescale','12288','-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709','-c:a','aac','-b:a','256k','-ar','48000','-movflags','+faststart','-map_metadata','-1',output])
decode=run(['-i',output,'-vf','showinfo','-an','-f','null','-'])
stderr=decode.stderr.decode(errors='replace')
pts=[float(x) for x in re.findall(r'\bn:\s*\d+\s+pts:\s*\d+\s+pts_time:([0-9.]+)',stderr)]
gaps=[i for i,(a,b) in enumerate(zip(pts,pts[1:])) if abs(b-a-1/24)>.0001]
audio_result=run(['-i',output,'-af','loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json','-vn','-f','null','-'])
audio_log=audio_result.stderr.decode(errors='replace');levels=json.loads(audio_log[audio_log.rfind('{'):audio_log.rfind('}')+1])
sheet=Image.new('RGB',(1152,960),'#15151a');draw=ImageDraw.Draw(sheet)
for i,t in enumerate([.25,1.5,3,4.9,5.25,7,9,10.3,10.6,12,13.5,14.9]):
    path=qa/f'final_{tag}_frame_{i:02d}.jpg'
    run(['-y','-ss',t,'-i',output,'-frames:v','1','-vf','scale=384:216','-update','1',path])
    x=i%3*384;y=i//3*240;sheet.paste(Image.open(path),(x,y));draw.text((x+8,y+220),f'{t:.2f}s',fill='white')
sheet.save(qa/f'final_contact_{tag}.jpg',quality=94)
result={'file':str(output),'sha256':hashlib.sha256(output.read_bytes()).hexdigest(),'assembly':'Mago 0.20.2 Timeline export; FFmpeg postprocess/voice/music only',
    'width':768,'height':432,'fps':24,'frames':len(pts),'video_end_s':pts[-1]+1/24 if pts else None,'pts_gaps':gaps,
    'full_decode':True,'audio_loudness':levels,'both_audio_sources':['Drama 3 Klenov','ACE-Step 1.5 2B turbo'],
    'original_h3_audio_discarded':True,'master_trim_note':'Mago master has 372 frames (15.5s); final trims 12 ending visual frames; cut order from Mago retained',
    'speech_samples_preserved_before_mix':json.loads((qa/'audio_manifest.json').read_text(encoding='utf-8'))['all_decoded_voice_samples_preserved'],
    'technical_pass':len(pts)==360 and not gaps and abs(float(levels['input_i'])+16)<=.7 and float(levels['input_tp'])<=-1.5,
    'human_listening':False,'human_artistic_acceptance':False,'local_vision_qa':'pending','visual_pass':False,'version':version}
(qa/f'final_validation_{tag}.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
(qa/'final_validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
(qa/f'final_decode_{tag}.log').write_text(stderr,encoding='utf-8')
print(json.dumps(result,ensure_ascii=False,indent=2))
