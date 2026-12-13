import hashlib,json,pathlib,subprocess,sys
from datetime import datetime,timezone
p=pathlib.Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
def read(path):return json.loads(path.read_text(encoding='utf-8'))
qa=p/'qa';value=read(qa/'final_validation_v2.json')
vision=read(qa/'vision_qa_v2.json');verdict=json.loads(vision['response']['message']['content'])
value.update(local_vision_qa=verdict,visual_pass=False,operator_review_required=True,overall_acceptance='needs_operator_review',asr_similarity=read(qa/'final_asr_v2.json')['similarity'])
for path in [qa/'final_validation_v2.json',qa/'final_validation.json']:path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
ocr={'fixture':'synthetic_bad_text_not_real_generation_failure','literal':'OLYMPUS MONS','bad_ocr':read(qa/'ocr_bad.json')['text'],'repaired_ocr':read(qa/'ocr_repaired.json')['text']}
ocr['pass']=ocr['bad_ocr']!=ocr['literal'] and ocr['repaired_ocr']==ocr['literal']
(qa/'ocr_restoration_result.json').write_text(json.dumps(ocr,indent=2),encoding='utf-8')
files=[]
for path in p.rglob('*'):
    if not path.is_file() or path.name in ('manifest.json','manifest.zip') or path.name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm')):continue
    if '__pycache__' in path.parts:continue
    # Keep unrelated native file-picker inventories local, outside deliverable manifests.
    if path.name.startswith('uia_') or path.name in ('mago_ui_result.json','mago_ui.png','mago_uia.json'):continue
    files.append({'path':str(path.relative_to(p)),'size':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
snapshot=read(p/'mago_pilot_snapshot.json');plans=json.loads(snapshot['records'][0]['plan_details_json'])
timings=[]
for key,plan in plans.items():
    entry={'id':key,'name':plan['name'],'status':plan['status'],'created_at':plan.get('created_at'),'updated_at':plan.get('updated_at')}
    if entry['created_at'] and entry['updated_at']:
        entry['wall_s']=(datetime.fromisoformat(entry['updated_at'].replace('Z','+00:00'))-datetime.fromisoformat(entry['created_at'].replace('Z','+00:00'))).total_seconds()
    timings.append(entry)
hist=read(p/'drama_history.json');events=hist['status']['messages']
start=next(x[1]['timestamp'] for x in events if x[0]=='execution_start');end=next(x[1]['timestamp'] for x in events if x[0]=='execution_success')
phases={'mago_plans':timings,'drama_generation_wall_s':(end-start)/1000,'ace_first_run_with_download_s':read(p/'ace_state.json')['elapsed_s'],
    'control_h3':read(qa/'control_validation.json'),'resource_limitations':'Exact peaks not sampled for every stage; WDDM per-process VRAM unavailable'}
(qa/'phase_metrics.json').write_text(json.dumps(phases,ensure_ascii=False,indent=2),encoding='utf-8')
status={'state':'needs_operator_review','technical_pilot_complete':True,'full_spec_complete':False,'artifact':'renders/Olympus_local_pilot_v2.mp4',
    'visual_qa_conflict':True,'cloud_qa_calls':0,'imagegen_successful_calls':1,'h3_control_renders':1,'h3_pilot_renders':4,
    'third_scene_content_attempts':2,'third_render_prohibited':True,'manual_steps':['watch/listen v2 and resolve QA conflict','provide human-labeled QA calibration set','isolate production worker account/ACL','complete general unattended Mago driver'],
    'files_manifest':'manifest.json','mago_project_id':snapshot['records'][0]['project_id']}
(p/'STATUS.json').write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
manifest={'schema':'local-video-manifest-v1','created_utc':datetime.now(timezone.utc).isoformat(),'status':status,'seeds':{'control_h3':2462026,'drama':2462026,'ace':2462026},
    'mago_seed_note':'Mago shot seeds remain in its exact saved plan/workflow; not assumed identical to controller seed',
    'assembly':'Mago 0.20.2; postprocess FFmpeg','imagegen_receipt':read(p/'mago_binding.json')['imagegen'],
    'model_hashes_file':'model_hashes.json','facts_file':'facts.md','files':files}
manifest['controller_sources']=[]
if (p/'mago_comfy_workflows.json').exists():
    workflows=read(p/'mago_comfy_workflows.json')
    manifest['seeds']['mago_h3']=[{'prompt_id':r['prompt_id'],'submit_index':r['expected_submit_index'],'seeds':r['seeds']} for r in workflows['records']]
    manifest['mago_workflows_file']='mago_comfy_workflows.json'
for folder in [p.parents[1]/'local_video',p.parents[1]/'workers']:
    for path in folder.rglob('*'):
        if not path.is_file() or any(x in path.parts for x in ['.venv','__pycache__','bin','win32']):continue
        if path.suffix not in ('.py','.ps1','.md','.json','.txt'):continue
        manifest['controller_sources'].append({'path':str(path.relative_to(p.parents[2])),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
(p/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(status,ensure_ascii=False,indent=2))
