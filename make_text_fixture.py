from pathlib import Path
from PIL import Image,ImageDraw,ImageFont
p=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
with Image.open(p/'imagegen/request_001/olympus_reference_v1.png') as im:base=im.convert('RGB').resize((1152,648))
font=ImageFont.truetype('C:/Windows/Fonts/segoeuib.ttf',48)
for name,text in [('bad','OLYMPVS M0NS'),('repaired','OLYMPUS MONS')]:
    image=base.copy();draw=ImageDraw.Draw(image)
    draw.rectangle((20,20,700,130),fill='white');draw.text((45,40),text,font=font,fill='black')
    image.save(p/f'qa/text_fixture_{name}.png')
