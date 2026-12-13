"""Shorts diagnostics for ACE-Step's ComfyUI queue guard on the pinned RTX host."""
import json
import subprocess
import threading
from pathlib import Path

from adapters import StageBlocked
from remote_worker import RemoteWorker

LOCK = threading.Lock()
REMOTE = r"""
function ReadJson([string]$url) {
    $request = [Net.HttpWebRequest]::Create($url)
    $request.Proxy = $null
    $request.Timeout = 1800
    $request.ReadWriteTimeout = 1800
    $response = $request.GetResponse()
    try {
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) }
        finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}
function ConnectionRefused([int]$port) {
    $socket = [Net.Sockets.TcpClient]::new()
    try {
        $connect = $socket.ConnectAsync([Net.IPAddress]::Loopback,$port)
        if (-not $connect.Wait(3000)) { return $false }
        return $false
    } catch {
        $e = $_.Exception.GetBaseException()
        return ($e -is [Net.Sockets.SocketException] -and $e.SocketErrorCode -eq 'ConnectionRefused')
    } finally { $socket.Dispose() }
}
function QueueStatus {
    try {
        $q = ReadJson 'http://127.0.0.1:8188/queue'
        if ($null -eq $q.queue_running -or $null -eq $q.queue_pending) { return 'invalid' }
        if ($q.queue_running.Count -gt 0 -or $q.queue_pending.Count -gt 0) { return 'busy' }
        return 'ready'
    } catch {
        if (ConnectionRefused 8188) { return 'offline' }
        return 'invalid'
    }
}
function Report([string]$state,[string]$detail='') {
    @{state=$state;detail=$detail} | ConvertTo-Json -Compress
}
function AceReadiness {
    try {
        $o = ReadJson 'http://127.0.0.1:11434/api/ps'
        if ($null -eq $o.models) { Report 'ollama_unknown'; return }
        if ($o.models.Count -gt 0) { Report 'busy' 'Ollama'; return }
    } catch {
        if (-not (ConnectionRefused 11434)) { Report 'ollama_unknown'; return }
    }
    # Allow desktop usage, but don't submit music over another active GPU job.
    $line = & nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits 2>$null |
        Select-Object -First 1
    if ($line -match '^\s*(\d+)\s*,\s*(\d+)\s*$') {
        if ([int]$Matches[1] -ge 9000 -or [int]$Matches[2] -ge 45) { Report 'busy' 'GPU'; return }
    }
    else { Report 'gpu_unknown'; return }
    Report 'ready'
}
$state = QueueStatus
if ($state -eq 'ready') { AceReadiness; exit 0 }
if ($state -ne 'offline' -or -not $repair) { Report $state; exit 0 }

$task = Get-ScheduledTask -TaskName 'ComfyUI' -TaskPath '\' -ErrorAction SilentlyContinue
$folder = Join-Path $env:USERPROFILE 'ComfyUI'
$exe = Join-Path $folder 'venv\Scripts\python.exe'
if (-not $task -or @($task.Actions).Count -ne 1 -or
    $task.Actions[0].Execute.Trim('"') -ine $exe -or
    $task.Actions[0].WorkingDirectory.TrimEnd('\','/') -ine $folder -or
    $task.Actions[0].Arguments -notmatch '^main\.py(?: |$)' -or
    -not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    Report 'no_launcher'; exit 0
}
if ($task.State -ne 'Running') {
    if ($task.State -ne 'Ready') { Report 'no_launcher'; exit 0 }
    # Do not stop or unload other workloads. Startup itself can allocate VRAM.
    $line = & nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits 2>$null |
        Select-Object -First 1
    if ($line -notmatch '^\s*(\d+)\s*,\s*(\d+)\s*$') { Report 'gpu_unknown'; exit 0 }
    if ([int]$Matches[1] -ge 9000 -or [int]$Matches[2] -ge 45) { Report 'busy' 'GPU'; exit 0 }
    try { Start-ScheduledTask -TaskName 'ComfyUI' -TaskPath '\' -ErrorAction Stop }
    catch { Report 'launcher_error'; exit 0 }
}
$end = (Get-Date).AddSeconds(26)
do {
    Start-Sleep -Seconds 1
    $state = QueueStatus
    if ($state -eq 'ready') { AceReadiness; exit 0 }
    if ($state -eq 'busy') { Report 'busy'; exit 0 }
} while ((Get-Date) -lt $end)
if ((Get-ScheduledTask -TaskName 'ComfyUI' -TaskPath '\').State -eq 'Running') {
    Report 'starting'
} else {
    Report 'launcher_error' ([string](Get-ScheduledTaskInfo -TaskName 'ComfyUI' -TaskPath '\').LastTaskResult)
}
"""

MESSAGES = {
    "ready": "ACE-Step: подключение и очередь проверены. Можно сгенерировать музыку или продолжить прежнее задание.",
    "offline": "ComfyUI на RTX 4090 не отвечает. Нажмите «Восстановить подключение».",
    "invalid": "Очередь ComfyUI не вернула корректный ответ. Запускать второй экземпляр небезопасно.",
    "busy": "RTX 4090 занята. Дождитесь окончания работы и повторите проверку; задачи не останавливались.",
    "no_launcher": "Штатная задача ComfyUI недоступна на RTX 4090. Проверьте её в планировщике Windows.",
    "launcher_error": "Штатный запуск ComfyUI не завершился успешно. Проверьте журнал задачи ComfyUI на RTX 4090.",
    "starting": "ComfyUI ещё запускается. Через несколько секунд нажмите «Проверить подключение».",
    "ollama_unknown": "Не удалось проверить очередь Ollama на RTX 4090. Повторите проверку позже.",
    "gpu_unknown": "Не удалось проверить занятость RTX 4090. ComfyUI не запускался.",
    "ssh": "Нет связи с RTX 4090 по SSH. Проверьте питание компьютера и подключение к сети.",
    "checking": "Другая проверка уже выполняется. Повторите через несколько секунд.",
}


def connection(repair=False):
    if not LOCK.acquire(blocking=False):
        return {"state": "checking", "message": MESSAGES["checking"]}
    try:
        try:
            prefix = "$repair=$true\n" if repair else "$repair=$false\n"
            result = json.loads(RemoteWorker(Path(__file__).parent, None).ssh(prefix + REMOTE))
            state = result["state"]
            detail = result.get("detail", "")
            message = MESSAGES[state]
            if state == "launcher_error" and isinstance(detail, str) and detail.isdigit():
                message += " Код: " + detail + "."
        except (StageBlocked, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            state, message = "ssh", MESSAGES["ssh"]
        return {"state": state, "message": message}
    finally:
        LOCK.release()
