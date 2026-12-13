"""Run Qwen through the installed ComfyUI GGUF node."""
import json
import re
import time

from adapters import StageBlocked, request
from state import digest

GIB = 1024 ** 3
MIN_FREE_RAM = 8 * GIB
MEMORY_POLL_SECONDS = 15
OLLAMA_MIN_FREE_VRAM = 19 * GIB


class NativeQwen:
    def __init__(self, worker, engine):
        self.worker = worker
        self.engine = engine
        self.models = None

    def wait_for_memory(self):
        progress = self.worker.progress
        previous = dict(progress.info) if progress else {}
        waiting = False
        while True:
            stats = request(self.engine.endpoint, '/system_stats', timeout=15)
            ram = stats.get('system', {}).get('ram_free')
            if type(ram) is not int or ram < 0:
                raise StageBlocked('ComfyUI не сообщил объём свободной оперативной памяти')
            if ram >= MIN_FREE_RAM:
                if waiting and progress and previous:
                    progress.report(previous['stage'], previous['message'], previous.get('done'), previous.get('total'))
                return {'ram_free_bytes': ram, 'devices': [
                    {'name': device.get('name'), 'vram_free_bytes': device.get('vram_free')}
                    for device in stats.get('devices', [])]}
            if progress:
                gpu = next((device.get('vram_free') for device in stats.get('devices', [])
                            if '4090' in device.get('name', '')), None)
                vram = f'; свободная VRAM {gpu / GIB:.1f} ГиБ' if isinstance(gpu, int) else ''
                progress.report('wait_qwen_memory', f'Qwen ждёт память: свободная RAM {ram / GIB:.1f} из '
                                f'{MIN_FREE_RAM / GIB:g} ГиБ минимум{vram}',
                                previous.get('done'), previous.get('total'))
            waiting = True
            time.sleep(MEMORY_POLL_SECONDS)

    def ollama_after_timeout(self, payload, images, log):
        import base64
        from remote_worker import RemoteWorker

        progress = self.worker.progress
        stats = request(self.engine.endpoint, '/system_stats', timeout=15)
        gpu = next((d for d in stats.get('devices', []) if '4090' in d.get('name', '')), {})
        free = gpu.get('vram_free')
        queue = request(self.engine.endpoint, '/queue', timeout=15)
        if (type(free) is not int or free < OLLAMA_MIN_FREE_VRAM
                or queue['queue_running'] or queue['queue_pending']):
            log('ollama_fallback_skipped', vram_free_bytes=free, minimum_bytes=OLLAMA_MIN_FREE_VRAM)
            raise StageBlocked('Qwen в ComfyUI не уложился в тайм-аут. Резервный Ollama ждёт свободную очередь и минимум 19 ГиБ VRAM.')
        log('ollama_fallback_started', vram_free_bytes=free)
        if progress:
            progress.report('qwen_fallback', 'Qwen: после тайм-аута ComfyUI пробую Ollama')
        fallback = RemoteWorker(self.worker.root, progress)
        endpoint = 'http://127.0.0.1:11435'
        started = time.monotonic()
        try:
            fallback.ensure_ollama()
            fallback.start_tunnel(endpoint, self.engine.endpoint)
            options = {k: v for k, v in payload.items() if not k.startswith('_')}
            options.update(stream=False, keep_alive=0)
            if images:
                options['messages'] = [dict(message) for message in options['messages']]
                options['messages'][-1]['images'] = [base64.b64encode(image.read_bytes()).decode('ascii') for image in images]
            result = request(endpoint, '/api/chat', options, timeout=900)
            log('ollama_fallback_finished', elapsed_seconds=round(time.monotonic() - started, 2),
                eval_count=result.get('eval_count'), eval_duration=result.get('eval_duration'),
                load_duration=result.get('load_duration'), done_reason=result.get('done_reason'))
            return {**result, 'backend': 'ollama_fallback'}
        except Exception as error:
            log('ollama_fallback_failed', error=str(error))
            raise
        finally:
            fallback.close()

    def __call__(self, payload, images=()):
        from comfy_route import upload

        if self.models is None:
            self.models = json.loads(self.worker.ssh(r"""
$base = Join-Path $env:USERPROFILE '.ollama\models'
$manifest = Get-ChildItem -LiteralPath (Join-Path $base 'manifests') -Recurse -File | Where-Object { $_.FullName -match 'qwen3\.8' -and $_.Name -eq '27b-q4_K_M' } | Select-Object -First 1
if (-not $manifest) { throw 'Qwen GGUF and its matching projector were not found' }
$layers = (Get-Content -LiteralPath $manifest.FullName -Raw | ConvertFrom-Json).layers
$result = @{}
foreach ($entry in @(@{type='model'; key='model_path'}, @{type='projector'; key='mmproj_path'})) {
    $layer = $layers | Where-Object { $_.mediaType -eq ('application/vnd.ollama.image.'+$entry.type) } | Select-Object -First 1
    if (-not $layer) { throw ('Missing Qwen layer: '+$entry.type) }
    $path = Join-Path (Join-Path $base 'blobs') ($layer.digest.Replace(':','-'))
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ('Missing Qwen file: '+$entry.type) }
    $result[$entry.key] = $path
}
$result | ConvertTo-Json -Compress
"""))
        options = payload['options']
        config = {**self.models, 'chat_handler': 'qwen35', 'enable_thinking': False, 'n_ctx': options['num_ctx'],
                  'max_tokens': options['num_predict'], 'temperature': options['temperature']}
        messages = payload['messages']
        prompt = '\n\n'.join(message['content'] for message in messages)
        prompt += '\nReturn a JSON object only, following this schema: ' + json.dumps(payload['format'], ensure_ascii=False)
        node = {'model_preset': 'None', 'system_preset': 'None', 'user_prompt': prompt + '\n/no_think',
                'seed': 42, 'unload_all_models': True, 'mode': 'subprocess', 'bypass': False,
                'config_override': ['1', 0]}
        graph = {'1': {'class_type': 'PrimitiveStringMultiline', 'inputs': {'value': json.dumps(config)}},
                 '2': {'class_type': 'SimpleQwenVLggufV2', 'inputs': node},
                 '3': {'class_type': 'PreviewAny', 'inputs': {'source': ['2', 0]}}}
        for index, image in enumerate(images):
            key = str(index + 4)
            graph[key] = {'class_type': 'LoadImage', 'inputs': {'image': upload(self.engine.endpoint, image)}}
            node['image' if index == 0 else f'image{index+1}'] = [key, 0]
        entity = 'native_qwen_' + digest(graph)[:24]
        def log(event, **fields):
            with (self.worker.root / 'qwen_events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'timestamp': time.time(), 'event': event, 'entity': entity,
                    'stage': payload.get('_stage', 'visual_qa'), 'attempt': payload.get('_attempt'), **fields},
                    ensure_ascii=False) + '\n')

        started = time.monotonic()
        log('request_prepared', prompt_chars=len(prompt), image_count=len(images),
            max_tokens=options['num_predict'], context=options['num_ctx'])
        if self.engine.journal.get(entity, 1, 'comfy') is None:
            resources = self.wait_for_memory()
            log('memory_ready', wait_seconds=round(time.monotonic() - started, 2), **resources)
        pid = self.engine.submit(entity, 1, graph)
        row = self.engine.journal.get(entity, 1, 'comfy')
        outputs = json.loads(row['output']) if row['state'] == 'completed' else None
        submitted = time.monotonic()
        log('job_resolved', prompt_id=pid, state=row['state'])
        deadline = time.monotonic() + 1200
        while outputs is None and time.monotonic() < deadline:
            outputs = self.engine.poll(entity, 1, pid)
            if outputs is None:
                time.sleep(4)
        if outputs is None:
            log('wait_timeout', prompt_id=pid, elapsed_seconds=round(time.monotonic() - submitted, 2))
            raise StageBlocked(f'Нативный Qwen ещё выполняется в ComfyUI: {pid}')
        text = outputs.get('3', {}).get('text', [])
        if isinstance(text, list) and len(text) == 1:
            text = text[0]
        if not isinstance(text, str):
            raise StageBlocked(f'Нативный Qwen вернул неизвестный формат в PreviewAny: {pid}')
        text = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', text.strip(), flags=re.I)
        log('response_received', prompt_id=pid, wait_seconds=round(time.monotonic() - submitted, 2),
            response_chars=len(text), model_error=text.startswith('❌'))
        if text.startswith('❌') and 'inference timed out' in text.casefold():
            return self.ollama_after_timeout(payload, images, log)
        return {'message': {'content': text}, 'prompt_id': pid}
