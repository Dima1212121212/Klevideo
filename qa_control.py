import hashlib,json,subprocess,sys
from pathlib import Path
from PIL import Image,ImageDraw
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from imageio_ffmpeg import get_ffmpeg_exe
p=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
source=p/'control_S01_v1.mp4'; out=p/'qa';out.mkdir(exist_ok=True)
ff=get_ffmpeg_exe(); samples={}; hashes=[]; n=0
proc=subprocess.Popen([ff,'-v','error','-i',str(source),'-map','0:v:0','-f','rawvideo','-pix_fmt','rgb24','pipe:1'],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
size=768*432*3
while True:
    data=proc.stdout.read(size)
    if not data: break
    if len(data)!=size: raise ValueError('Incomplete frame')
    hashes.append(hashlib.sha256(data).hexdigest())
    if n in [0,24,48,72,96,123]: samples[n]=Image.frombytes('RGB',(768,432),data)
    n+=1
stderr=proc.stderr.read().decode(errors='replace'); code=proc.wait()
sheet=Image.new('RGB',(1152,480),'#15151a');draw=ImageDraw.Draw(sheet)
for i,(frame,img) in enumerate(samples.items()):
    x=(i%3)*384;y=(i//3)*240;sheet.paste(img.resize((384,216)),(x,y));draw.text((x+8,y+220),f'{frame/24:.3f}s / frame {frame}',fill='white')
sheet.save(out/'control_contact.jpg',quality=93)
hist=json.loads((p/'h3_control_history.json').read_text(encoding='utf-8'))
events=hist['status']['messages'];t0=next(x[1]['timestamp'] for x in events if x[0]=='execution_start');t1=next(x[1]['timestamp'] for x in events if x[0]=='execution_success')
resources=json.loads((p/'h3_resource_samples.json').read_text(encoding='utf-8'))
result={'artifact':'control_S01_v1.mp4','mode':'direct_comfy_control_not_mago_pilot','sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
    'decode_exit':code,'decode_errors':stderr,'decoded_frames':n,'fps':24,'duration_s':n/24,'expected_requested_s':5,'master_exact_duration_pass':False,
    'width':768,'height':432,'identical_adjacent_frames':sum(a==b for a,b in zip(hashes,hashes[1:])),
    'generation_wall_s':(t1-t0)/1000,'sampled_peak_gpu_mib':max(int(x['gpu'].split(',')[0]) for x in resources),
    'sampled_peak_system_ram_bytes':max(x['ram_used_bytes'] for x in resources),'resource_sampling_note':'sampling started after submit; observed peaks are lower bounds; system totals, WDDM per-process VRAM unavailable',
    'drama3_present':False,'ace_step_present':False,'mago_export':False,'audio_listened':False,'human_quality_accepted':False}
(out/'control_validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(result,ensure_ascii=False,indent=2))
