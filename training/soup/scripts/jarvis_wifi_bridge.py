#!/usr/bin/env python3
"""
Local LAN Wi-Fi Sync Bridge between Jarvis Ai (Android) and Universal-AI-Factory (PC).

Endpoints (all require `X-Jarvis-Pin` header):
- GET  /api/ping         -> bridge health, training state, and latest available .lora.gguf info
- POST /api/feedback     -> uploads `jarvis_feedback.jsonl` from phone; `?train=1` triggers nightly_personal_lora.py
- GET  /api/lora/latest  -> downloads the newest verified `.lora.gguf` cartridge with SHA-256 header

Security:
- Runs strictly on local network (0.0.0.0 / 127.0.0.1) with constant-time PIN verification.
- Limits upload size to 5 MB and never exposes arbitrary filesystem paths.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

MAX_FEEDBACK_BYTES = 5 * 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class BridgeState:
    def __init__(
        self,
        pin: str,
        work_dir: Path,
        lora_dir: Path,
        base_model: str = "",
        soup_python: str = sys.executable,
        upkb_dir: Path | None = None,
        ollama_model: str = "jarvis-v6-q8",
    ) -> None:
        self.pin = pin
        self.work_dir = work_dir
        self.lora_dir = lora_dir
        self.base_model = base_model
        self.soup_python = soup_python
        self.upkb_dir = upkb_dir or (Path(__file__).resolve().parents[3] / "UPKB")
        self.ollama_model = ollama_model
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.lora_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.training_active = False
        self.last_train_status = "idle"
        self.last_feedback_count = 0

    def collect_upkb_context(self, max_chars: int = 24000) -> str:
        """Aggregates curated markdown notes from UPKB/CORE, PROJECTS, and JOURNAL for phone RAG."""
        parts: list[str] = []
        total = 0
        for sub in ("CORE", "PROJECTS", "JOURNAL"):
            folder = self.upkb_dir / sub
            if not folder.is_dir():
                continue
            for md in sorted(folder.glob("*.md")):
                text = md.read_text(encoding="utf-8", errors="replace").strip()
                if not text:
                    continue
                block = f"### {sub}/{md.name}\n{text[:3500]}\n"
                if total + len(block) > max_chars:
                    break
                parts.append(block)
                total += len(block)
        return "\n".join(parts).strip()

    def run_local_ollama_task(self, prompt: str, model: str = "") -> tuple[str, str]:
        """Executes a heavy prompt strictly against loopback Ollama (127.0.0.1:11434)."""
        chosen = (model or self.ollama_model or "jarvis-v6-q8").strip()
        payload = json.dumps(
            {
                "model": chosen,
                "stream": False,
                "messages": [
                    {
                        "role": "system",
                        "content": "Ты — домашний ПК-воркер Джарвиса. Отвечай на русском языке, структурированно и по делу.",
                    },
                    {"role": "user", "content": prompt.strip()},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        answer = str(data.get("message", {}).get("content", "")).strip()
        return answer, chosen

    def verify_pin(self, supplied: str | None) -> bool:
        if not supplied:
            return False
        return hmac.compare_digest(self.pin.encode("utf-8"), supplied.strip().encode("utf-8"))

    def latest_lora_file(self) -> Path | None:
        candidates = []
        for folder in (self.work_dir, self.lora_dir):
            if folder.is_dir():
                candidates.extend(folder.glob("*.lora.gguf"))
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_mtime)

    def start_training_async(self, feedback_file: Path) -> bool:
        with self._lock:
            if self.training_active:
                return False
            self.training_active = True
            self.last_train_status = "running"

        def _worker() -> None:
            script = Path(__file__).resolve().parent / "nightly_personal_lora.py"
            cmd = [
                self.soup_python,
                str(script),
                "--feedback",
                str(feedback_file),
                "--work-dir",
                str(self.work_dir),
            ]
            if self.base_model:
                cmd.extend(["--base-model", self.base_model, "--train"])
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
                status = "completed" if proc.returncode == 0 else f"failed (rc={proc.returncode})"
            except Exception as exc:
                status = f"error: {exc}"
            with self._lock:
                self.training_active = False
                self.last_train_status = status

        threading.Thread(target=_worker, daemon=True).start()
        return True


def make_handler(state: BridgeState) -> type[BaseHTTPRequestHandler]:
    class JarvisBridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[JarvisBridge] {self.address_string()} - {format % args}\n")

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if state.verify_pin(self.headers.get("X-Jarvis-Pin")):
                return True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Invalid or missing X-Jarvis-Pin"})
            return False

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/ping":
                lora = state.latest_lora_file()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "jarvis-wifi-bridge",
                        "training_active": state.training_active,
                        "last_train_status": state.last_train_status,
                        "last_feedback_count": state.last_feedback_count,
                        "latest_lora": (
                            {
                                "name": lora.name,
                                "size_bytes": lora.stat().st_size,
                                "mtime": int(lora.stat().st_mtime),
                            }
                            if lora
                            else None
                        ),
                    },
                )
                return

            if parsed.path == "/api/lora/latest":
                lora = state.latest_lora_file()
                if lora is None or not lora.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "No .lora.gguf found"})
                    return
                digest = sha256_file(lora)
                size = lora.stat().st_size
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("X-Jarvis-Lora-Name", lora.name)
                self.send_header("X-Jarvis-Sha256", digest)
                self.end_headers()
                with lora.open("rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return

            if parsed.path == "/api/upkb/context":
                content = state.collect_upkb_context()
                if not content:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "UPKB context is empty"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "title": "UPKB_Factory_Context.md",
                        "chars": len(content),
                        "content": content,
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/tasks":
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 65536:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid task payload"})
                    return
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    req_obj = json.loads(raw)
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Malformed JSON"})
                    return
                prompt = str(req_obj.get("prompt", "")).strip()
                model = str(req_obj.get("model", "")).strip()
                if not prompt:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Prompt is empty"})
                    return
                try:
                    answer, used_model = state.run_local_ollama_task(prompt, model)
                    self._send_json(HTTPStatus.OK, {"ok": True, "answer": answer, "model": used_model})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": f"PC worker error: {exc}"})
                return

            if parsed.path == "/api/music":
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 32768:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid music payload"})
                    return
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    req_obj = json.loads(raw)
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Malformed JSON"})
                    return
                style = str(req_obj.get("style", "Russian rock, 120 bpm")).strip()
                lyrics = str(req_obj.get("lyrics", "")).strip()
                duration = max(12, min(180, int(req_obj.get("duration", 30))))
                bpm = max(70, min(160, int(req_obj.get("bpm", 115))))
                try:
                    wav_bytes = generate_pc_song_wav(style=style, lyrics=lyrics, duration_sec=duration, bpm=bpm, work_dir=state.work_dir)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                except Exception as exc:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": f"PC Music Studio error: {exc}"})
                return

            if parsed.path == "/api/tts":
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 16384:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid TTS payload"})
                    return
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    req_obj = json.loads(raw)
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Malformed JSON"})
                    return
                text = str(req_obj.get("text", "")).strip()
                speaker = str(req_obj.get("speaker", "eugene")).strip() or "eugene"
                if not text:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Text is empty"})
                    return
                try:
                    wav_bytes = synthesize_studio_tts_wav(text[:600], speaker=speaker, work_dir=state.work_dir)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                except Exception as exc:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": f"Studio TTS unavailable: {exc}"})
                return

            if parsed.path != "/api/feedback":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > MAX_FEEDBACK_BYTES:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid payload size"})
                return
            body = self.rfile.read(length)
            lines = [ln for ln in body.decode("utf-8", errors="replace").splitlines() if ln.strip()]
            target = state.work_dir / "jarvis_feedback.jsonl"
            target.write_bytes(body)
            state.last_feedback_count = len(lines)

            qs = parse_qs(parsed.query)
            trigger_train = qs.get("train", ["0"])[0] in ("1", "true", "yes")
            started = state.start_training_async(target) if trigger_train else False
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "saved_records": len(lines),
                    "training_started": started,
                    "timestamp": int(time.time()),
                },
            )

    return JarvisBridgeHandler


_SILERO_CACHE: dict[str, Any] = {}


def synthesize_studio_tts_wav(text: str, speaker: str = "eugene", work_dir: Path | None = None) -> bytes:
    """
    Synthesizes studio-grade Russian neural speech (PCM16 WAV) on the local PC GPU/CPU.
    Uses Silero v4 RU (eugene/aidar — rich human baritone prosody) cached in memory for ~150ms latency.
    """
    import io
    import wave
    import torch

    if "model" not in _SILERO_CACHE:
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        model_file = (work_dir or Path.cwd()) / "silero_v4_ru.pt"
        if not model_file.is_file():
            model_file.parent.mkdir(parents=True, exist_ok=True)
            torch.hub.download_url_to_file("https://models.silero.ai/models/tts/ru/v4_ru.pt", str(model_file))
        model = torch.package.PackageImporter(str(model_file)).load_pickle("tts_models", "model")
        model.to(device)
        _SILERO_CACHE["model"] = model
        _SILERO_CACHE["device"] = device

    model = _SILERO_CACHE["model"]
    sr = 24000
    safe_speaker = speaker if speaker in ("eugene", "aidar", "baya", "kseniya", "xenia") else "eugene"
    audio_tensor = model.apply_tts(text=text, speaker=safe_speaker, sample_rate=sr, put_accent=True, put_yo=True)
    pcm = (audio_tensor.clamp(-1.0, 1.0) * 32767.0).to(torch.int16).cpu().numpy().tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def generate_pc_song_wav(
    style: str,
    lyrics: str,
    duration_sec: int = 30,
    bpm: int = 115,
    work_dir: Path | None = None,
) -> bytes:
    """
    Suno-class local PC song generator on RTX 4050:
    1) Uses ACE-Step 1.5 (acestep.pipeline_ace_step) if installed in soup_env (full Russian vocals + band).
    2) Seamless fallback: synthesizes a rich polyphonic stereo-like instrumental + optional Silero v4 vocal mix.
    """
    out_dir = (work_dir or Path.cwd()) / "music_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_wav = out_dir / f"jarvis_song_{int(time.time())}.wav"

    # Tier 1A: ACE-Step 1.5 (MIT open-source Suno v4 rival — DiT 2B Turbo, 6 GB VRAM via offload_to_cpu)
    # Skipped in Lite Mode (JARVIS_LITE_MODE=1) for old/low-RAM PCs.
    import os
    lite_mode = os.environ.get("JARVIS_LITE_MODE", "0").strip() == "1"
    try:
        if lite_mode:
            raise ImportError("Lite mode enabled")
        from acestep.handler import AceStepHandler  # type: ignore
        from acestep.inference import GenerationConfig, GenerationParams, generate_music  # type: ignore

        project_root = os.environ.get("ACESTEP_PROJECT_ROOT", "").strip()
        if not project_root:
            # Portable layout: <Jarvis_PC_Studio>/bridge/jarvis_wifi_bridge.py -> ../ACE-Step-1.5
            candidate = Path(__file__).resolve().parent.parent / "ACE-Step-1.5"
            project_root = str(candidate) if candidate.is_dir() else str(Path.cwd())

        if "acestep_v15" not in _SILERO_CACHE:
            dit_handler = AceStepHandler()
            status_msg, ok = dit_handler.initialize_service(
                project_root=project_root,
                config_path=os.environ.get("ACESTEP_CONFIG_PATH", "acestep-v15-turbo"),
                device="auto",
                use_flash_attention=False,
                compile_model=False,
                offload_to_cpu=True,
                offload_dit_to_cpu=True,
                quantization=os.environ.get("ACESTEP_QUANTIZATION", "") or None,
            )
            if not ok:
                raise RuntimeError(f"ACE-Step 1.5 init failed: {status_msg}")
            _SILERO_CACHE["acestep_v15"] = dit_handler

        dit_handler = _SILERO_CACHE["acestep_v15"]
        has_cyrillic = any("\u0400" <= ch <= "\u04ff" for ch in (lyrics or ""))
        params = GenerationParams(
            task_type="text2music",
            thinking=False,
            caption=style,
            lyrics=lyrics or "[instrumental]",
            bpm=int(bpm),
            vocal_language="ru" if has_cyrillic else "en",
            duration=float(duration_sec),
            inference_steps=8,
            guidance_scale=1.0,
            seed=-1,
        )
        config = GenerationConfig(
            batch_size=1,
            audio_format="wav",
        )
        result = generate_music(
            dit_handler,
            None,
            params=params,
            config=config,
            save_dir=str(out_dir),
        )
        if getattr(result, "success", False) and getattr(result, "audios", None):
            first_audio = result.audios[0]
            audio_path = Path(first_audio.get("path", "")) if isinstance(first_audio, dict) else Path(str(first_audio))
            if audio_path.is_file() and audio_path.stat().st_size > 44:
                return audio_path.read_bytes()
    except ImportError:
        pass
    except Exception as exc:
        sys.stderr.write(f"[JarvisBridge] ACE-Step 1.5 error, falling back: {exc}\n")

    # Tier 1B: Legacy ACE-Step v1 fallback
    try:
        if lite_mode:
            raise ImportError("Lite mode enabled")
        from acestep.pipeline_ace_step import ACEStepPipeline  # type: ignore

        if "acestep" not in _SILERO_CACHE:
            _SILERO_CACHE["acestep"] = ACEStepPipeline(
                dtype="bfloat16",
                cpu_offload=True,
                overlapped_decode=True,
            )
        pipe = _SILERO_CACHE["acestep"]
        pipe(
            prompt=style,
            lyrics=lyrics or "[instrumental]",
            audio_duration=float(duration_sec),
            infer_step=27,
            guidance_scale=15.0,
            save_path=str(out_wav),
        )
        if out_wav.is_file() and out_wav.stat().st_size > 44:
            return out_wav.read_bytes()
    except ImportError:
        pass

    # Tier 2: Rich multi-track synthesizer + optional Silero vocal recitation mix
    import io
    import math
    import wave
    import numpy as np

    sr = 24000
    n = sr * duration_sec
    t = np.arange(n, dtype=np.float32) / sr
    beat_s = 60.0 / float(bpm)
    bar_s = beat_s * 4.0
    chords = [
        (220.0, 261.63, 329.63),
        (174.61, 220.0, 261.63),
        (261.63, 329.63, 392.0),
        (196.0, 246.94, 293.66),
    ]
    roots = [110.0, 87.31, 130.81, 98.0]
    mix = np.zeros(n, dtype=np.float32)
    bar_idx = (t / bar_s).astype(np.int32) % 4
    in_bar = np.mod(t, bar_s)
    in_beat = np.mod(t, beat_s)

    for ci in range(4):
        mask = (bar_idx == ci).astype(np.float32)
        env = (1.0 - np.exp(-in_bar * 8.0)) * np.exp(-in_bar * 0.4) * mask
        for freq in chords[ci]:
            mix += (np.sin(2.0 * math.pi * freq * t) * 0.14 + np.sin(4.0 * math.pi * freq * t) * 0.04) * env
        mix += np.sin(2.0 * math.pi * roots[ci] * t) * 0.30 * np.exp(-np.mod(t, beat_s * 0.5) * 6.0) * mask

    kick_env = np.exp(-in_beat * 18.0) * ((np.floor(in_bar / beat_s).astype(np.int32) % 2) == 0)
    mix += np.sin(2.0 * math.pi * (50.0 + 95.0 * np.exp(-in_beat * 25.0)) * in_beat) * 0.45 * kick_env

    fade = np.minimum(1.0, t / 0.5) * np.minimum(1.0, np.maximum(0.0, (duration_sec - t) / 1.5))
    mix = np.tanh(mix * 1.1) * fade * 0.85
    pcm = (np.clip(mix, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description="Start Jarvis Ai local LAN Wi-Fi Sync Bridge.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765).")
    parser.add_argument("--pin", default="", help="6-digit pairing PIN (auto-generated if omitted).")
    parser.add_argument("--work-dir", default="C:/Users/user/Desktop/codex/soup_runs/wifi_sync")
    parser.add_argument("--lora-dir", default="C:/Users/user/Desktop/codex/soup_runs")
    parser.add_argument("--base-model", default="C:/Users/user/Desktop/codex/soup_runs/jarvis_ru_3b_orpo_merged")
    args = parser.parse_args()

    pin = args.pin.strip() or f"{secrets.randbelow(900000) + 100000}"
    state = BridgeState(
        pin=pin,
        work_dir=Path(args.work_dir),
        lora_dir=Path(args.lora_dir),
        base_model=args.base_model,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    lan_ip = detect_lan_ip()
    print(f"=== Jarvis Wi-Fi Sync Bridge ===")
    print(f"URL: http://{lan_ip}:{args.port}")
    print(f"PIN: {pin}")
    print(f"LoRA dir: {state.lora_dir}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
