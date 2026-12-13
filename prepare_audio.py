"""Preserve the real Drama take, insert only measured pauses, duck local ACE music."""
import hashlib,json,subprocess
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
import sys
sys.path.insert(0,str(ROOT.parents[2]))
from imageio_ffmpeg import get_ffmpeg_exe
ff=get_ffmpeg_exe();audio=ROOT/'audio';audio.mkdir(exist_ok=True)
def run(args):return subprocess.run([ff,'-hide_banner','-nostdin','-y',*map(str,args)],capture_output=True,check=True)
raw=run(['-i',ROOT/'narration_v1.flac','-ar','48000','-ac','1','-f','f32le','pipe:1']).stdout
samples=np.frombuffer(raw,dtype='<f4');out=np.zeros(15*48000,dtype='<f4')
segments=[(0,round(4.18*48000),round(.25*48000)),(round(4.18*48000),round(5.76*48000),round(5.25*48000)),(round(5.76*48000),len(samples),round(10.25*48000))]
for start,end,target in segments:
    if target+end-start>len(out):raise ValueError('Voice does not fit; no truncation allowed')
    out[target:target+end-start]=samples[start:end]
voice=audio/'narration_timeline_v1.wav'
subprocess.run([ff,'-v','error','-nostdin','-y','-f','f32le','-ar','48000','-ac','1','-i','pipe:0','-c:a','pcm_f32le',str(voice)],input=out.tobytes(),check=True)
preserved=all(np.array_equal(samples[a:b],out[c:c+b-a]) for a,b,c in segments)
filtergraph='[0:a]volume=0.16,afade=t=in:d=0.4,afade=t=out:st=13.8:d=1.2[music];[1:a]asplit=2[side][dry];[music][side]sidechaincompress=threshold=0.025:ratio=6:attack=10:release=300[duck];[dry][duck]amix=inputs=2:duration=first:normalize=0:dropout_transition=0[mix]'
mixed=audio/'mix_pre_normalize_v1.wav'
run(['-i',ROOT/'music_v1.wav','-i',voice,'-filter_complex',filtergraph,'-map','[mix]','-t','15','-c:a','pcm_f32le',mixed])
result=run(['-i',mixed,'-af','loudnorm=I=-16:TP=-1.8:LRA=11:print_format=json','-f','null','-'])
stderr=result.stderr.decode(errors='replace');measurement=json.loads(stderr[stderr.rfind('{'):stderr.rfind('}')+1])
normalizer='loudnorm=I=-16:TP=-1.8:LRA=11:measured_I={input_i}:measured_TP={input_tp}:measured_LRA={input_lra}:measured_thresh={input_thresh}:offset={target_offset}:linear=true'.format(**measurement)
run(['-i',mixed,'-af',normalizer,'-ar','48000','-c:a','pcm_s24le',audio/'mix_master_v1.wav'])
manifest={'source_sha256':hashlib.sha256((ROOT/'narration_v1.flac').read_bytes()).hexdigest(),'all_decoded_voice_samples_preserved':preserved,'time_stretch':1.0,'segments_samples':segments,'sample_rate':48000,'sample_count':len(out),'speech_source':'real Drama 3 Klenov probe','asr_words_source':'qa/narration_asr.json','cuts_source':'ASR gaps with margins; no human listening claimed','mix':filtergraph,'normalization':measurement,'target_lufs':-16,'target_dbtp':-1.8}
(ROOT/'qa/audio_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(manifest,ensure_ascii=False,indent=2))
