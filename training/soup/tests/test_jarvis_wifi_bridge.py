from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from jarvis_wifi_bridge import BridgeState, make_handler  # noqa: E402


def test_wifi_bridge_auth_feedback_and_lora_download() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "work"
        loras = root / "loras"
        loras.mkdir()
        upkb_core = root / "UPKB" / "CORE"
        upkb_core.mkdir(parents=True)
        (upkb_core / "SUMMARY.md").write_text("# Jarvis Core\nOffline-first assistant.", encoding="utf-8")
        fake_lora = loras / "jarvis-test.lora.gguf"
        payload = b"GGUF" + b"\x00" * 128
        fake_lora.write_bytes(payload)

        state = BridgeState(pin="424242", work_dir=work, lora_dir=loras, upkb_dir=root / "UPKB")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. Unauthorized without PIN
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping")
                raise AssertionError("Expected HTTP 401 without PIN")
            except urllib.error.HTTPError as err:
                assert err.code == 401

            # 2. Authorized ping
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/ping",
                headers={"X-Jarvis-Pin": "424242"},
            )
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                assert data["ok"] is True
                assert data["latest_lora"]["name"] == "jarvis-test.lora.gguf"

            # 3. Upload feedback JSONL
            fb_line = json.dumps({"userPrompt": "Привет", "assistantReply": "Привет!", "rating": 1}) + "\n"
            post = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/feedback",
                data=fb_line.encode("utf-8"),
                headers={"X-Jarvis-Pin": "424242", "Content-Type": "application/x-ndjson"},
                method="POST",
            )
            with urllib.request.urlopen(post) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                assert res["ok"] is True
                assert res["saved_records"] == 1
            assert (work / "jarvis_feedback.jsonl").is_file()

            # 4. Download latest LoRA with SHA-256 verification
            dl = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/lora/latest",
                headers={"X-Jarvis-Pin": "424242"},
            )
            with urllib.request.urlopen(dl) as resp:
                got = resp.read()
                assert got == payload
                assert resp.headers["X-Jarvis-Lora-Name"] == "jarvis-test.lora.gguf"
                assert resp.headers["X-Jarvis-Sha256"] == hashlib.sha256(payload).hexdigest()

            # 5. Fetch UPKB context
            upkb_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/upkb/context",
                headers={"X-Jarvis-Pin": "424242"},
            )
            with urllib.request.urlopen(upkb_req) as resp:
                upkb_data = json.loads(resp.read().decode("utf-8"))
                assert upkb_data["ok"] is True
                assert "Offline-first assistant" in upkb_data["content"]
        finally:
            server.shutdown()
            server.server_close()
