from __future__ import annotations
import argparse, importlib.metadata, json, os, re, shutil, subprocess, sys, time, uuid
from pathlib import Path
from typing import TypedDict
from models import VideoBrief, Script, VOICES, duration_bounds
from state import Journal, digest
from adapters import request, StageBlocked, MagoAdapter

os.environ['LANGSMITH_TRACING']='false'
FIELDS=('duration','style','voice','audience','language','aspect','purpose')
PROMPT_VERSION='local-video-v2-20261122'
ASPECT_SIZES={'16:9':(768,432),'9:16':(432,768),'1:1':(576,576)}
ASPECT_ALIASES={'горизонтальный':'16:9','landscape':'16:9','вертикальный':'9:16',
                'portrait':'9:16','квадрат':'1:1','квадратный':'1:1','square':'1:1','авто':'auto'}

def normalize_aspect(value):
    cleaned=re.sub(r'\s+','',value.casefold())
    return ASPECT_ALIASES.get(cleaned,cleaned.replace('x',':').replace('х',':').replace('/',':'))

def resolve_voice_reference(value, project, endpoints):
    if Path(value).suffix:
        return VideoBrief.voice_reference_valid(value)
    if not re.fullmatch(r'[\w -]{1,120}',value):
        raise ValueError('Укажи имя аудиофайла без пути.')
    from autonomous import Progress
    from remote_worker import RemoteWorker
    worker=RemoteWorker(project/'doctor_probe',Progress(project))
    try:
        worker.start_tunnel(endpoints['ollama'],endpoints['comfy'])
        schema=request(endpoints['comfy'],'/object_info/LoadAudio')
        audio=schema.get('LoadAudio',{}).get('input',{}).get('required',{}).get('audio',[[]])
        files=audio[1]['options'] if audio[0]=='COMBO' else audio[0]
    except (StageBlocked,OSError,subprocess.SubprocessError) as error:
        raise ValueError('Не удалось получить список файлов ComfyUI. Введи точное имя с расширением.') from error
    finally:
        worker.close()
    matches=[name for name in files if Path(name).name==name and Path(name).stem.casefold()==value.casefold()]
    if len(matches)==1:
        return VideoBrief.voice_reference_valid(matches[0])
    if matches:
        raise ValueError('Найдено несколько файлов: '+', '.join(matches)+'. Укажи расширение.')
    raise ValueError(f'«{value}» не найден в ComfyUI/input. Проверь имя или нажми Enter для пресета.')

def find_reference(project, value):
    path=(project/value).resolve()
    if not path.is_relative_to(project):
        raise ValueError('Референс должен находиться внутри папки проекта.')
    extensions={'.png','.jpg','.jpeg'}
    if path.is_file() and path.suffix.casefold() in extensions:
        return path
    if not path.suffix and path.parent.is_dir():
        matches=[file for file in path.parent.iterdir() if file.is_file()
                 and file.stem.casefold()==path.name.casefold() and file.suffix.casefold() in extensions
                 and file.resolve().is_relative_to(project)]
        if len(matches)==1:
            return matches[0].resolve()
        if matches:
            raise ValueError('Найдено несколько референсов с таким именем. Укажи расширение.')
    raise ValueError('PNG/JPEG не найден. Проверь имя или нажми Enter для автогенерации.')

