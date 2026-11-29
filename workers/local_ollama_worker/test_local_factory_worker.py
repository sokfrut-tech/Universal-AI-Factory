import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_factory_worker as w  # noqa: E402


class LocalFactoryWorkerTests(unittest.TestCase):
    def test_blocks_non_loopback_and_non_http_urls(self):
        self.assertEqual(w.validate_loopback_ollama_url("http://127.0.0.1:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(w.validate_loopback_ollama_url("http://localhost:11434"), "http://localhost:11434")
        self.assertEqual(w.validate_loopback_ollama_url("http://[::1]:11434"), "http://[::1]:11434")

        for bad in (
            "https://api.openai.com/v1",
            "https://dashscope.aliyuncs.com",
            "http://192.168.1.50:11434",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError):
                w.validate_loopback_ollama_url(bad)

    def test_redacts_secrets(self):
        raw = "token sk-abcdefghijklmnop12345 and ghp_0123456789abcdef0123456789 and Bearer mySuperSecretJwtToken123456"
        redacted = w.redact_secrets(raw)
        self.assertNotIn("sk-abcdefghijklmnop12345", redacted)
        self.assertNotIn("ghp_0123456789abcdef0123456789", redacted)
        self.assertNotIn("mySuperSecretJwtToken123456", redacted)

    def test_skips_completed_and_writes_substantive_report_via_loopback_mock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q_in = root / "coordination" / "qwen" / "inbox"
            q_out = root / "coordination" / "qwen" / "outbox"
            q_in.mkdir(parents=True)
            q_out.mkdir(parents=True)

            # Done task (has real REPORT_*, >200B)
            (q_in / "2026-11-25_done_task.md").write_text("# Done\nTest\n", encoding="utf-8")
            (q_out / "REPORT_2026-11-25_DONE_TASK.md").write_text("# Report\n" + ("Detailed finding. " * 20), encoding="utf-8")

            # Pending task (only has empty ACK_, must NOT be considered done)
            (q_in / "2026-11-26_open_task.md").write_text("# Open Task\nInspect Jarvis memory module.\n", encoding="utf-8")
            (q_out / "ACK_2026-11-26_open_task.md").write_text("ACK only", encoding="utf-8")

            class MockHandler(BaseHTTPRequestHandler):
                def log_message(self, format, *args):
                    return

                def do_GET(self):
                    if self.path == "/api/tags":
                        body = json.dumps({"models": [{"name": "qwen3.5:4b"}]}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                def do_POST(self):
                    if self.path == "/api/generate":
                        _len = int(self.headers.get("Content-Length", "0"))
                        _ = self.rfile.read(_len)
                        reply = (
                            "## Резюме\nПроверена спецификация задачи. Требуется аудит.\n\n"
                            "## Риски\nФизический телефон ещё не тестировался. Секрет Bearer abcd1234567890efghij не должен утечь."
                        )
                        body = json.dumps({"response": reply}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

            server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                dry = w.run_once(root, base_url=url, model="qwen3.5:4b", channels=["qwen"], dry_run=True)
                self.assertEqual(dry["pending_total"], 1)

                done = w.run_once(root, base_url=url, model="qwen3.5:4b", channels=["qwen"], dry_run=False, max_tasks=1)
                self.assertEqual(len(done["processed"]), 1)
                report_path = root / done["processed"][0]["report"]
                self.assertTrue(report_path.is_file())
                content = report_path.read_text(encoding="utf-8")
                self.assertIn("Проверена спецификация задачи", content)
                self.assertNotIn("abcd1234567890efghij", content)
                ledger_files = list((root / "coordination" / "local_worker" / "ledger").glob("*.json"))
                self.assertEqual(len(ledger_files), 1)
                ledger = json.loads(ledger_files[0].read_text(encoding="utf-8"))
                self.assertEqual(ledger["status"], "COMPLETED")
                self.assertEqual(ledger["report_sha256"], hashlib.sha256(report_path.read_bytes()).hexdigest())
                self.assertTrue(ledger["run_id"])

                # Subsequent scan must see 0 pending tasks
                dry2 = w.run_once(root, base_url=url, model="qwen3.5:4b", channels=["qwen"], dry_run=True)
                self.assertEqual(dry2["pending_total"], 0)
            finally:
                server.shutdown()
                server.server_close()

    def test_refuses_empty_ack_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q_in = root / "coordination" / "qwen" / "inbox"
            q_in.mkdir(parents=True)
            (q_in / "task1.md").write_text("# Task 1\nVerify something\n", encoding="utf-8")

            def fake_transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                return {"response": "ACK"}

            result = w.run_once(root, base_url="http://127.0.0.1:11434", model="qwen3.5:4b", channels=["qwen"], transport=fake_transport)
            self.assertEqual(result["processed"][0]["status"], "FAILED")
            self.assertFalse(list((root / "coordination" / "qwen" / "outbox").glob("REPORT_*.md")))
            ledger_files = list((root / "coordination" / "local_worker" / "ledger").glob("*.json"))
            self.assertEqual(json.loads(ledger_files[0].read_text(encoding="utf-8"))["status"], "FAILED")

    def test_sends_no_think_extended_context_strips_think_and_falls_back_on_http_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q_in = root / "coordination" / "qwen" / "inbox"
            q_in.mkdir(parents=True)
            (q_in / "task2.md").write_text("# Task 2\nAudit local Qwen runtime constraints.\n", encoding="utf-8")

            seen_payloads = []

            def fake_transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                seen_payloads.append(dict(payload))
                if len(seen_payloads) == 1:
                    raise urllib.error.HTTPError(
                        url=url,
                        code=400,
                        msg="Bad Request",
                        hdrs=None,
                        fp=io.BytesIO(b"think not supported"),
                    )
                return {
                    "done_reason": "stop",
                    "response": (
                        "<think>скрытые рассуждения не должны попасть в отчёт</think>\n"
                        "## Резюме\nПроверка выполнена офлайн без платных API и показала полную работоспособность.\n\n"
                        "## Следующие шаги\nНе мержить PR без тестов на устройстве."
                    ),
                }

            done = w.run_once(
                root,
                base_url="http://127.0.0.1:11434",
                model="qwen3.5:4b",
                channels=["qwen"],
                transport=fake_transport,
            )
            self.assertEqual(len(seen_payloads), 2)
            self.assertFalse(seen_payloads[0]["think"])
            self.assertEqual(seen_payloads[0]["options"]["num_ctx"], 8192)
            self.assertEqual(seen_payloads[0]["options"]["num_predict"], 4096)
            self.assertNotIn("think", seen_payloads[1])
            self.assertEqual(done["processed"][0]["done_reason"], "stop")

            content = (root / done["processed"][0]["report"]).read_text(encoding="utf-8")
            self.assertNotIn("<think>", content)
            self.assertNotIn("скрытые рассуждения", content)
            self.assertIn("done_reason=stop", content)

    def _make_pending_task(self, root):
        inbox = root / "coordination" / "qwen" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        task = inbox / "ambiguous_task.md"
        task.write_text("# Ambiguous task\nReview a local change.\n", encoding="utf-8")
        return task

    def test_timeout_records_outcome_unknown_and_prevents_automatic_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_pending_task(root)
            generation_calls = []

            def transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                generation_calls.append(timeout_s)
                raise TimeoutError("local generation timed out")

            first = w.run_once(root, channels=["qwen"], transport=transport, max_generation_wait_s=2.0)
            self.assertEqual(first["processed"][0]["status"], "OUTCOME_UNKNOWN")
            self.assertEqual(len(generation_calls), 1)
            ledger_path = next((root / "coordination" / "local_worker" / "ledger").glob("*.json"))
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["status"], "OUTCOME_UNKNOWN")

            second = w.run_once(root, channels=["qwen"], transport=transport)
            self.assertEqual(len(generation_calls), 1)
            self.assertEqual(second["skipped"][0]["status"], "OUTCOME_UNKNOWN")

    def test_explicit_retry_unknown_creates_a_new_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_pending_task(root)
            calls = {"generate": 0}

            def transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                calls["generate"] += 1
                if calls["generate"] == 1:
                    raise TimeoutError("response was not received")
                return {"done_reason": "stop", "response": "A sufficiently long local draft response. " * 5}

            first = w.run_once(root, channels=["qwen"], transport=transport)
            self.assertEqual(first["processed"][0]["status"], "OUTCOME_UNKNOWN")
            second = w.run_once(root, channels=["qwen"], transport=transport, retry_unknown=True)
            self.assertEqual(second["processed"][0]["status"], "COMPLETED")
            self.assertNotEqual(first["processed"][0]["run_id"], second["processed"][0]["run_id"])
            self.assertEqual(second["processed"][0]["attempt_id"].split("-")[-1], "2")

    def test_safe_report_path_accepts_only_expected_repo_outbox_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = root / "coordination" / "qwen" / "outbox" / "REPORT_TASK.md"
            self.assertEqual(expected, w.safe_report_path(
                root, "coordination/qwen/outbox/REPORT_TASK.md"
            ))

    def test_safe_report_path_rejects_absolute_traversal_and_unexpected_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            invalid = (
                "/tmp/REPORT_TASK.md",
                "../REPORT_TASK.md",
                "coordination/qwen/outbox/../../outside.md",
                "coordination\\qwen\\outbox\\REPORT_TASK.md",
                "coordination/qwen/inbox/REPORT_TASK.md",
                "coordination/qwen/outbox/not-a-report.txt",
                "coordination/qwen/outbox//REPORT_TASK.md",
            )
            for report_path in invalid:
                with self.subTest(report_path=report_path):
                    with self.assertRaises(ValueError):
                        w.safe_report_path(root, report_path)

    def test_safe_report_path_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            outside = Path(tmp) / "outside"
            outbox = root / "coordination" / "qwen" / "outbox"
            outbox.mkdir(parents=True)
            outside.mkdir()
            external_report = outside / "REPORT_EXTERNAL.md"
            external_report.write_text("external", encoding="utf-8")
            link = outbox / "REPORT_LINK.md"
            try:
                link.symlink_to(external_report)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink creation is unavailable: {exc}")
            with self.assertRaisesRegex(ValueError, "outside the repository"):
                w.safe_report_path(root, "coordination/qwen/outbox/REPORT_LINK.md")

    def test_stale_running_ledger_never_reads_traversal_report_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            outside_report = Path(tmp) / "outside.md"
            outside_report.write_text("Run ID: STALE-OUTSIDE-1\\n", encoding="utf-8")
            ledger_dir = root / "coordination" / "local_worker" / "ledger"
            ledger_dir.mkdir(parents=True)
            ledger = ledger_dir / ("a" * 64 + ".json")
            w.write_ledger(ledger, {
                "run_id": "STALE-OUTSIDE-1",
                "attempt_id": "STALE-1",
                "status": "RUNNING",
                "report_path": "../outside.md",
            })
            result = w.reconcile_worker_ledger(root)
            self.assertEqual([{"run_id": "STALE-OUTSIDE-1", "status": "OUTCOME_UNKNOWN"}], result)
            updated = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual("OUTCOME_UNKNOWN", updated["status"])
            self.assertIn("unsafe report_path", updated["reconciliation"])

    def test_stale_running_ledger_is_reconciled_without_replaying(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = self._make_pending_task(root)
            raw = w.redact_secrets(task.read_text(encoding="utf-8"))
            prompt = w.build_task_prompt("qwen", task, raw, root)
            fingerprint = w.task_fingerprint("qwen", task, raw, "qwen3.5:4b", prompt, root)
            path = w.ledger_path(root, fingerprint)
            w.write_ledger(path, {
                "run_id": "STALE-RUN-1", "attempt_id": "STALE-1",
                "attempt_number": 1, "status": "RUNNING",
                "report_path": "coordination/qwen/outbox/REPORT_AMBIGUOUS_TASK.md",
            })
            calls = []

            def transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                calls.append(url)
                return {"response": "This must not be generated automatically."}

            result = w.run_once(root, channels=["qwen"], transport=transport)
            self.assertEqual(calls, [])
            self.assertEqual(result["reconciled"][0]["status"], "OUTCOME_UNKNOWN")
            ledger = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["status"], "OUTCOME_UNKNOWN")

    def test_dry_run_does_not_mutate_running_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = self._make_pending_task(root)
            raw = w.redact_secrets(task.read_text(encoding="utf-8"))
            prompt = w.build_task_prompt("qwen", task, raw, root)
            fingerprint = w.task_fingerprint("qwen", task, raw, "qwen3.5:4b", prompt, root)
            path = w.ledger_path(root, fingerprint)
            w.write_ledger(path, {"run_id": "RUN-1", "attempt_id": "A-1", "status": "RUNNING"})
            result = w.run_once(root, channels=["qwen"], dry_run=True)
            self.assertEqual(result["pending"][0]["ledger_status"], "RUNNING")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "RUNNING")

    def test_generation_timeout_is_bounded_by_remaining_deadline(self):
        import time
        seen = []

        def transport(url, payload=None, timeout_s=10.0):
            seen.append(timeout_s)
            return {"response": "valid response"}

        w._generate_with_think_fallback(
            "http://127.0.0.1:11434", "qwen3.5:4b", "prompt", transport,
            request_timeout_s=20.0, deadline_monotonic=time.monotonic() + 1.0,
        )
        self.assertEqual(len(seen), 1)
        self.assertLessEqual(seen[0], 1.0)



    def test_worker_lock_prevents_concurrent_execution_and_is_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_pending_task(root)
            lock = w.acquire_worker_lock(root)
            try:
                with self.assertRaisesRegex(RuntimeError, "lock already exists"):
                    w.run_once(root, channels=["qwen"], transport=lambda *args, **kwargs: {})
            finally:
                w.release_worker_lock(lock)

            def transport(url, payload=None, timeout_s=10.0):
                if url.endswith("/api/tags"):
                    return {"models": [{"name": "qwen3.5:4b"}]}
                return {"done_reason": "stop", "response": "A sufficiently long local draft response. " * 5}

            result = w.run_once(root, channels=["qwen"], transport=transport)
            self.assertEqual(result["processed"][0]["status"], "COMPLETED")
            self.assertFalse((root / "coordination" / "local_worker" / "worker.lock").exists())




if __name__ == "__main__":
    unittest.main()
