"""Focused ACE-Step recovery tests without starting GPU jobs."""
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from unittest import TestCase, main
from unittest.mock import patch
import importlib.util
import json

import shorts_music_connection as recovery
import shorts_worker
import web_studio
from http.server import ThreadingHTTPServer

spec = importlib.util.spec_from_file_location("ace_worker", Path(__file__).resolve().parents[1] / "workers/ace_worker.py")
ace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ace)


class Recovery(TestCase):
    def test_receipt_reuses_unknown_success_or_ambiguous_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(shorts_worker.music_key(root), "music")
            def receipt(key, data):
                d = root / "mago_receipts" / key
                d.mkdir(parents=True, exist_ok=True)
                (d / "result.json").write_text(json.dumps(data),encoding="utf-8")
            receipt("music", {"ok":False,"error":"<urlopen error [WinError 10061] refused>"})
            self.assertEqual(shorts_worker.music_key(root), "music_retry_0001")
            # No completed receipt for 0001: reuse that candidate, don't dispatch 0002.
            (root/"mago_receipts"/"music_retry_0001").mkdir()
            (root/"mago_receipts"/"music_retry_0001"/"request.json").write_text("{}")
            self.assertEqual(shorts_worker.music_key(root), "music_retry_0001")
            receipt("music_retry_0001", {"ok":False,"retryable_before_music":True})
            self.assertEqual(shorts_worker.music_key(root), "music_retry_0002")
            receipt("music_retry_0002", {"ok":True})
            self.assertEqual(shorts_worker.music_key(root), "music_retry_0002")
            receipt("music_retry_0002", {"ok":False,"error":"inference failed"})
            self.assertEqual(shorts_worker.music_key(root), "music_retry_0002")

    def test_missing_comfy_does_not_infer(self):
        with patch.object(ace.urllib.request, "build_opener") as build:
            build.return_value.open.side_effect=URLError(ConnectionRefusedError())
            with self.assertRaisesRegex(ace.PreflightBlocked, "ComfyUI"):
                ace.preflight()
            build.return_value.open.assert_called_once()

    def test_route_requires_origin_token_and_fixed_payload(self):
        with ThreadingHTTPServer(("127.0.0.1",0),web_studio.Handler) as server:
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            def post(payload, token):
                req=Request(base+"/api/shorts/music-connection",json.dumps(payload).encode(),
                            {"Content-Type":"application/json","Origin":base,"X-Studio-Token":token})
                with urlopen(req,timeout=4) as response:
                    return json.load(response)
            try:
                with patch.object(recovery.RemoteWorker,"ssh",return_value='{"state":"ready"}') as ssh:
                    for payload,token,status in [
                       ({"repair":True},"bad",403),
                       ({"repair":True,"command":"not allowed"},web_studio.TOKEN,400),
                       ({"repair":"true"},web_studio.TOKEN,400)]:
                        with self.assertRaises(HTTPError) as err:
                            post(payload,token)
                        self.assertEqual(err.exception.code,status)
                    ssh.assert_not_called()
                    self.assertEqual(post({"repair":False},web_studio.TOKEN)["state"],"ready")
                    self.assertTrue(ssh.call_args.args[0].startswith("$repair=$false"))
                    self.assertEqual(post({"repair":True},web_studio.TOKEN)["state"],"ready")
                    self.assertTrue(ssh.call_args.args[0].startswith("$repair=$true"))
            finally:
                server.shutdown()
                thread.join()


if __name__=="__main__":
    main()