def read(path): return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def save(path,value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(path)

class QwenOutputError(StageBlocked):
    """Qwen answered, but the response could not be validated."""


def qwen(root,key,prompt,schema,endpoint,*,validator=None):
    cache=root/'qwen'/f'{key}.json'
    input_hash=digest([PROMPT_VERSION,prompt,schema])
    if cache.exists():
        r=read(cache)
        if r['input_hash']!=input_hash: raise ValueError('Изменённый Qwen prompt требует нового run_id')
        return r['result']
    t=time.monotonic()
    # The planning requests run back to back. Release the model on the final
    # script request so Mago can use the same GPU for Cast and rendering.
    keep_alive='30s' if key.startswith(('00_', '01_', '02_', '03_', '04_')) else 0
    payload={'model':'qwen3.8:27b-q4_K_M','stream':False,'think':False,
        'keep_alive':keep_alive,'format':schema,'options':{'num_ctx':8192,'temperature':0.3,'num_predict':4096},
        'messages':[{'role':'system','content':'Ты режиссёр научно-популярного локального ролика. Отвечай только JSON по схеме. Не вызывай инструменты. Не выдумывай научные факты.'},
                    {'role':'user','content':prompt}]}
    response_log = cache.parent / "responses"
    response_log.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        result=endpoint({**payload, '_stage': key, '_attempt': attempt + 1}) if callable(endpoint) else request(endpoint,'/api/chat',payload,timeout=600)
        save(response_log / f"{key}_{time.time_ns()}.json",
             {"input_hash": input_hash, "prompt": prompt, "response": result})
        try:
            parsed=json.loads(result['message']['content'])
            if validator is not None:
                validator(parsed)
            break
        except (ValueError, KeyError, TypeError) as error:
            if attempt:
                if isinstance(result.get('message', {}).get('content'), str) and 'Inference timed out' in result['message']['content']:
                    raise QwenOutputError(f'Нативный Qwen не уложился во время выполнения на этапе {key}. Ответы сохранены.') from error
                raise QwenOutputError(f'Qwen дважды вернул некорректный JSON на этапе {key}. Ответы сохранены. Прогон можно возобновить.') from error
            payload['options']['temperature']=0
            payload['messages'][0]['content'] += ' Сразу начни с JSON. Формулируй значения кратко, без рассуждений о формате, чтобы успеть закрыть все строки и скобки.'
    save(cache,{'input_hash':input_hash,'prompt_version':PROMPT_VERSION,'prompt':prompt,
        'elapsed_s':time.monotonic()-t,'metrics':{k:v for k,v in result.items() if k!='message'},'result':parsed})
    return parsed

def resolve(root,brief,sources,endpoint):
    path=root/'resolved_settings.json'
    if path.exists(): return VideoBrief.model_validate(read(path)['brief'])
    auto=[k for k in FIELDS if getattr(brief,k)=='auto']
    explanations={}
    values=brief.model_dump()
    if auto:
        schema={'type':'object','properties':{k:{'type':'object','properties':{'value':{'type':'string'},'reason':{'type':'string'}},'required':['value','reason'],'additionalProperties':False} for k in auto},'required':auto,'additionalProperties':False}
        r=qwen(root,'00_resolve','Заполни ТОЛЬКО auto. Бриф: '+brief.model_dump_json()+
            '\nДоступные голоса: '+json.dumps(VOICES,ensure_ascii=False)+
            '\nДля duration=auto выбери удобный хронометраж 15–120s под задачу. aspect=16:9 для 768x432. Используй язык доступного голоса. Не меняй ручные поля.',schema,endpoint)
        for k in auto:
            values[k]=r[k]['value']; explanations[k]=r[k]['reason']; sources[k]='qwen_auto'
    if 'aspect' in auto and not {'width','height'} & sources.keys() and values['aspect'] in ASPECT_SIZES:
        values['width'],values['height']=ASPECT_SIZES[values['aspect']]
    result=VideoBrief.model_validate(values)
    if any(getattr(result,k)=='auto' for k in FIELDS): raise ValueError('Qwen оставил auto')
    save(path,{'brief':result.model_dump(),'fields':{k:{'value':getattr(result,k),'source':sources.get(k,'default'),'reason':explanations.get(k,'явно задано или профиль')} for k in VideoBrief.model_fields},
        'imagegen_route':'subscription codex exec + built-in image_generation','imagegen_limit':result.imagegen_limit,'cloud_qa_limit':result.cloud_qa_limit})
    return result

def shot_schedule(duration):
    low, high = duration_bounds(duration)
    if not 5 <= low <= high <= 240:
        raise ValueError('Производственный профиль принимает длительности 5–240 секунд')
    ticks = round((low + high) * 5)
    if not low - .001 <= ticks / 10 <= high + .001:
        raise ValueError('Mago требует точность задания длительности 0,1 с')
    count = max(1, round(ticks / 75))
    span, extra = divmod(ticks, count)
    return [(span + (i < extra)) / 10 for i in range(count)]

def save_script_texts(root,script):
    (root/'mago_script.txt').write_text('\n\n'.join(
        f'SCENE {i}: {s.id.upper()} — {s.duration}s\n{s.subject}. {s.environment}. '
        f'{s.action_start} -> {s.action_end}. Camera: {s.camera}. Light: {s.light}. '
        f'Continuity: {s.continuity}. Avoid: {", ".join(s.forbidden)}.\nNarration: {s.narration}'
        for i,s in enumerate(script.shots,1)),encoding='utf-8')
    for name,field in [('narration.txt','narration'),('pronunciation.txt','pronunciation'),('drama_delivery.txt','delivery')]:
        (root/name).write_text('\n'.join(s.id+': '+getattr(s,field) for s in script.shots),encoding='utf-8')


def clear_unspecified_reference_text(script):
    requested={(ref_id,shot.screen_text.strip()) for shot in script.shots
               for ref_id in shot.reference_ids if shot.screen_text.strip()}
    return script.model_copy(update={'references':[
        ref.model_copy(update={'exact_text':''})
        if ref.exact_text and (ref.id,ref.exact_text.strip()) not in requested else ref
        for ref in script.references
    ]})

def make_plan(root,brief,sources,endpoint):
    brief=resolve(root,brief,sources,endpoint)
    if (root/'script.json').exists():
        script=Script.model_validate(read(root/'script.json')); script.validate_duration(brief.duration); return brief,script
    facts=(root.parent/'facts.md').read_text(encoding='utf-8') if (root.parent/'facts.md').exists() else 'Нет проверенных источников. Пометь все факты неподтверждёнными.'
    context='Параметры: '+brief.model_dump_json()+'\nПроверенные материалы:\n'+facts
    hooks_schema={'type':'object','properties':{'hooks':{'type':'array','minItems':3,'maxItems':3,'items':{'type':'object','properties':{'id':{'type':'string'},'action':{'type':'string'},'hook':{'type':'string'}},'required':['id','action','hook'],'additionalProperties':False}}},'required':['hooks'],'additionalProperties':False}
    hooks=qwen(root,'01_hooks',context+'\nПредложи ровно три разные завязки H1,H2,H3. У каждой конкретное видимое действие.',hooks_schema,endpoint)
    if {h['id'] for h in hooks['hooks']}!={'H1','H2','H3'}: raise ValueError('Нужны уникальные H1,H2,H3')
    argument_schema={'type':'object','properties':{'id':{'type':'string'},'analysis':{'type':'string'}},'required':['id','analysis'],'additionalProperties':False}
    arguments=[]
    for h in hooks['hooks']:
        critique=qwen(root,'02_critic_'+h['id'],context+'\nКритически разбери слабые места варианта '+json.dumps(h,ensure_ascii=False),argument_schema,endpoint)
        defense=qwen(root,'03_defender_'+h['id'],context+'\nЗащити сильную сторону варианта и ответь на каждое замечание: '+json.dumps([h,critique],ensure_ascii=False),argument_schema,endpoint)
        arguments.append({'hook':h,'critique':critique,'defense':defense})
    judge_schema={'type':'object','properties':{'id':{'type':'string','enum':['H1','H2','H3']},'reason':{'type':'string'},'scores':{'type':'array','items':{'type':'object','properties':{'id':{'type':'string'},'clarity':{'type':'integer'},'novelty':{'type':'integer'},'action':{'type':'integer'},'relevance':{'type':'integer'},'feasibility':{'type':'integer'}},'required':['id','clarity','novelty','action','relevance','feasibility']}}},'required':['id','reason','scores']}
    judge=qwen(root,'04_judge',context+'\nВыбери один ID. Оцени все варианты 1–10; при равенстве критерии: ясность, реализуемость H3, видимое действие, связь с темой, новизна; затем меньший ID. '+json.dumps(arguments,ensure_ascii=False),judge_schema,endpoint)
    schedule=shot_schedule(brief.duration)
    prompt=context+'\nВыбранная завязка: '+json.dumps(next(h for h in hooks['hooks'] if h['id']==judge['id']),ensure_ascii=False)+(
        '\nПодготовь ровно столько упорядоченных сцен, сколько длительностей в списке: '+json.dumps(schedule)+
        '. Ровно одна мысль и одно видимое действие на сцену. В первой реплике явно назови предмет ролика. '
        'В диффузионных сценах запрещены названия, цифры, подписи, числовые графики, точные карты и схемы. '
        'Оставляй для них чистый фон и описывай точную графику отдельно для процедурного монтажа. '
        'В научпопе дай конкретные проверенные факты и понятную причинно-следственную связь. '
        'Объясняй специальный термин сразу простыми словами или исключи его. '
        'Финал отвечает на исходный вопрос или называет конкретное открытое наблюдение. '
        'Связывай реплики с происходящим на экране. Цель для информативных реплик 1.7–2.1 коротких слова/с '
        'с учётом произнесения чисел; оставляй паузы там, где они работают на кадр. '
        'Камера стабилизирована и движется плавно, если бриф прямо не требует тряски. '
        'В action_start задай исходное положение движущегося объекта относительно видимой поверхности или границы. '
        'В action_end задай физически возможную траекторию и однозначный итог: где объект остановится, '
        'куда стечёт или где выйдет из кадра. В continuity зафиксируй, с какой стороны границы он остаётся '
        'и что зритель должен видеть для проверки. Например, капля снаружи стакана остаётся снаружи '
        'и не попадает в воду внутри. Не добавляй декоративное движение, если оно не помогает объяснению '
        'или требует неоднозначной траектории. Для обязательного действия сохраняй в кадре его ориентир. '
        'Предпочитай естественный монтаж; не добавляй декоративные надписи без цели. '
        'Для обязательной надписи укажи screen_text, text_method=programmatic и дословный exact_text референса. '
        'Без экранной надписи exact_text оставь пустым; это поле содержит только буквальный текст надписи. '
        'Для каждого укажи все поля схемы. Разрешены t2v без reference_ids. Все reference_ids должны существовать. '
        'pronunciation — произносительный вариант, delivery — ремарка Drama 3.')
    def checked(data):
        result=Script.model_validate(data)
        if len(result.shots)!=len(schedule):
            raise ValueError(f'Число сцен не соответствует сетке {schedule}')
        result=Script.model_validate({**result.model_dump(),'shots':[
            {**shot.model_dump(),'duration':duration} for shot,duration in zip(result.shots,schedule)]})
        result.validate_duration(brief.duration)
        return result
    raw=qwen(root,'05_script',prompt,Script.model_json_schema(),endpoint)
    try:
        script=checked(raw)
    except ValueError as e:
        raw=qwen(root,'06_script_repair',prompt+'\nИсправь конкретную ошибку валидатора: '+str(e)+'\nПредыдущий JSON:'+json.dumps(raw,ensure_ascii=False),Script.model_json_schema(),endpoint)
        script=checked(raw)
    script=clear_unspecified_reference_text(script)
    save(root/'script.json',script.model_dump())
    save_script_texts(root,script)
    return brief,script

class GraphState(TypedDict,total=False):
    run_id: str
    stage: str
    blocked_reason: str
    dry_run: bool

def completed_output(root, result):
    from remote_worker import sha
    output=Path(result['file']).resolve()
    if not output.is_relative_to(root.resolve()) or not output.is_file() or sha(output)!=result['sha256']:
        raise StageBlocked('Файл финального ролика отсутствует или изменился')
    print(f'Готово: {output}',flush=True)


def execute(root,dry,resume=False,endpoints=None):
    from langgraph.graph import StateGraph, START, END
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import interrupt, Command
    def validate(state):
        b=VideoBrief.model_validate(read(root/'resolved_settings.json')['brief'])
        s=Script.model_validate(read(root/'script.json')); s.validate_duration(b.duration)
        return {'stage':'validated'}
    def mago(state):
        if state['dry_run']:
            scenario=Script.model_validate(read(root/'script.json'))
            save(root/'dry_run.json',{'simulated':True,'mago_operations':list(MagoAdapter.operations),
                'stages':['mago_cast','assets','render','export','speech','music','mix'],
                'scenes':len(scenario.shots),'duration':sum(s.duration for s in scenario.shots),
                'gpu_submissions':0,'cloud_calls':0})
            return {'stage':'dry_run_complete'}
        if endpoints and root.name!='qwen_001':
            from autonomous import Pipeline
            pipeline=Pipeline(root,VideoBrief.model_validate(read(root/'resolved_settings.json')['brief']),
                              Script.model_validate(read(root/'script.json')),endpoints)
            try:
                result_file=root/'result.json'
                result=read(result_file) if result_file.exists() else pipeline.run()
                completed_output(root,result)
                return {'stage':'completed'}
            except (StageBlocked, OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
                reason=str(error)
                detail=pipeline.progress.info
                save(root/'status.json',{**detail,'run_id':root.name,'status':'blocked',
                     'stage':detail.get('stage','preflight'),'reason':reason,'simulated':False})
                print('Пауза: '+reason,flush=True)
            finally:
                pipeline.close()
            return {'stage':'blocked'}
        adapter=MagoAdapter(root);waiting_status='waiting_external_result';waiting_stage='mago'
        try:
            receipt=adapter.checkpoint('create_project',root.name,read(root/'script.json'))
            validation=root.parent/'qa/final_validation.json'
            if validation.exists():
                qa=read(validation)
                final=Path(qa['file']).resolve()
                import hashlib
                if final.is_relative_to(root.parent.resolve()) and final.exists() and qa.get('technical_pass') and qa.get('visual_pass') is True and hashlib.sha256(final.read_bytes()).hexdigest()==qa['sha256']:
                    return {'stage':'pilot_technical_complete'}
                if qa.get('overall_acceptance')=='needs_operator_review':
                    waiting_status='needs_operator_review';waiting_stage='quality_review'
            render_plans=[p for p in receipt['plans'] if p['name']=='Render local MiniMax H3 shots']
            reason='Mago project '+receipt['project_id']+'; saved render plans '+json.dumps(render_plans)+'; awaiting verified master and final QA'
        except StageBlocked as e: reason=str(e); receipt=None
        save(root/'status.json',{'run_id':root.name,'stage':waiting_stage,'status':waiting_status if receipt else 'blocked','reason':reason,'project_id':receipt['project_id'] if receipt else None,'resubmitted':False})
        interrupt({'stage':waiting_stage,'reason':reason})
        return {'stage':'poll_again'}
    builder=StateGraph(GraphState)
    builder.add_node('validate',validate); builder.add_node('mago',mago)
    builder.add_edge(START,'validate'); builder.add_edge('validate','mago')
    builder.add_conditional_edges('mago',lambda s:'mago' if s.get('stage')=='poll_again' else END)
    with SqliteSaver.from_conn_string(str(root/'checkpoints.sqlite')) as checkpointer:
        graph=builder.compile(checkpointer=checkpointer)
        config={'configurable':{'thread_id':root.name}}
        checkpoint=graph.get_state(config) if resume else None
        if checkpoint and any(task.interrupts for task in checkpoint.tasks):
            entry=Command(resume={'poll':True})
        elif checkpoint and checkpoint.values.get('stage')!='blocked':
            entry=None
        else:
            entry={'run_id':root.name,'dry_run':dry}
        result=graph.invoke(entry,config)
        if '__interrupt__' in result or result.get('stage')=='blocked': return 3
        save(root/'status.json',{'run_id':root.name,'status':result.get('stage'),'simulated':dry})
    return 0

def main():
    if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser(description='Локальный конвейер Mago → H3 → Drama 3 → ACE-Step')
    p.add_argument('command',choices=['doctor','plan','run','status','resume'])
    p.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot')
    p.add_argument('--run-id'); p.add_argument('--config',type=Path); p.add_argument('--profile',type=Path)
    group=p.add_mutually_exclusive_group(); group.add_argument('--brief-file',type=Path); group.add_argument('--brief-stdin',action='store_true')
    p.add_argument('--non-interactive',action='store_true'); p.add_argument('--all-auto',action='store_true')
    p.add_argument('--list-voices',action='store_true'); p.add_argument('--dry-run',action='store_true')
    p.add_argument('--script-file',type=Path,help='Offline validated scenario; requires all basic settings explicit')
    p.add_argument('--ollama',default='http://127.0.0.1:11435')
    p.add_argument('--comfy',default='http://127.0.0.1:8189')
    for k in FIELDS: p.add_argument('--'+k)
    for k in ('width','height','fps','seed','imagegen-limit','cloud-qa-limit'): p.add_argument('--'+k,type=int)
    p.add_argument('--quality',choices=['fast4','high8'])
    p.add_argument('--codex-effort',choices=['low','medium'])
    p.add_argument('--qa-backend',choices=['qwen','codex'])
    p.add_argument('--voice-hint')
    p.add_argument('--voice-reference')
    p.add_argument('--route', dest='assembly', choices=['comfy','mago'])
    p.add_argument('--reference-backend', choices=['codex','qwen'])
    p.add_argument('--reference',dest='references',action='append')
    args=p.parse_args()
    endpoints={'ollama':args.ollama,'comfy':args.comfy}
    if args.list_voices: print(json.dumps(VOICES,ensure_ascii=False,indent=2)); return 0
    project=args.project.resolve(); project.mkdir(parents=True,exist_ok=True)
    if args.command=='doctor':
        route=args.assembly or 'mago'
        result={'versions':{k:importlib.metadata.version(k) for k in ['pydantic','langgraph','langgraph-checkpoint-sqlite']},'codex':shutil.which('codex.cmd'),'mago_bridge':'not_verified','assembly':route,'renders_submitted':0}
        paths=Path(__file__).parent/'bin/paths.json'
        if paths.exists():
            ffprobe=Path(read(paths)['ffprobe']).resolve()
            if ffprobe.is_relative_to(Path(__file__).parent.resolve()) and ffprobe.exists():
                result['ffprobe_version']=subprocess.run([str(ffprobe),'-version'],capture_output=True,text=True,check=True).stdout.splitlines()[0]
        receipt=project/'mago_binding.json'
        if receipt.exists():result['mago_bridge']={'verified_pilot_project':read(receipt)['project_id']}
        from autonomous import Progress
        from remote_worker import RemoteWorker
        worker=RemoteWorker(project/'doctor_probe',Progress(project))
        try:
            worker.start_tunnel(args.ollama,args.comfy)
            if route=='mago':
                worker.initialize()
                result['worker']=worker.call('doctor',f'doctor_{uuid.uuid4().hex[:8]}',{},timeout=35)
            else:
                schemas={key:request(args.comfy,'/object_info/'+key).get(key) for key in
                         ('MiniMaxH3ReferenceToVideo','SaveVideo','Drama3Generate','SimpleQwenVLggufV2')}
                missing=[key for key,value in schemas.items() if not value]
                if missing: raise StageBlocked('ComfyUI: отсутствуют узлы '+', '.join(missing))
                result['worker']={'route':'comfy','nodes':list(schemas)}
        except (StageBlocked,OSError,subprocess.SubprocessError) as error:
            result['worker']={'error':str(error)}
        for k,url,route in [('ollama',args.ollama,'/api/version'),('comfy',args.comfy,'/system_stats')]:
            if k == 'ollama' and args.assembly == 'comfy':
                continue
            try: result[k]=request(url,route)
            except Exception as e: result[k]={'error':str(e)}
        worker.close()
        save(project/'doctor_cli.json',result)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return int(any('error' in result[name] for name in ('worker','ollama','comfy') if name in result))
    if args.run_id and not re.fullmatch('[A-Za-z0-9_-]+',args.run_id): p.error('Небезопасный run-id')
    if args.command in ('status','resume'):
        if not args.run_id: p.error('Нужен --run-id; не выбираем последний автоматически')
        root=project/args.run_id
        if not (root/'brief.json').exists(): p.error('Неизвестный run-id')
        if args.command=='status': print(json.dumps(read(root/'status.json'),ensure_ascii=False,indent=2)); return 0
        overrides=[getattr(args,k,None) for k in VideoBrief.model_fields]
        if any([args.config,args.profile,args.brief_file,args.brief_stdin,args.all_auto,args.script_file,*overrides]): p.error('resume использует сохранённые настройки, новые входы запрещены')
        status=read(root/'status.json')
        if status.get('status')=='completed':
            completed_output(root,read(root/'result.json'))
            return 0
        if not (root/'script.json').exists():
            produce_plan(root,VideoBrief.model_validate(read(root/'brief.json')),read(root/'sources.json'),endpoints)
        from langgraph.checkpoint.sqlite import SqliteSaver
        with SqliteSaver.from_conn_string(str(root/'checkpoints.sqlite')) as cp:
            exists=cp.get_tuple({'configurable':{'thread_id':root.name}}) is not None
        return execute(root,status.get('simulated',False),resume=exists,endpoints=endpoints)
    if args.brief_file: idea=args.brief_file.read_text(encoding='utf-8-sig')
    elif args.brief_stdin: idea=sys.stdin.read()
    elif not args.non_interactive and sys.stdin.isatty():
        print('Опишите идею в 5–15 предложениях. Завершите отдельной строкой /end.')
        lines=[]
        while True:
            line=input()
            if line=='/end': break
            lines.append(line)
        idea='\n'.join(lines)
    else: p.error('Укажите --brief-file или --brief-stdin; неинтерактивный stdin не читается автоматически')
    if not 5<=len(re.findall(r'[.!?](?:\s|$)',idea))<=15: print('Подсказка: желательны 5–15 предложений; короткий бриф допустим.',file=sys.stderr)
    data={'idea':idea,'speech_format':'clean_v1'}; sources={'idea':'brief'}
    default_profile=project/'project.json'
    for path,source in [(args.profile or (default_profile if default_profile.exists() else None),'profile'),(args.config,'config')]:
        if path:
            values=read(path)
            for metadata in ('id','title','task'): values.pop(metadata,None)
            data.update(values); sources.update({k:source for k in values})
    data['idea']=idea
    if args.all_auto:
        data.update({k:'auto' for k in FIELDS}); sources.update({k:'all_auto' for k in FIELDS})
    for k in VideoBrief.model_fields:
        value=getattr(args,k,None)
        if value is not None: data[k]=value; sources[k]='flag'
    if not args.non_interactive and sys.stdin.isatty() and not args.all_auto:
        hints={'duration':'60s, 1:30, 60–90s или auto','style':'кинематографичная 3D-анимация / научная визуализация / auto','voice':'klenov / auto; --list-voices','audience':'студенты, широкая аудитория / auto','language':'ru / auto','aspect':'16:9, 9:16, 1:1 / auto','purpose':'объяснение, вовлечение / auto'}
        for k in FIELDS:
            if sources.get(k)=='flag': continue
            while True:
                value=input(f'{k}: {hints[k]} [{data.get(k,"auto")}]: ').strip()
                if not value:
                    break
                if value.casefold() in ('auto','авто'):
                    value='auto'
                try:
                    if k=='aspect':
                        value=VideoBrief.aspect_valid(normalize_aspect(value))
                    if k=='duration':
                        value=re.sub(r'\s*(секунд[аы]?|сек\.?|с)$','s',value.casefold())
                        if re.fullmatch(r'\d+(?:\.\d+)?',value):
                            value+='s'
                        bounds=duration_bounds(value)
                        if bounds and not 5<=bounds[0]<=bounds[1]<=240:
                            raise ValueError('Поддерживается длительность от 5 до 240 секунд.')
                    if k=='voice':
                        value=VideoBrief.voice_valid(value.casefold())
                except ValueError as error:
                    print(error)
                    continue
                data[k]=value; sources[k]='interactive'
                break
    if not args.non_interactive and sys.stdin.isatty():
        if sources.get('assembly')!='flag':
            while True:
                default=data.get('assembly','mago')
                route=input(f'Маршрут: ComfyUI напрямую (comfy) / Mago (mago) [{default}]: ').strip().lower() or default
                if route in ('comfy','mago'):
                    data['assembly']=route; sources['assembly']='interactive'
                    break
        if data.get('assembly')=='comfy' and not data.get('references'):
            while True:
                reference=input('Референс: имя файла или Enter для автогенерации: ').strip().strip('"')
                if reference.casefold() in {'','нет','нету','none','авто','auto'}:
                    break
                try:
                    data['references']=[str(find_reference(project,reference))]
                except ValueError as error:
                    print(error)
                    continue
                sources['references']='interactive'
                break
            if not data.get('references') and sources.get('reference_backend')!='flag':
                while True:
                    backend=input('Генератор референсов: codex (до 25) / qwen (до 8) [codex]: ').strip().lower() or 'codex'
                    if backend in ('codex','qwen'):
                        data['reference_backend']=backend; sources['reference_backend']='interactive'
                        break
        if sources.get('voice_reference')!='flag':
            while True:
                value=input(f'Свой референс Drama 3 из ComfyUI/input, имя файла [{data.get("voice_reference") or "выбранный пресет"}]: ').strip().strip('"')
                if not value:
                    break
                try:
                    data['voice_reference']=resolve_voice_reference(value,project,endpoints)
                except ValueError as error:
                    print(error)
                    continue
                sources['voice_reference']='interactive'
                break
        if sources.get('qa_backend')!='flag':
            while True:
                default=data.get('qa_backend','qwen')
                value=input(f'Визуальная проверка: qwen (локально) / codex (отправляет превью) [{default}]: ').strip().lower() or default
                if value in ('qwen','codex'):
                    data['qa_backend']=value; sources['qa_backend']='interactive'
                    break
        if sources.get('imagegen_limit')!='flag':
            cap=25 if data.get('assembly')=='comfy' and not data.get('references') and data.get('reference_backend','codex')=='codex' else 8
            data.setdefault('imagegen_limit',cap)
            while True:
                value=input(f'Лимит ImageGen, 0-{cap} [{data["imagegen_limit"]}]: ').strip()
                if not value: value=str(data['imagegen_limit'])
                if value in tuple(map(str,range(cap+1))):
                    if value=='0' and cap==25:
                        print('Без своего референса Codex нужен бюджет хотя бы 1 изображение.')
                        continue
                    data['imagegen_limit']=int(value); sources['imagegen_limit']='interactive'
                    break
    references=[]
    for reference in data.get('references',[]):
        path=find_reference(project,reference)
        references.append(str(path))
    if references:
        data['references']=references
    if 'aspect' in data:
        data['aspect']=normalize_aspect(data['aspect'])
    if data.get('aspect','auto')=='auto' and references and not {'width','height'} & sources.keys():
        from PIL import Image, ImageOps
        try:
            with Image.open(references[0]) as source:
                width,height=ImageOps.exif_transpose(source).size
        except OSError:
            raise ValueError('Не удалось открыть референс как изображение.') from None
        ratio=width/height
        data['aspect']='1:1' if .9<=ratio<=1.1 else '16:9' if ratio>1 else '9:16'
        sources['aspect']='reference_aspect'
    if data.get('qa_backend')=='codex' and not data.get('cloud_qa_limit') and sources.get('cloud_qa_limit')!='flag':
        data['cloud_qa_limit']=3; sources['cloud_qa_limit']='codex_profile'
    if data.get('aspect') in ASPECT_SIZES and args.width is None and args.height is None and (
        sources.get('aspect') in ('interactive','flag') or not {'width','height'} & sources.keys()
    ):
        data['width'],data['height']=ASPECT_SIZES[data['aspect']]
    brief=VideoBrief.model_validate(data)
    root=project/(args.run_id or ('run_'+time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]))
    if root.exists(): p.error('run-id уже существует; используйте resume')
    root.mkdir()
    save(root/'brief.json',brief.model_dump()); save(root/'sources.json',sources)
    save(root/'status.json',{'run_id':root.name,'status':'planning','simulated':bool(args.dry_run)})
    (root/'idea.txt').write_text(idea,encoding='utf-8')
    if args.script_file:
        if any(getattr(brief,k)=='auto' for k in FIELDS): raise ValueError('Offline script-file требует все основные параметры явно')
        script=Script.model_validate(read(args.script_file)); script.validate_duration(brief.duration)
        save(root/'script.json',script.model_dump()); save(root/'resolved_settings.json',{'brief':brief.model_dump(),'fields':{k:{'value':getattr(brief,k),'source':sources.get(k,'default'),'reason':'offline explicit'} for k in VideoBrief.model_fields}})
        save_script_texts(root,script)
    else: brief,script=produce_plan(root,brief,sources,endpoints)
    summary={'run_id':root.name,'settings':brief.model_dump(),'plan':str(root/'script.json'),'imagegen_route':'subscription built-in via codex exec','expected_imagegen':[r.id for r in script.references if r.exact_text],'assembly':'Mago Timeline' if brief.assembly=='mago' else 'ComfyUI / FFmpeg'}
    print(json.dumps(summary,ensure_ascii=False,indent=2)); save(root/'summary.json',summary)
    save(root/'status.json',{'run_id':root.name,'status':'planned','simulated':bool(args.dry_run)})
    if not args.non_interactive and sys.stdin.isatty():
        answer=input('Запустить, изменить поля или сохранить план? [yes/edit/save, Enter = yes]: ').strip().lower() or 'yes'
        if answer=='edit':
            edited=brief.model_dump()
            for k in FIELDS:
                value=input(f'{k} [{edited[k]}]: ').strip()
                if value: edited[k]=value
            VideoBrief.model_validate(edited)
            save(root/'edited_settings.json',edited)
            # A new run preserves the old plan and its Qwen cache unchanged.
            return subprocess.run([sys.executable,__file__,args.command,'--project',str(project),'--brief-file',str(root/'idea.txt'),'--config',str(root/'edited_settings.json')]).returncode
        if answer!='yes': return 0
    if args.command=='plan': return 0
    return execute(root,args.dry_run,endpoints=endpoints)

def produce_plan(root,brief,sources,endpoints):
    from autonomous import Progress
    from remote_worker import RemoteWorker
    progress=Progress(root)
    progress.report('planning','Сценарий: локальный Qwen готовит план')
    worker=RemoteWorker(root,progress)
    try:
        if brief.assembly != 'comfy':
            worker.ensure_ollama()
        worker.start_tunnel(endpoints['ollama'] if brief.assembly != 'comfy' else None,endpoints['comfy'])
        if brief.assembly == 'comfy':
            from adapters import ComfyAdapter
            from native_qwen import NativeQwen
            journal = Journal(root/'worker.sqlite',scope=worker.run_id)
            try:
                return make_plan(root,brief,sources,NativeQwen(worker,ComfyAdapter(journal,endpoints['comfy'])))
            finally:
                journal.db.close()
        return make_plan(root,brief,sources,endpoints['ollama'])
    except (StageBlocked,OSError,subprocess.SubprocessError) as error:
        status=read(root/'status.json')
        save(root/'status.json',{**status,'status':'blocked','reason':str(error)})
        raise
    finally:
        worker.close()

if __name__=='__main__':
    try: raise SystemExit(main())
    except (ValueError,StageBlocked,OSError) as e:
        print(str(e),file=sys.stderr); raise SystemExit(2)
