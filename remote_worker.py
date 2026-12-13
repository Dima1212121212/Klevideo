"""Transport for the 4090 worker. Remote commands are fixed programs, not model output."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
import subprocess
import time
from pathlib import Path

from adapters import StageBlocked

WORKERS = Path(__file__).resolve().parents[1] / "workers"
HOST = "user@172.18.146.138"
IDENTITY = Path.home() / ".ssh/miem4090"
BASE = "C:/Users/user/SLVideoWorker"
LEGACY_SETUP_NAVIGATION_ERROR = "Mago: ожидается ровно один элемент Create project, найдено 0"
FILESYSTEM_SETUP = r"""
function PrivateDirectory($path) {
    if (-not (Test-Path -LiteralPath $path)) {
        New-Item -ItemType Directory -Path $path | Out-Null
    }
    if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'worker directory cannot be a reparse point'
    }
}
PrivateDirectory $base
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$access = @($sid.Value, 'S-1-5-18', 'S-1-5-32-544')
$acl = Get-Acl -LiteralPath $base
if (-not $acl.AreAccessRulesProtected) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($sid)
    $acl.SetAccessRuleProtection($true, $false)
    foreach($id in $access) {
        $principal = [Security.Principal.SecurityIdentifier]::new($id)
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $principal, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $base -AclObject $acl
}
$acl = Get-Acl -LiteralPath $base
if (-not $acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or
    @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) |
      Where-Object { $_.IdentityReference.Value -notin $access }).Count) {
    throw 'worker ACL is not isolated'
}
PrivateDirectory $run
"""


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def setup_job_key(receipts, already_bound, planned_count=None):
    """Reuse an existing request unless its receipt proves no project was submitted."""
    if receipts:
        key, result = receipts[-1]
        if result is None or result.get("ok"):
            return key
        legacy = key == "setup" and result.get("error") == LEGACY_SETUP_NAVIGATION_ERROR
        legacy_disabled = (key == "setup_director_0001" and
                           result.get("error") == "(-2147220992, None, (None, None, None, 0, None))")
        legacy_scene_controls = result.get("error") == "Mago scene controls not in expected order"
        legacy_ambiguous_title = result.get("error") == "Mago project title is ambiguous"
        legacy_duration = (key == "setup_director_0005" and
                           result.get("error") == "Mago: длительность сцены после записи (таймаут)")
        count_mismatch = re.fullmatch(r"Mago Cast has (\d+) scenes for (\d+) planned shots", result.get("error", ""))
        reconciled_cast = count_mismatch and int(count_mismatch[1]) == planned_count
        safe_retry = (legacy_disabled or legacy_scene_controls or legacy_ambiguous_title or legacy_duration or reconciled_cast or result.get("retryable_bound_setup") is True) if already_bound else (
            legacy or legacy_disabled or result.get("retryable_before_create") is True)
        if not safe_retry:
            return key
    revision = int(key.rsplit("_", 1)[1]) + 1 if receipts and key != "setup" else 1
    return f"setup_director_{revision:04d}"


class RemoteWorker:
    def __init__(self, root, progress):
        self.root, self.progress = root, progress
        self.run_id = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:20]
        self.remote = f"{BASE}/{self.run_id}"
        self.common = ["-i", str(IDENTITY), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                       "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10"]
        self.tunnel = None

    def ssh(self, script):
        def wrap(code):
            return "$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new()\n" + code + "\n"
        # EncodedCommand preserves PowerShell errors and Unicode independently of SSH locale.
        command = base64.b64encode(wrap(script).encode("utf-16-le")).decode("ascii")
        # For larger payloads use stdin: Windows has a command line length limit.
        if len(command) > 6500:
            packed = base64.b64encode(wrap(script).encode("utf-8")).decode("ascii")
            # The payload is pure base64, sent as a single PowerShell statement via stdin.
            script_input = f"try {{ & ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{packed}')))) }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}\nexit 0\n"
            args = ["ssh", *self.common, self.HOST, "powershell -NoProfile -NonInteractive -Command -"]
        else:
            script_input = None
            args = ["ssh", *self.common, self.HOST, "powershell -NoProfile -NonInteractive -EncodedCommand " + command]
        result = subprocess.run(args, input=script_input, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=45)
        if result.returncode:
            raise StageBlocked("SSH 4090: " + (result.stderr.strip() or result.stdout.strip())[-500:])
        return result.stdout.strip()

    HOST = HOST

    def ensure_ollama(self):
        self.ssh(r"""
