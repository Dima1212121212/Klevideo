import math
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from comfy_route import graph_for
from shorts_render import execute, gain, render
from shorts_studio import validate_job


class ShortsStudioTests(unittest.TestCase):
    def test_generation_parameters_and_modes(self):
        p=dict(mode="text",refs=[],quality="high8",size="544",ref_size="match",seconds=5,seed=4,prompt="Keep my prompt")
        self.assertEqual(validate_job(Path.cwd(),dict(kind="h3",settings=p)),("h3",p))
        g=graph_for(p["prompt"],5,544,960,4,[],"shorts/demo",quality=p["quality"])
        self.assertEqual(g["8"]["inputs"]["prompt"],p["prompt"])
        self.assertEqual(g["12"]["inputs"]["steps"],8)
        self.assertEqual(g["16"]["inputs"]["audio"],["15",0])
        for bad in (dict(seed=-1),dict(mode="first_last"),dict(quality="unknown"),dict(seconds=2)):
            with self.assertRaises(ValueError):
                validate_job(Path.cwd(),dict(kind="h3",settings={**p,**bad}))

    def test_gain_interval_validation(self):
        with self.assertRaises(ValueError):
            gain(-12,[dict(start=0,end=2,db=-4),dict(start=1,end=3,db=3)],4)

    def test_vertical_render_and_actual_gain(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);media=root/"media";media.mkdir();out=root/"job";out.mkdir()
            video="1"*32+".mp4";audio="2"*32+".wav";badge="3"*32+".png"
            execute("-f","lavfi","-i","color=c=0x172346:s=320x180:r=24:d=3",
                    "-c:v","libx264","-pix_fmt","yuv420p",media/video)
            execute("-f","lavfi","-i","sine=frequency=750:sample_rate=48000:duration=3",media/audio)
            from PIL import Image
            Image.new("RGBA",(140,30),(200,10,170,200)).save(media/badge)
            s=dict(source=video,start=0,end=1,speed=1,layout="blur",
                   overlays=[dict(file=badge,start=.15,end=.75,width=50,x=55,y=80)])
            t=dict(file=audio,start=0,offset=0,length=2,db=-6,bands=[dict(start=0,end=1,db=-12)])
            result=render(root,out,dict(resolution="540",scenes=[s,{**s,"layout":"chroma","background":badge,"color":"#172346"}],tracks=[t]),lambda _:None)
            self.assertEqual([result[k] for k in ("width","height","fps")],[540,960,24])
            raw=subprocess.check_output(["ffmpeg","-hide_banner","-loglevel","error","-i",str(out/"final.mp4"),
                                         "-map","0:a","-ac","1","-ar","48000","-f","s16le","-"])
            pcm=[v[0] for v in struct.iter_unpack("<h",raw)]
            def rms(a,b):
                window=pcm[round(a*48000):round(b*48000)]
                return math.sqrt(sum(v*v for v in window)/len(window))
            measured=20*math.log10(rms(1.15,1.8)/rms(.15,.8))
            self.assertAlmostEqual(measured,12,delta=.5)


    def test_aac_with_no_start_pts_starts_at_timeline_15_after_source_trim(self):
        # A phone recording in this project was ADTS AAC despite its .m4a extension.
        # Distinct silence before the trim boundary detects a misplaced source in-point.
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); media=root/"media"; media.mkdir(); out=root/"job"; out.mkdir()
            video="4"*32+".mp4"; audio="5"*32+".m4a"
            execute("-f","lavfi","-i","color=c=black:s=144x256:r=24:d=5.17",
                    "-c:v","libx264","-pix_fmt","yuv420p",media/video)
            execute("-f","lavfi","-i",r"aevalsrc=if(lt(t\,0.37)\,0\,0.4*sin(2*PI*623*t)):s=48000:d=6.25",
                    "-ac",2,"-c:a","aac","-f","adts",media/audio)
            scene=dict(source=video,start=0,end=124/24,speed=1,layout="fill")
            narration=dict(file=audio,start=15,offset=0.37,length=None,db=0,bands=[])
            render(root,out,dict(resolution="540",scenes=[scene]*4,tracks=[narration]),lambda _:None)
            raw=subprocess.check_output(["ffmpeg","-hide_banner","-loglevel","error","-i",str(out/"final.mp4"),
                                         "-map","0:a","-ac","1","-ar","48000","-f","s16le","-"])
            pcm=[v[0] for v in struct.iter_unpack("<h",raw)]
            first=next(i/48000 for i,v in enumerate(pcm) if abs(v)>300)
            self.assertAlmostEqual(first,15,delta=.055)
            self.assertLess(max(abs(v) for v in pcm[:round(14.97*48000)]),10)
            self.assertGreater(max(abs(v) for v in pcm[round(15.06*48000):round(15.2*48000)]),800)


if __name__=="__main__":
    unittest.main()
