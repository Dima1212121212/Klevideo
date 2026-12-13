"""Actual Ollama auto resolution checks; run only with the shared GPU idle."""
import sys,json
from pathlib import Path
from models import VideoBrief
from cli import resolve,save
from adapters import request
p=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
q=request('http://127.0.0.1:8189','/queue')
if q['queue_running'] or q['queue_pending']:raise SystemExit('GPU busy; no settings probe submitted')
report=[]
for mode,brief in [('manual',VideoBrief(idea='Научный пилот об Олимпе на Марсе.',duration='15s',style='научная визуализация',voice='klenov',audience='широкая аудитория',language='ru',aspect='16:9',purpose='объяснить')),
                   ('mixed',VideoBrief(idea='Короткий русский научный пилот об Олимпе на Марсе.',duration='15s',voice='klenov',language='ru',aspect='16:9',purpose='объяснить')),
                   ('auto',VideoBrief(idea='Русский короткий научный пилот об Олимпе на Марсе.'))]:
    root=p/'qa/settings_modes'/mode;root.mkdir(parents=True,exist_ok=True)
    result=resolve(root,brief,{k:'explicit' for k,v in brief.model_dump().items() if v!='auto'},'http://127.0.0.1:11435')
    before=len(list((root/'qwen').glob('*.json'))) if (root/'qwen').exists() else 0
    again=resolve(root,brief,{},'http://127.0.0.1:11435')
    assert again==result
    if mode!='auto':assert result.duration=='15s' and result.voice=='klenov'
    assert result.voice=='klenov' and result.language=='ru'
    report.append({'mode':mode,'actual_qwen_calls':before,'cached_resume_equal':True,'resolved':result.model_dump()})
save(p/'qa/settings_modes/result.json',report)
print(json.dumps(report,ensure_ascii=False,indent=2))