function TestOllama {
    try { return [bool](Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 2).version }
    catch { return $false }
}
if (TestOllama) { exit 0 }
$exe = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Ollama executable not found' }
$task = 'SLVideo_OllamaServe'
$current = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if (-not $current) {
    $action = New-ScheduledTaskAction -Execute $exe -Argument 'serve' -WorkingDirectory (Split-Path $exe)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Settings $settings | Out-Null
}
if ((Get-ScheduledTask -TaskName $task).State -ne 'Running') { Start-ScheduledTask -TaskName $task }
for ($i = 0; $i -lt 10; $i++) {
    if (TestOllama) { exit 0 }
    Start-Sleep -Seconds 1
}
throw 'Ollama did not respond at 127.0.0.1:11434 after startup'
""")

    def start_tunnel(self, ollama, comfy):
        from urllib.parse import urlparse
        forwards = [(urlparse(comfy).port, 8188)]
        if ollama is not None:
            forwards.append((urlparse(ollama).port, 11434))
        if any(local in (None, 0) for local, _ in forwards):
            raise ValueError("Укажи порты loopback для Ollama и ComfyUI")
        # Existing forwards can be reused. A half-open pair is never overwritten.
        def listening(port):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.4):
                    return True
            except OSError:
                return False
        state = [listening(local) for local, _ in forwards]
        if all(state):
            return
        if any(state):
            forwards = [forward for forward, active in zip(forwards, state) if not active]
        args = ["ssh", *self.common, "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-N"]
        for local, remote in forwards:
            args.extend(["-L", f"127.0.0.1:{local}:127.0.0.1:{remote}"])
        self.tunnel = subprocess.Popen([*args, self.HOST], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(25):
            if all(listening(local) for local, _ in forwards):
                return
            if self.tunnel.poll() is not None:
                error = self.tunnel.stderr.read().decode("utf-8", "replace")
                self.tunnel.stderr.close()
                self.tunnel = None
                raise StageBlocked(f"SSH-туннель 4090: {error.strip()}")
            time.sleep(.4)
        self.close()
        raise StageBlocked("Таймаут SSH-туннеля 4090")

    def close(self):
        if self.tunnel is not None:
            self.tunnel.terminate()
            self.tunnel.wait(timeout=10)
            self.tunnel.stderr.close()
            self.tunnel = None

    def prefix(self):
        return f"$base='{BASE}'; $run='{self.remote}'\n"

    def initialize(self):
        self.ssh(self.prefix() + FILESYSTEM_SETUP)

    def transfer(self, remote_file, local_file, upload=False):
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", remote_file) or ".." in remote_file.split("/"):
            raise ValueError("Invalid worker path")
        local_file = local_file.resolve()
        if not local_file.is_relative_to(self.root.resolve()):
            raise ValueError("Local transfer escaped project")
        remote = f"{self.HOST}:{self.remote}/{remote_file}"
        if upload:
            target = str(local_file)
        else:
            local_file.parent.mkdir(parents=True, exist_ok=True)
            result = local_file.with_suffix(".partial" + local_file.suffix)
            target = str(result)
        args = [target, remote] if upload else [remote, target]
        received = subprocess.run(["scp", *self.common, *args], capture_output=True, timeout=600)
        if received.returncode:
            raise StageBlocked("SCP 4090: " + received.stderr.decode("utf-8", "replace").strip()[-450:])
        if not upload:
            result.replace(local_file)
        return local_file

    def upload_reference(self, image):
        target = f"ref_{sha(image)}{image.suffix.lower()}"
        self.transfer(target, image, upload=True)
        return target

    def setup(self, body):
        # Inspect the old setup receipt separately. A job ID with an unknown
        # result stays the same, including when its deployed code is older.
        registry = self.ssh(self.prefix() + """
$items = @()
$jobs = Join-Path $run 'jobs'
if (Test-Path -LiteralPath $jobs) {
    foreach ($directory in @(Get-ChildItem -LiteralPath $jobs -Directory | Sort-Object Name)) {
        if ($directory.Name -notmatch '^setup(?:_director_[0-9]{4})?$') { continue }
        if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'setup directory is a reparse point' }
        if (-not (Test-Path -LiteralPath (Join-Path $directory.FullName 'request.json'))) { continue }
        $resultFile = Join-Path $directory.FullName 'result.json'
        $result = $null
        if (Test-Path -LiteralPath $resultFile) {
            $receipt = Get-Content -LiteralPath $resultFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $result = @{ ok = $receipt.ok; error = $receipt.error; retryable_before_create = $receipt.retryable_before_create;
                          retryable_bound_setup = $receipt.retryable_bound_setup }
        }
        $items += @{ key = $directory.Name; result = $result }
    }
}
@{ bound = (Test-Path -LiteralPath (Join-Path $run 'mago_project.json')); items = $items } |
    ConvertTo-Json -Compress -Depth 4
