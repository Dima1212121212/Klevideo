"""Start or reopen the local Klevideo web app on Windows."""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler
import webbrowser

ROOT = Path(__file__).resolve().parent
ADDRESS = "http://127.0.0.1:8765"
OPENER = build_opener(ProxyHandler({}))


def ready():
    try:
        with OPENER.open(ADDRESS + "/api/shorts", timeout=1) as response:
            data = json.load(response)
        return isinstance(data.get("projects"), list) and isinstance(data.get("token"), str)
    except (OSError, ValueError, AttributeError):
        return False


def occupying_port():
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=0.5):
            return True
    except OSError:
        return False


def start():
    if ready():
        return "reused"
    if occupying_port():
        for _ in range(10):
            time.sleep(0.3)
            if ready():
                return "reused"
        raise RuntimeError("Port 8765 is in use by another app or an older Klevideo. No process was stopped.")
    state = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "Klevideo"
    state.mkdir(parents=True, exist_ok=True)
    log_path = state / "studio.log"
    with log_path.open("ab") as log:
        child = subprocess.Popen(
            [sys.executable, "-B", "-u", str(ROOT / "web_studio.py")],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if ready():
            return "started"
        if child.poll() is not None:
            break
        time.sleep(0.25)
    raise RuntimeError(f"Klevideo did not become available. Log: {log_path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, "Local\\KlevideoLocalStudio8765")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 20000) not in (0, 0x80):
            raise RuntimeError("Another Klevideo launcher did not finish.")
        try:
            print(f"Klevideo {start()}: {ADDRESS}", flush=True)
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)
    if not args.no_browser:
        webbrowser.open(ADDRESS)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
