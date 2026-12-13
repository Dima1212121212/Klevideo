from __future__ import annotations
import json, time, urllib.error, urllib.request
from pathlib import Path
from state import digest

class StageBlocked(RuntimeError): pass

def request(endpoint,route,body=None,timeout=30):
    if not endpoint.startswith(('http://127.0.0.1:','http://localhost:')):
        raise ValueError('Сервис должен использовать loopback')
    data=None if body is None else json.dumps(body,ensure_ascii=False).encode()
    with urllib.request.urlopen(urllib.request.Request(endpoint+route,data=data,headers={'Content-Type':'application/json'}),timeout=timeout) as r:
        raw=r.read()
        return json.loads(raw) if raw else {}

class ComfyAdapter:
    def __init__(self,journal,endpoint='http://127.0.0.1:8188'):
        self.journal,self.endpoint=journal,endpoint
    def reconcile(self,row):
        history=request(self.endpoint,'/history')
        queue=request(self.endpoint,'/queue')
        matches=[]
        for pid,item in history.items():
            if item['prompt'][3].get('local_video_token')==row['token']: matches.append(pid)
        for item in queue['queue_running']+queue['queue_pending']:
            if item[3].get('local_video_token')==row['token']: matches.append(item[1])
        matches=list(set(matches))
        if len(matches)>1: raise StageBlocked('Несколько заданий с одним token; требуется разбор')
        if matches:
            self.journal.update(row['entity'],row['attempt'],row['kind'],external_id=matches[0],state='submitted')
            return matches[0]
        raise StageBlocked('Неизвестный результат отправки: token не найден в queue/history. Автоповтор заблокирован')
    def submit(self,entity,attempt,graph):
        prior=self.journal.get(entity,attempt,'comfy')
        row=self.journal.intent(entity,attempt,'comfy',graph)
        if row['external_id']: return row['external_id']
        if prior: return self.reconcile(row)
        try:
            response=request(self.endpoint,'/prompt',{'prompt':graph,'client_id':row['token'],'extra_data':{'local_video_token':row['token'],'entity_id':entity,'attempt':attempt}})
            pid=response['prompt_id']
        except urllib.error.HTTPError as e:
            # HTTP rejection is recorded, but timeout/503 may follow accepted submission.
            self.journal.update(entity,attempt,'comfy',state='unknown' if e.code>=500 else 'rejected',error=str(e))
            raise StageBlocked('Comfy HTTP '+str(e.code)+'; сверить history перед повтором') from e
        except Exception as e:
            self.journal.update(entity,attempt,'comfy',state='unknown',error=str(e))
            raise StageBlocked('Неизвестный результат Comfy: '+str(e)) from e
        self.journal.update(entity,attempt,'comfy',state='submitted',external_id=pid)
        return pid
    def poll(self,entity,attempt,pid):
        result=request(self.endpoint,'/history/'+pid).get(pid)
        if not result:
            queue=request(self.endpoint,'/queue')
            if any(item[1]==pid for item in queue['queue_running']+queue['queue_pending']): return None
            result=request(self.endpoint,'/history/'+pid).get(pid)
            if not result:
                self.journal.update(entity,attempt,'comfy',state='unknown',error='Prompt ID absent from queue and history')
                raise StageBlocked(f'ComfyUI не подтвердил {pid} в очереди или истории. Повторная отправка заблокирована')
        state=result.get('status',{})
        if state.get('status_str')=='error':
            self.journal.update(entity,attempt,'comfy',state='failed',error=json.dumps(state))
            raise StageBlocked('Comfy execution error; inspect saved journal')
        if not state.get('completed'): return None
        self.journal.update(entity,attempt,'comfy',state='completed',output=json.dumps(result['outputs']))
        return result['outputs']

class MagoAdapter:
    """Explicit checkpoint until an installed, verified import/UI bridge is available.

    Does not write Mago SQLite or call private IPC. Each operation stays visibly blocked.
    """
    operations=('create_project','insert_script','get_cast','get_shots','replace_fields',
                'attach_reference','retry_image','retry_shot','select_take',
                'generate_h3_without_storyboards','export_timeline','read_script','map_media')
    def __init__(self,root): self.root=Path(root)
    def receipt(self):
        path=self.root.parent/'mago_binding.json'
        if not path.exists(): return None
        result=json.loads(path.read_text(encoding='utf-8'))
        if not result.get('project_id') or result.get('live_database_modified_directly') is not False:
            raise StageBlocked('Invalid Mago receipt')
        return result
    def checkpoint(self,operation,entity,payload):
        if operation not in self.operations: raise ValueError('Unknown Mago operation')
        receipt=self.receipt()
        if operation=='create_project' and receipt:
            if receipt.get('controller_script_hash')!=digest(payload):raise StageBlocked('Mago receipt belongs to another controller plan; new verified project required')
            return receipt
        p=self.root/'mago_pending'/f'{operation}_{entity}.json'
        p.parent.mkdir(exist_ok=True)
        if not p.exists():
            p.write_text(json.dumps({'operation':operation,'entity':entity,'input_hash':digest(payload),
                'state':'needs_verified_mago_bridge','payload':payload,
                'instruction':'Открыть отдельный Script Project в Mago 0.20.2; использовать штатный интерфейс; сохранить экспорт и ID. Автоматическое выполнение пока не подтверждено.'},ensure_ascii=False,indent=2),encoding='utf-8')
        raise StageBlocked('Mago '+operation+': требуется проверенный import/UI bridge; checkpoint '+str(p))