""")
        state = json.loads(registry)
        key = setup_job_key([(item["key"], item["result"]) for item in state["items"]], state["bound"], len(body["shots"]))
        return self.call("setup", key, body)

    def call(self, operation, key, body, timeout=2400):
        if operation not in {"doctor", "inspect_setup", "setup", "asset", "shot", "export", "music"}:
            raise ValueError("Unsupported remote operation")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("Invalid worker job name")
        job = f"jobs/{key}"
        request = json.dumps({"operation": operation, "body": body}, ensure_ascii=False).encode("utf-8")
        receipts = self.root / "mago_receipts" / key
        receipts.mkdir(parents=True, exist_ok=True)
        pending_request = receipts / "request.partial.json"
        pending_request.write_bytes(request)
        pending_request.replace(receipts / "request.json")
        payload = base64.b64encode(request).decode("ascii")
        source = (WORKERS / ("ace_worker.py" if operation == "music" else "mago_worker.py")).read_bytes()
        encoded = base64.b64encode(source).decode("ascii")
        fingerprint = hashlib.sha256(request).hexdigest()
        task = f"SLVideo_{self.run_id}"
        python = ("$env:USERPROFILE + '\\Desktop\\video-projects\\volcano_pipeline_20261122\\ACE-Step-1.5\\.venv\\Scripts\\pythonw.exe'"
                  if operation == "music" else "$env:USERPROFILE + '\\ComfyUI\\venv\\Scripts\\pythonw.exe'")
        script = self.prefix() + f"""
$root = Join-Path $run 'jobs'
$job = Join-Path $run '{job}'
$task = '{task}'
$done = Join-Path $job 'result.json'
function EnsureWorkerDirectory($dir) {{
    if (-not (Test-Path -LiteralPath $dir)) {{ New-Item -ItemType Directory -Path $dir | Out-Null }}
    if ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw 'worker directory is a reparse point' }}
}}
EnsureWorkerDirectory $root
EnsureWorkerDirectory $job
$request = Join-Path $job 'request.json'
if (Test-Path -LiteralPath $request) {{
    if ((Get-FileHash -LiteralPath $request -Algorithm SHA256).Hash -ne '{fingerprint}') {{throw 'changed input for the same worker operation'}}
    if (Test-Path -LiteralPath $done) {{ Get-Content -LiteralPath $done -Raw -Encoding UTF8 }}
    exit 0
}}
$exe = {python}
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {{throw 'worker Python not installed at pilot path'}}
if ((Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue).State -eq 'Running') {{throw 'worker task already running'}}
$code = Join-Path $job 'worker.py'
[IO.File]::WriteAllBytes($code,[Convert]::FromBase64String('{encoded}'))
$action = New-ScheduledTaskAction -Execute $exe -Argument ('"' + $code + '"') -WorkingDirectory $job
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Settings $settings -Force | Out-Null
[IO.File]::WriteAllBytes($request,[Convert]::FromBase64String('{payload}'))
try {{
    Start-ScheduledTask -TaskName $task -ErrorAction Stop
}} catch {{
    $failure = @{{ ok = $false; error = ('Task Scheduler: ' + $_.Exception.Message) }} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $job 'dispatch_error.json'), $failure, [Text.UTF8Encoding]::new($false))
    Write-Output $failure
}}
"""
        first = self.ssh(script)
        read = self.prefix() + f"""
$folder = Join-Path $run '{job}'
$done = Join-Path $folder 'result.json'
if (Test-Path -LiteralPath $done) {{
    Get-Content -LiteralPath $done -Raw -Encoding UTF8
}} else {{
    $failure = Join-Path $folder 'dispatch_error.json'
    if (Test-Path -LiteralPath $failure) {{ Get-Content -LiteralPath $failure -Raw -Encoding UTF8 }}
}}
"""
        start = time.monotonic()
        text = first
        last_poll_error = None
        while not text and time.monotonic() - start < timeout:
            self.progress.heartbeat()
            time.sleep(4)
            try:
                text = self.ssh(read)
                last_poll_error = None
            except (StageBlocked, OSError, subprocess.TimeoutExpired) as error:
                last_poll_error = error
        if not text:
            if last_poll_error:
                raise StageBlocked(f"4090: не удалось проверить квитанцию {key}: {last_poll_error}")
            raise StageBlocked(f"4090: нет квитанции {key}. Resume повторно проверит старую заявку.")
        result = json.loads(text)
        pending = receipts / "result.partial.json"
        pending.write_text(text, encoding="utf-8")
        pending.replace(receipts / "result.json")
        if not result["ok"]:
            if operation == "asset" and body.get("prompt") and key.endswith("_prompt_retry") and (
                    result.get("error") == f"Mago: ожидается ровно один элемент поле промпта ассета {body['token']}, найдено 0"):
                return self.call(operation, key.removesuffix("_prompt_retry") + "_prompt_readback", body, timeout)
            if (operation == "asset" and re.fullmatch(r"asset_\d+_[23]", key) and body.get("prompt") and
                    result.get("error") == f"Mago: подтверждение записи промпта для {body['token']} (таймаут)"):
                # The prompt readback precedes Generate Local. This receipt proves
                # the first worker did not reach the generation action.
                return self.call(operation, key + "_prompt_retry", body, timeout)
            raise StageBlocked(f"4090 {key}: {result['error']}")
        data = result["data"]
        if data.get("file"):
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", data["file"]):
                raise StageBlocked("Worker returned invalid file name")
            data["path"] = self.transfer(f"{job}/{data['file']}", self.root / "media" / key / data["file"])
        return data
