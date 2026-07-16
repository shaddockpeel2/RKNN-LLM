#!/usr/bin/env python3
"""Process boundary and control protocol for local Sherpa-Onnx ASR."""

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Set


SAMPLE_RATE = 16000
CHUNK_SAMPLES = 1600


class ASRUnavailable(RuntimeError):
    """The ASR process is not ready to accept a listening request."""


def _event_payload(event: str, **payload: object) -> Dict[str, object]:
    return {"event": event, **payload}


def _write_event(event: str, **payload: object) -> None:
    message = json.dumps(
        _event_payload(event, **payload),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    print(message, flush=True)


class ASRManager:
    """Manage an isolated Sherpa process and fan out its JSON events."""

    def __init__(
        self,
        asr_python: str,
        service_script: str,
        model_dir: str,
        runtime_dir: str,
        device: str,
        num_threads: int = 1,
        rule1_silence: float = 1.6,
        rule2_silence: float = 0.9,
        rule3_utterance: float = 20.0,
        enabled: bool = False,
    ) -> None:
        self.asr_python = str(Path(asr_python).expanduser().absolute())
        self.service_script = str(Path(service_script).expanduser().resolve())
        self.model_dir = str(Path(model_dir).expanduser().resolve())
        self.runtime_dir = str(Path(runtime_dir).expanduser().resolve())
        self.device = device
        self.num_threads = num_threads
        self.rule1_silence = rule1_silence
        self.rule2_silence = rule2_silence
        self.rule3_utterance = rule3_utterance
        self.enabled = enabled

        self._process: Optional[subprocess.Popen] = None
        self._process_lock = threading.RLock()
        self._ready = threading.Event()
        self._closing = False
        self._listening = False
        self._last_error = ""
        self._subscribers: Set[queue.Queue] = set()

    def _status_payload(self) -> Dict[str, object]:
        with self._process_lock:
            process = self._process
            process_alive = process is not None and process.poll() is None
            return {
                "event": "asr_status",
                "enabled": self.enabled,
                "ready": self.enabled and self._ready.is_set() and process_alive,
                "listening": self._listening,
                "device": self.device,
                "error": self._last_error,
            }

    def status(self) -> Dict[str, object]:
        payload = self._status_payload()
        payload.pop("event", None)
        return payload

    def _publish(self, payload: Dict[str, object]) -> None:
        with self._process_lock:
            subscribers = tuple(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(payload)
            except queue.Full:
                # Partial results are replaceable; a disconnected client must not
                # block the ASR decoder thread.
                try:
                    subscriber.get_nowait()
                    subscriber.put_nowait(payload)
                except (queue.Empty, queue.Full):
                    pass

    def subscribe(self) -> queue.Queue:
        subscriber = queue.Queue(maxsize=64)
        with self._process_lock:
            self._subscribers.add(subscriber)
        subscriber.put_nowait(self._status_payload())
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue) -> None:
        with self._process_lock:
            self._subscribers.discard(subscriber)

    def _environment(self) -> Dict[str, str]:
        environment = os.environ.copy()
        existing = environment.get("LD_LIBRARY_PATH", "")
        paths = [self.runtime_dir]
        if existing:
            paths.append(existing)
        environment["LD_LIBRARY_PATH"] = ":".join(paths)
        environment["PYTHONUNBUFFERED"] = "1"
        return environment

    def _command(self) -> list:
        return [
            self.asr_python,
            "-u",
            self.service_script,
            "--model-dir",
            self.model_dir,
            "--device",
            self.device,
            "--num-threads",
            str(self.num_threads),
            "--rule1-min-trailing-silence",
            str(self.rule1_silence),
            "--rule2-min-trailing-silence",
            str(self.rule2_silence),
            "--rule3-min-utterance-length",
            str(self.rule3_utterance),
        ]

    def start_process(self, timeout: float = 15.0) -> None:
        if not self.enabled:
            return

        with self._process_lock:
            if self._process is not None and self._process.poll() is None:
                return
            try:
                self._validate_paths()
            except ASRUnavailable as exc:
                self._last_error = str(exc)
                raise
            self._closing = False
            self._ready.clear()
            self._listening = False
            self._last_error = ""
            try:
                process = subprocess.Popen(
                    self._command(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=self._environment(),
                )
            except OSError as exc:
                self._last_error = "无法启动语音识别进程"
                raise ASRUnavailable(self._last_error) from exc
            self._process = process
            threading.Thread(
                target=self._read_stdout,
                args=(process,),
                name="asr-events",
                daemon=True,
            ).start()
            threading.Thread(
                target=self._read_stderr,
                args=(process,),
                name="asr-log",
                daemon=True,
            ).start()

        self._publish(self._status_payload())
        if not self._ready.wait(timeout):
            self._terminate_process("语音识别模型加载超时")
            raise ASRUnavailable("语音识别模型加载超时")
        if not self.status()["ready"]:
            raise ASRUnavailable(self._last_error or "语音识别服务不可用")

    def _validate_paths(self) -> None:
        required = {
            "ASR Python": self.asr_python,
            "ASR service": self.service_script,
            "ASR model directory": self.model_dir,
            "ASR runtime": self.runtime_dir,
        }
        for label, value in required.items():
            path = Path(value)
            if not path.exists():
                raise ASRUnavailable("%s 不存在" % label)
        if not Path(self.runtime_dir, "librknnrt.so").is_file():
            raise ASRUnavailable("ASR runtime 中缺少 librknnrt.so")
        for filename in ("encoder.rknn", "decoder.rknn", "joiner.rknn", "tokens.txt"):
            if not Path(self.model_dir, filename).is_file():
                raise ASRUnavailable("ASR 模型缺少 %s" % filename)

    def _read_stdout(self, process: subprocess.Popen) -> None:
        stream = process.stdout
        if stream is None:
            return
        try:
            for line in stream:
                try:
                    payload = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(payload, dict):
                    self._handle_event(process, payload)
        finally:
            stream.close()
            with self._process_lock:
                same_process = self._process is process
                closing = self._closing
                if same_process:
                    self._process = None
                    self._ready.clear()
                    self._listening = False
            if same_process and not closing:
                message = "语音识别进程意外退出"
                with self._process_lock:
                    self._last_error = message
                self._publish(
                    _event_payload(
                        "asr_error",
                        message=message,
                    )
                )
                self._publish(self._status_payload())

    @staticmethod
    def _read_stderr(process: subprocess.Popen) -> None:
        stream = process.stderr
        if stream is None:
            return
        try:
            for line in stream:
                message = line.rstrip()
                if message:
                    print("[asr] " + message, file=sys.stderr, flush=True)
        finally:
            stream.close()

    def _handle_event(self, process: subprocess.Popen, payload: Dict[str, object]) -> None:
        if payload.get("event") == "asr_status":
            with self._process_lock:
                if self._process is not process:
                    return
                self._listening = bool(payload.get("listening", False))
                if payload.get("ready"):
                    self._ready.set()
                if payload.get("error"):
                    self._last_error = str(payload["error"])
        elif payload.get("event") == "asr_error":
            with self._process_lock:
                if self._process is not process:
                    return
                self._last_error = str(payload.get("message", "语音识别失败"))
                self._listening = False
        self._publish(payload)

    def _send_command(self, command: str) -> None:
        with self._process_lock:
            process = self._process
            if process is None or process.poll() is not None or process.stdin is None:
                raise ASRUnavailable("语音识别服务不可用")
            try:
                process.stdin.write(command + "\n")
                process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise ASRUnavailable("语音识别服务连接已断开") from exc

    def start(self) -> Dict[str, object]:
        if not self.enabled:
            raise ASRUnavailable("语音输入未启用")
        self.start_process()
        with self._process_lock:
            self._last_error = ""
        self._send_command("start")
        return {"ok": True, "listening": True}

    def stop(self) -> Dict[str, object]:
        if not self.enabled:
            raise ASRUnavailable("语音输入未启用")
        self._send_command("stop")
        return {"ok": True, "listening": False}

    def _terminate_process(self, reason: str) -> None:
        with self._process_lock:
            process = self._process
            self._closing = True
            if process is None:
                return
            self._last_error = reason
            try:
                if process.stdin is not None:
                    process.stdin.write("shutdown\n")
                    process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1.0)
        with self._process_lock:
            if self._process is process:
                self._process = None
                self._ready.clear()
                self._listening = False

    def close(self) -> None:
        with self._process_lock:
            self._closing = True
            process = self._process
        if process is not None:
            self._terminate_process("ASR 服务已关闭")


class ASRWorker:
    """Run one-utterance endpointed recognition inside the child process."""

    def __init__(self, args) -> None:
        self.args = args
        self.commands: "queue.Queue[str]" = queue.Queue()
        self.shutdown = threading.Event()
        self.listening = False
        self.audio = None
        self.stream = None
        self.last_text = ""

    def _read_commands(self) -> None:
        try:
            for line in sys.stdin:
                command = line.strip().lower()
                if command:
                    self.commands.put(command)
        finally:
            self.commands.put("shutdown")

    def _emit_status(self, message: str = "", error: str = "") -> None:
        _write_event(
            "asr_status",
            ready=True,
            listening=self.listening,
            device=self.args.device,
            message=message,
            error=error,
        )

    def _release_audio(self) -> None:
        self.listening = False
        self.stream = None
        self.audio = None
        self.last_text = ""

    def _start_listening(self, recognizer) -> None:
        if self.listening:
            return
        try:
            import sherpa_onnx

            self.audio = sherpa_onnx.Alsa(self.args.device)
            sample_rate = int(self.audio.actual_sample_rate or SAMPLE_RATE)
            self.stream = recognizer.create_stream()
            self.listening = True
            self.last_text = ""
            self._emit_status("正在监听耳机麦克风")
            self.sample_rate = sample_rate
        except Exception as exc:
            self._release_audio()
            _write_event("asr_error", message="无法打开麦克风设备")
            self._emit_status("麦克风不可用", "无法打开麦克风设备")
            print("ASR microphone error: %s" % exc, file=sys.stderr, flush=True)

    def _stop_listening(self, message: str = "已停止监听") -> None:
        if self.listening:
            self._release_audio()
            self._emit_status(message)

    def _handle_commands(self, recognizer) -> None:
        while True:
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                return
            if command == "start":
                self._start_listening(recognizer)
            elif command == "stop":
                self._stop_listening()
            elif command == "shutdown":
                self._stop_listening("ASR 服务已关闭")
                self.shutdown.set()
                return

    def run(self) -> int:
        try:
            import sherpa_onnx

            model_dir = Path(self.args.model_dir)
            recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                tokens=str(model_dir / "tokens.txt"),
                encoder=str(model_dir / "encoder.rknn"),
                decoder=str(model_dir / "decoder.rknn"),
                joiner=str(model_dir / "joiner.rknn"),
                num_threads=self.args.num_threads,
                sample_rate=SAMPLE_RATE,
                decoding_method="greedy_search",
                enable_endpoint_detection=True,
                rule1_min_trailing_silence=self.args.rule1_min_trailing_silence,
                rule2_min_trailing_silence=self.args.rule2_min_trailing_silence,
                rule3_min_utterance_length=self.args.rule3_min_utterance_length,
                provider="rknn",
                model_type="zipformer",
            )
        except Exception as exc:
            _write_event("asr_error", message="语音识别模型加载失败")
            print("ASR model error: %s" % exc, file=sys.stderr, flush=True)
            return 1

        threading.Thread(target=self._read_commands, name="asr-commands", daemon=True).start()
        _write_event(
            "asr_status",
            ready=True,
            listening=False,
            device=self.args.device,
            message="语音识别已就绪",
        )

        while not self.shutdown.is_set():
            self._handle_commands(recognizer)
            if self.shutdown.is_set():
                break
            if not self.listening or self.audio is None or self.stream is None:
                time.sleep(0.05)
                continue

            try:
                samples = self.audio.read(CHUNK_SAMPLES)
                if not samples:
                    continue
                self.stream.accept_waveform(self.sample_rate, samples)
                while recognizer.is_ready(self.stream):
                    recognizer.decode_stream(self.stream)

                text = recognizer.get_result(self.stream).strip()
                if text and text != self.last_text:
                    self.last_text = text
                    _write_event("asr_partial", text=text)

                if recognizer.is_endpoint(self.stream):
                    final_text = recognizer.get_result(self.stream).strip()
                    recognizer.reset(self.stream)
                    self._release_audio()
                    if final_text:
                        _write_event("asr_final", text=final_text)
                    self._emit_status("一句话识别完成")
            except Exception as exc:
                self._release_audio()
                _write_event("asr_error", message="语音识别过程中发生错误")
                self._emit_status("语音识别已停止", "语音识别过程中发生错误")
                print("ASR recognition error: %s" % exc, file=sys.stderr, flush=True)

        self._release_audio()
        return 0


def parse_args():
    parser = argparse.ArgumentParser(description="Sherpa-Onnx RKNN ASR worker")
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--num-threads", type=int, default=1)
    parser.add_argument("--rule1-min-trailing-silence", type=float, default=1.6)
    parser.add_argument("--rule2-min-trailing-silence", type=float, default=0.9)
    parser.add_argument("--rule3-min-utterance-length", type=float, default=20.0)
    return parser.parse_args()


def main() -> int:
    return ASRWorker(parse_args()).run()


if __name__ == "__main__":
    raise SystemExit(main())