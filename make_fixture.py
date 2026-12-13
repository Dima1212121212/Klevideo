from pathlib import Path
from models import Script, Shot
from cli import save
p=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
narrations=['Крупнейший вулкан Солнечной системы — на Марсе.','Это Олимп: огромный вулкан с пологими склонами.','На вершине — следы древних обрушений.']
shots=[Shot(id=f'S{i+1:02d}',duration=5,idea=idea,function='введение' if i==0 else 'раскрытие масштаба',
    subject='Олимп на Марсе',environment='охристая марсианская поверхность',
    action_start='широкий устойчивый орбитальный план',action_end='камера медленно приближается к кальдере',
    camera='медленный плавный dolly-in без вращения',light='низкий боковой солнечный свет',continuity='единая поверхность, одно направление движения',
    forbidden=['текст','извержение','океан','деформация поверхности'],narration=text,pronunciation=text,delivery='[warm, conversational]',sound_layers=['инструментальная музыка ACE-Step'])
    for i,(idea,text) in enumerate(zip(['Олимп на Марсе','Пологие склоны','Кальдера'],narrations))]
s=Script(shots=shots,color_rules='охра и чёрный',scale_rules='иллюстрация без числового масштаба',transitions='прямые стыки по направлению движения',facts=['Крупнейший вулкан Солнечной системы находится на Марсе; NASA Mars Facts'])
save(p/'offline_script.json',s.model_dump())
save(Path(__file__).parent/'schemas/video_brief.json',__import__('models').VideoBrief.model_json_schema())
save(Path(__file__).parent/'schemas/script.json',Script.model_json_schema())
