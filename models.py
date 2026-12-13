from __future__ import annotations
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VOICES = {'klenov': {'id':'klenov','language':'ru','reference':'Klenov.m4a',
                     'timbre':'мужской; внешний вид/подача требуют слуховой проверки',
                     'delivery':'нейтральная научно-популярная'}}

def duration_bounds(value: str) -> tuple[float,float] | None:
    if value == 'auto': return None
    if re.fullmatch(r'\d+:\d{2}', value):
        m,s=map(int,value.split(':'))
        if s>=60: raise ValueError('Секунды в m:ss должны быть <60')
        lo=hi=m*60+s
    elif re.fullmatch(r'\d+(?:\.\d+)?(?:[-–]\d+(?:\.\d+)?)?s',value):
        parts=re.split('[-–]',value[:-1]); lo=float(parts[0]); hi=float(parts[-1])
    else: raise ValueError('Длительность: 90s, 1:30, 60–90s или auto')
    if not 0<lo<=hi<=3600: raise ValueError('Длительность должна быть 0..3600s, min<=max')
    return lo,hi

class VideoBrief(BaseModel):
    model_config=ConfigDict(extra='forbid')
    idea: str
    duration: str='auto'
    style: str='auto'
    voice: str='auto'
    voice_hint: str=''
    voice_reference: str=''
    audience: str='auto'
    language: str='auto'
    aspect: str='auto'
    purpose: str='auto'
    width: int=Field(default=768,ge=256,le=3840)
    height: int=Field(default=432,ge=256,le=2160)
    fps: int=Field(default=24,ge=1,le=60)
    quality: Literal['fast4','high8']='fast4'
    seed: int=Field(default=2462026,ge=0,le=2**32-1)
    imagegen_limit: int=Field(default=8,ge=0,le=25)
    reference_backend: Literal['codex','qwen']='codex'
    qa_backend: Literal['qwen','codex']='qwen'
    cloud_qa_limit: int=Field(default=3,ge=0,le=10)
    codex_effort: Literal['low','medium']='low'
    references: list[str]=Field(default_factory=list)
    assembly: Literal['mago','comfy']='mago'
    speech_format: Literal['legacy','clean_v1']='legacy'
    @field_validator('idea')
    @classmethod
    def nonempty(cls,v):
        if not v.strip(): raise ValueError('Пустой бриф')
        return v.strip()
    @field_validator('duration')
    @classmethod
    def duration_valid(cls,v): duration_bounds(v); return v
    @field_validator('voice')
    @classmethod
    def voice_valid(cls,v):
        if v!='auto' and v not in VOICES: raise ValueError('Неизвестный ID голоса: '+v)
        return v
    @field_validator('voice_reference')
    @classmethod
    def voice_reference_valid(cls,v):
        if v and not re.fullmatch(r'[\w -][\w .-]{0,120}\.(?:m4a|wav|flac|mp3|ogg)',v,re.IGNORECASE):
            raise ValueError('Укажи только имя аудиофайла из ComfyUI/input, например Voice.wav')
        return v
    @field_validator('aspect')
    @classmethod
    def aspect_valid(cls,v):
        if v not in ('auto','16:9','9:16','1:1'): raise ValueError('Формат: auto, 16:9, 9:16, 1:1')
        return v
    @model_validator(mode='after')
    def compatible(self):
        if any(size % 16 and (self.assembly != 'comfy' or size != 1080) for size in (self.width,self.height)):
            raise ValueError('Размеры должны быть кратны 16. Для экспорта ComfyUI также доступно 1080 пикселей.')
        if self.imagegen_limit > 8 and (self.assembly != 'comfy' or self.reference_backend != 'codex'):
            raise ValueError('Лимит выше 8 доступен только для прямого маршрута Comfy с референсами Codex')
        if self.qa_backend=='codex' and not self.cloud_qa_limit:
            raise ValueError('Codex QA требует положительный cloud_qa_limit')
        if self.voice!='auto' and self.language not in ('auto',VOICES[self.voice]['language']):
            raise ValueError('Язык не соответствует доступному пресету голоса')
        if self.aspect!='auto':
            a,b=map(int,self.aspect.split(':'))
            if abs(self.width/self.height-a/b)>.03:
                raise ValueError('Разрешение конфликтует с aspect; задайте width/height явно')
        return self

class Reference(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: str=Field(pattern=r'^[A-Za-z0-9_-]+$')
    role: str
    reason: str
    exact_text: str=''
    complex_geometry: bool=False
    path: str | None=None

class Shot(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: str=Field(pattern=r'^[A-Za-z0-9_-]+$')
    duration: float=Field(ge=2,le=15)
    mode: Literal['t2v','i2v','ref2v']='t2v'
    idea: str
    function: str
    subject: str
    environment: str
    action_start: str
    action_end: str
    camera: str
    light: str
    reference_ids: list[str]=Field(default_factory=list)
    continuity: str
    forbidden: list[str]
    narration: str
    pronunciation: str
    delivery: str
    sound_layers: list[str]
    screen_text: str=''
    text_method: Literal['none','programmatic']='none'
    @model_validator(mode='after')
    def text_overlay(self):
        if self.screen_text and self.text_method!='programmatic':
            raise ValueError('Точный текст требует programmatic overlay')
        if self.mode!='t2v' and not self.reference_ids:
            raise ValueError('i2v/ref2v требует reference_ids')
        return self

class Script(BaseModel):
    model_config=ConfigDict(extra='forbid')
    shots: list[Shot]=Field(min_length=1)
    references: list[Reference]=Field(default_factory=list)
    color_rules: str
    scale_rules: str
    transitions: str
    facts: list[str]
    @model_validator(mode='after')
    def ids(self):
        for items in (self.shots,self.references):
            ids=[s.id for s in items]
            if len(ids)!=len(set(ids)): raise ValueError('Повторяющийся ID')
        known={r.id for r in self.references}
        for shot in self.shots:
            if set(shot.reference_ids)-known: raise ValueError('Неизвестный reference_id в '+shot.id)
        return self
    def validate_duration(self,duration):
        bounds=duration_bounds(duration)
        if bounds and not bounds[0]-.001<=sum(s.duration for s in self.shots)<=bounds[1]+.001:
            raise ValueError('Сумма длительностей шотов вне выбранного хронометража')
