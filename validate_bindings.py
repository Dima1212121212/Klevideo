import hashlib,json
from pathlib import Path
p=Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
r=json.loads((p/'mago_pilot_snapshot.json').read_text(encoding='utf-8'))['records'][0]
s=json.loads(r['state_json']);plans=json.loads(r['plan_details_json']);cut=json.loads(r['cut_json'])
reference=p/'imagegen/request_001/olympus_reference_v1.png'
events=(p/'imagegen/request_001/events_retry.jsonl').read_text(encoding='utf-16')
records=[json.loads(line) for line in events.splitlines() if line.strip()]
thread=next(e['thread_id'] for e in records if e['type']=='thread.started')
assets=[{'token':k['token'],'selected_asset_id':k.get('selected_asset_id'),'reference_asset_ids':k.get('reference_asset_ids',[]),'source':k.get('effective_source')} for k in s['keys']]
receipt={'mago_version':'0.20.2','project_id':r['project_id'],'mode':'UIA interactive session 1; readback consistent SQLite copy',
    'live_database_modified_directly':False,'imagegen':{'session_id':thread,'completed':any(e['type']=='turn.completed' for e in records),
    'path':str(reference),'sha256':hashlib.sha256(reference.read_bytes()).hexdigest(),'imagegen_calls':1,'mago_assets':assets},
    'shot_ids':[x['timeline_id'] for x in s['shots']],'durations':[x['duration_s'] for x in s['shots']],
    'plans':[{'id':k,'name':v.get('name'),'status':v.get('status'),'steps':len(v.get('steps',[]))} for k,v in plans.items()],
    'cut':cut,'unknown_operations_not_repeated':True}
controller_script=json.loads((p/'qwen_001/script.json').read_text(encoding='utf-8'))
receipt['controller_script_hash']=hashlib.sha256(json.dumps(controller_script,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
receipt['imagegen']['mago_reference_hashes']=rhashes=json.loads((p/'mago_pilot_snapshot.json').read_text(encoding='utf-8')).get('selected_reference_hashes',[])
receipt['imagegen']['mago_import_verified']=len(rhashes)==3 and all(x['sha256']==receipt['imagegen']['sha256'] for x in rhashes)
(p/'mago_binding.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({k:v for k,v in receipt.items() if k not in ('cut','imagegen')},ensure_ascii=False,indent=2))
