import hashlib,importlib.metadata,json,pathlib,sys
p=pathlib.Path(__file__).resolve().parents[1]/'projects/olympus_local_pilot'
versions={k:importlib.metadata.version(k) for k in ['pydantic','langgraph','langgraph-checkpoint-sqlite','pillow','faster-whisper','imageio-ffmpeg']}
doctor={'computer':'laptop controller + configured SSH 4090','controller_python':sys.version,'controller_versions':versions,
    'remote_baseline':'../../qa/doctor4090_20261122.json','remote_inventory':'doctor_inventory.json',
    'initial_vram_mib':20828,'holder':{'pid':17840,'application':'ComfyUI','command':'python.exe main.py --enable-manager --listen'},
    'queue_before_unload_empty':True,'ollama_before_unload_models':0,'after_initial_free_mib':1148,'final_vram_mib':1136,
    'final_gpu_util_percent':0,'final_queue_empty':True,'shared_services_bind_note':'Existing external binds unchanged; new controller connections use loopback SSH tunnels',
    'limitations':['initial baseline resource-directory/package probe errors; corrected inventory saved separately','Mago internal Q5/32768 route differs from Ollama Q4/16384','production isolation and QA calibration not verified']}
(p/'doctor_consolidated.json').write_text(json.dumps(doctor,ensure_ascii=False,indent=2),encoding='utf-8')
tests={'observed_execution':'real test commands in this session','unit_tests_passed':13,'windows_cli_integration_tests_passed':1,
    'actual_settings_mode_checks':json.loads((p/'qa/settings_modes/result.json').read_text(encoding='utf-8')),
    'simulated_only':['503','timeout','crash before saving external ID','unknown job status','two failed local references','ImageGen unavailable/budget exhausted'],
    'actual_media_checks':['full FFmpeg decode','ffprobe streams/frames','ASR original and final mix','OCR text repair','local vision v1 and v2'],
    'human_listening':False,'human_labeled_qa_calibration':False}
(p/'qa/test_results_final.json').write_text(json.dumps(tests,ensure_ascii=False,indent=2),encoding='utf-8')
asr=json.loads((p/'qa/final_asr_v2.json').read_text(encoding='utf-8'))
assert asr['similarity']==1.0
binding=json.loads((p/'mago_binding.json').read_text(encoding='utf-8'))
assert binding['imagegen']['mago_import_verified'] is True
cut=binding['cut'];assert cut['export']['stale'] is False
assert len(cut['shots'][0]['versions'])==1 and len(cut['shots'][1]['versions'])==1 and len(cut['shots'][2]['versions'])==2
print('Evidence links, unchanged first two scenes, two third-scene takes, final ASR and exact ImageGen import: verified')
