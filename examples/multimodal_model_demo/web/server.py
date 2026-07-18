#!/usr/bin/env python3
"""Minimal LAN gateway for the Qwen3-VL RK3588 worker."""

import argparse
import cgi
import json
import math
import mimetypes
import os
import queue
import signal
import shlex
import socket
import struct
import subprocess
import tempfile
import threading
import time
import wave
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Generator, Optional, Tuple
from urllib.parse import unquote, urlsplit

from asr_service import ASRManager, ASRUnavailable
from tools import MusicController, ToolCall, ToolCallBuffer, tool_result_json


MAX_BODY_BYTES = 12 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PROMPT_BYTES = 64 * 1024
MAX_FRAME_BYTES = 16 * 1024 * 1024

OP_CHAT = 1
OP_RESET = 2
OP_PING = 3
OP_TOOL_RESULT = 4

EVENT_TOKEN = 1
EVENT_DONE = 2
EVENT_ERROR = 3
EVENT_RESET = 4
EVENT_PONG = 5

EVENT_NAMES = {
    EVENT_TOKEN: "token",
    EVENT_DONE: "done",
    EVENT_ERROR: "error",
    EVENT_RESET: "reset",
    EVENT_PONG: "pong",
}

IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


class WorkerUnavailable(RuntimeError):
    """The local native worker cannot accept a request."""


class WorkerProtocolError(RuntimeError):
    """The local worker returned an invalid frame."""


class WorkerClient:
    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path

    def _connect(self, timeout: float = 2.0) -> socket.socket:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(self.socket_path)
            connection.settimeout(None)
            return connection
        except OSError as exc:
            connection.close()
            raise WorkerUnavailable("推理服务尚未启动或已停止") from exc

    @staticmethod
    def _read_exact(connection: socket.socket, size: int) -> Optional[bytes]:
        chunks = []
        remaining = size
        while remaining:
            chunk = connection.recv(remaining)
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @staticmethod
    def _send_frame(connection: socket.socket, payload: bytes) -> None:
        if len(payload) > MAX_FRAME_BYTES:
            raise WorkerProtocolError("请求数据过大")
        connection.sendall(struct.pack("!I", len(payload)) + payload)

    @classmethod
    def _read_frame(cls, connection: socket.socket) -> Optional[Tuple[int, bytes]]:
        header = cls._read_exact(connection, 4)
        if header is None:
            return None
        (frame_size,) = struct.unpack("!I", header)
        if frame_size < 1 or frame_size > MAX_FRAME_BYTES:
            raise WorkerProtocolError("推理服务返回了无效数据")
        frame = cls._read_exact(connection, frame_size)
        if frame is None:
            raise WorkerProtocolError("推理服务连接意外断开")
        return frame[0], frame[1:]

    def _request(self, payload: bytes) -> Generator[Tuple[int, bytes], None, None]:
        connection = self._connect()
        try:
            self._send_frame(connection, payload)
            while True:
                frame = self._read_frame(connection)
                if frame is None:
                    return
                yield frame
        finally:
            connection.close()

    def _start_request(self, operation: int, image_path: str, prompt: str) -> socket.socket:
        path_bytes = image_path.encode("utf-8")
        prompt_bytes = prompt.encode("utf-8")
        if len(path_bytes) > 4096 or len(prompt_bytes) > MAX_PROMPT_BYTES:
            raise WorkerProtocolError("请求内容过大")

        payload = (
            bytes((operation,))
            + struct.pack("!I", len(path_bytes))
            + struct.pack("!I", len(prompt_bytes))
            + path_bytes
            + prompt_bytes
        )
        connection = self._connect()
        try:
            self._send_frame(connection, payload)
            return connection
        except OSError:
            connection.close()
            raise WorkerUnavailable("无法连接到推理服务")

    def start_chat(self, image_path: str, prompt: str) -> socket.socket:
        return self._start_request(OP_CHAT, image_path, prompt)

    def start_tool_result(self, result: str) -> socket.socket:
        return self._start_request(OP_TOOL_RESULT, "", result)

    def read_events(self, connection: socket.socket) -> Generator[Tuple[int, bytes], None, None]:
        while True:
            frame = self._read_frame(connection)
            if frame is None:
                return
            yield frame

    def ping(self) -> bool:
        try:
            events = self._request(bytes((OP_PING,)))
            event = next(events, None)
            return event is not None and event[0] == EVENT_PONG
        except (OSError, WorkerUnavailable, WorkerProtocolError):
            return False

    def reset(self) -> None:
        events = self._request(bytes((OP_RESET,)))
        event = next(events, None)
        if event is None:
            raise WorkerUnavailable("推理服务连接意外断开")
        if event[0] == EVENT_ERROR:
            raise WorkerProtocolError(event[1].decode("utf-8", errors="replace"))
        if event[0] != EVENT_RESET:
            raise WorkerProtocolError("推理服务返回了无效的重置结果")


class TonePlayer:
    """Play a short local acknowledgement without joining the ASR loop."""

    def __init__(self, sound_path: str = "", player: str = "mpv") -> None:
        candidate = Path(sound_path).expanduser().resolve() if sound_path else None
        if candidate is not None and candidate.is_file():
            self.path = str(candidate)
            self.temporary = False
        else:
            self.path = self._create_tone()
            self.temporary = True
        self.player = player

    @staticmethod
    def _create_tone() -> str:
        handle = tempfile.NamedTemporaryFile(prefix="vision-desk-wake-", suffix=".wav", delete=False)
        path = handle.name
        handle.close()
        sample_rate = 16000
        samples = []
        for index in range(int(sample_rate * 0.12)):
            envelope = min(1.0, index / 160.0, (sample_rate * 0.12 - index) / 320.0)
            value = int(12000 * envelope * math.sin(2 * math.pi * 880 * index / sample_rate))
            samples.append(struct.pack("<h", value))
        with wave.open(path, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes(b"".join(samples))
        return path

    def play(self) -> None:
        try:
            command = shlex.split(self.player)
            if not command:
                print("[wake] 提示音播放器命令为空", file=sys.stderr, flush=True)
                return
            full_command = command + ["--no-video", "--really-quiet", self.path]
            print("[wake] 播放提示音: %s" % " ".join(full_command), flush=True)
            subprocess.Popen(
                full_command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            print("[wake] 无法启动提示音播放器: %s" % exc, file=sys.stderr, flush=True)
        except ValueError as exc:
            print("[wake] 提示音播放器命令无效: %s" % exc, file=sys.stderr, flush=True)

    def close(self) -> None:
        if not self.temporary:
            return
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class AppState:
    def __init__(
        self,
        worker: WorkerClient,
        music: MusicController,
        asr: ASRManager,
        wake_sound: str,
        wake_sound_player: str,
    ) -> None:
        self.worker = worker
        self.music = music
        self.asr = asr
        self.tone = TonePlayer(wake_sound, wake_sound_player)
        print("[wake] 提示音文件: %s" % self.tone.path, flush=True)
        self.request_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.worker_ready = False
        self.last_error = ""

    def publish_voice_event(self, event: str, **payload: object) -> None:
        self.asr._publish({"event": event, **payload})

    def run_voice_prompt(self, prompt: str) -> None:
        if not self.request_lock.acquire(blocking=False):
            self.publish_voice_event("voice_busy", message="模型正在回答，请稍后再说")
            return

        connections = []
        try:
            self.asr.pause()
            connection = self.worker.start_chat("", prompt)
            connections.append(connection)
            tool_buffer = ToolCallBuffer()
            worker_error = ""
            pending_tool = None
            remainder = ""
            for event_id, body in self.worker.read_events(connection):
                if event_id == EVENT_TOKEN:
                    text = body.decode("utf-8", errors="replace")
                    for chunk in tool_buffer.feed(text):
                        self.publish_voice_event("voice_token", text=chunk)
                elif event_id == EVENT_ERROR:
                    worker_error = body.decode("utf-8", errors="replace") or "模型推理失败"
                elif event_id == EVENT_DONE:
                    break
            pending_tool, remainder = tool_buffer.finish()
            if pending_tool is None:
                fallback_tool = self.music.voice_intent(prompt)
                if fallback_tool is not None:
                    print(
                        "[voice] 使用明确音乐意图兜底: %s%s" % (
                            fallback_tool,
                            "（Qwen 返回错误）" if worker_error else "（Qwen 未返回工具调用）",
                        ),
                        flush=True,
                    )
                    result = self.music.execute(fallback_tool)
                    print("[music] %s" % result, flush=True)
                    self.publish_voice_event("voice_token", text=result.get("message", result.get("error", "")))
                    worker_error = ""
            if pending_tool is not None and not worker_error:
                print("[voice] 执行 Qwen 工具调用: %s" % pending_tool, flush=True)
                result = self.music.execute(pending_tool)
                print("[music] %s" % result, flush=True)
                tool_connection = self.worker.start_tool_result(tool_result_json(result))
                connections.append(tool_connection)
                tool_buffer = ToolCallBuffer()
                for event_id, body in self.worker.read_events(tool_connection):
                    if event_id == EVENT_TOKEN:
                        text = body.decode("utf-8", errors="replace")
                        for chunk in tool_buffer.feed(text):
                            self.publish_voice_event("voice_token", text=chunk)
                    elif event_id == EVENT_ERROR:
                        worker_error = body.decode("utf-8", errors="replace") or "模型推理失败"
                    elif event_id == EVENT_DONE:
                        break
                _, remainder = tool_buffer.finish()
            if remainder:
                self.publish_voice_event("voice_token", text=remainder)
            if worker_error:
                self.publish_voice_event("voice_error", message="模型推理失败，请稍后重试")
            else:
                self.publish_voice_event("voice_done", prompt=prompt)
        except (OSError, WorkerUnavailable, WorkerProtocolError) as exc:
            self.mark_failed(str(exc))
            self.publish_voice_event("voice_error", message="推理服务当前不可用")
        finally:
            for connection in connections:
                connection.close()
            try:
                self.asr.resume()
            except ASRUnavailable:
                pass
            self.request_lock.release()

    def mark_ready(self) -> None:
        with self.state_lock:
            self.worker_ready = True
            self.last_error = ""

    def mark_failed(self, message: str) -> None:
        with self.state_lock:
            self.worker_ready = False
            self.last_error = message

    def health(self) -> Dict[str, object]:
        busy = self.request_lock.locked()
        with self.state_lock:
            ready = self.worker_ready
            last_error = self.last_error

        if not busy:
            ready = self.worker.ping()
            if ready:
                self.mark_ready()
            else:
                self.mark_failed("推理服务不可用")

        return {
            "ok": ready,
            "model_loaded": ready,
            "busy": busy,
            "platform": "rk3588",
            "error": last_error if not ready else "",
            "asr": self.asr.status(),
        }


class VoiceCoordinator:
    """Consume ASR events and submit completed voice commands server-side."""

    def __init__(self, app_state: AppState) -> None:
        self.app_state = app_state
        self.events = app_state.asr.subscribe()
        self.shutdown = threading.Event()
        self.thread = threading.Thread(
            target=self._run,
            name="voice-coordinator",
            daemon=True,
        )

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        while not self.shutdown.is_set():
            try:
                payload = self.events.get(timeout=0.5)
            except queue.Empty:
                continue
            event = payload.get("event")
            if event == "wake_detected":
                self.app_state.tone.play()
                self.app_state.publish_voice_event("wake_ack", message="已唤醒，请说指令")
            elif event == "asr_final":
                source = payload.get("source")
                text = str(payload.get("text", "")).strip()
                print("[voice] 收到 ASR 完成事件: source=%r text=%r" % (source, text), flush=True)
                if source != "wake":
                    continue
                if text:
                    threading.Thread(
                        target=self.app_state.run_voice_prompt,
                        args=(text,),
                        name="voice-request",
                        daemon=True,
                    ).start()

    def close(self) -> None:
        self.shutdown.set()
        self.app_state.asr.unsubscribe(self.events)
        self.thread.join(timeout=1.0)


def json_bytes(payload: Dict[str, object]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def content_length(headers) -> Optional[int]:
    value = headers.get("Content-Length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def sse_bytes(event_name: str, payload: Dict[str, object]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return ("event: %s\ndata: %s\n\n" % (event_name, data)).encode("utf-8")


class WebRequestHandler(BaseHTTPRequestHandler):
    app_state: AppState
    static_root: Path

    protocol_version = "HTTP/1.1"
    server_version = "Qwen3VLWeb/0.1"

    def log_message(self, format_string: str, *args) -> None:
        # Keep access logs useful on the board without dumping prompts or images.
        print("[web] " + format_string % args, flush=True)

    def _send_json(self, status: int, payload: Dict[str, object]) -> None:
        body = json_bytes(payload)
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_sse_headers(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _write_sse(self, event_name: str, payload: Dict[str, object]) -> bool:
        try:
            self.wfile.write(sse_bytes(event_name, payload))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _handle_asr_stream(self) -> None:
        subscriber = self.app_state.asr.subscribe()
        self.close_connection = True
        try:
            self._send_sse_headers()
            while True:
                try:
                    payload = subscriber.get(timeout=15.0)
                except queue.Empty:
                    try:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        return
                    continue
                event_name = str(payload.get("event", "asr_status"))
                event_payload = {
                    key: value for key, value in payload.items() if key != "event"
                }
                if not self._write_sse(event_name, event_payload):
                    return
        finally:
            self.app_state.asr.unsubscribe(subscriber)

    def _handle_asr_command(self, command: str) -> None:
        try:
            result = self.app_state.asr.start() if command == "start" else self.app_state.asr.stop()
            self._send_json(HTTPStatus.OK, result)
        except ASRUnavailable as exc:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": str(exc)},
            )

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/asr/status":
            self._send_json(HTTPStatus.OK, self.app_state.asr.status())
            return
        if path == "/api/asr/stream":
            self._handle_asr_stream()
            return
        if path == "/healthz":
            health = self.app_state.health()
            self._send_json(HTTPStatus.OK if health["ok"] else HTTPStatus.SERVICE_UNAVAILABLE, health)
            return
        self._serve_static(path)

    def _serve_static(self, path: str) -> None:
        if path == "/":
            relative_path = Path("index.html")
        elif path.startswith("/static/"):
            relative_path = Path(unquote(path[len("/static/"):]))
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})
            return

        try:
            candidate = (self.static_root / relative_path).resolve()
            candidate.relative_to(self.static_root)
        except ValueError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})
            return

        if not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})
            return

        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/chat":
            self._handle_chat()
            return
        if path == "/api/reset":
            self._handle_reset()
            return
        if path == "/api/asr/start":
            self._handle_asr_command("start")
            return
        if path == "/api/asr/stop":
            self._handle_asr_command("stop")
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "接口不存在"})

    def _handle_reset(self) -> None:
        if not self.app_state.request_lock.acquire(blocking=False):
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "上一轮回答仍在生成，请稍候"})
            return

        try:
            self.app_state.worker.reset()
            self.app_state.mark_ready()
            self._send_json(HTTPStatus.OK, {"ok": True})
        except (OSError, WorkerUnavailable, WorkerProtocolError) as exc:
            self.app_state.mark_failed(str(exc))
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法重置推理上下文"})
        finally:
            self.app_state.request_lock.release()

    def _consume_worker(
        self,
        connection: socket.socket,
        write_text,
    ) -> Tuple[Optional[ToolCall], str, str, bool]:
        tool_buffer = ToolCallBuffer()
        worker_error = ""
        saw_terminal_event = False
        for event_id, body in self.app_state.worker.read_events(connection):
            if event_id == EVENT_TOKEN:
                text = body.decode("utf-8", errors="replace")
                for chunk in tool_buffer.feed(text):
                    write_text(chunk)
            elif event_id == EVENT_ERROR:
                worker_error = body.decode("utf-8", errors="replace") or "模型推理失败"
                saw_terminal_event = True
            elif event_id == EVENT_DONE:
                saw_terminal_event = True

        if not saw_terminal_event:
            worker_error = worker_error or "推理服务连接意外断开"
        tool_call, remainder = tool_buffer.finish()
        return tool_call, remainder, worker_error, saw_terminal_event

    def _handle_tool_call(
        self,
        tool_call,
        write_text,
    ) -> Tuple[Optional[socket.socket], str]:
        result = self.app_state.music.execute(tool_call)
        connection = self.app_state.worker.start_tool_result(tool_result_json(result))
        tool_call_result, remainder, worker_error, _ = self._consume_worker(connection, write_text)
        if tool_call_result is not None:
            return connection, "模型在一次请求中产生了多个工具调用，已停止继续执行。"
        if worker_error:
            return connection, "模型未能处理音乐操作结果。"
        return connection, remainder

    def _handle_chat(self) -> None:
        if not self.app_state.request_lock.acquire(blocking=False):
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "上一轮回答仍在生成，请等待完成"})
            return

        image_path = ""
        connection = None
        extra_connection = None
        sse_started = False
        asr_paused = False
        try:
            form = self._parse_multipart()
            prompt, image_path = self._extract_request(form)
            self.app_state.asr.pause()
            asr_paused = True
            connection = self.app_state.worker.start_chat(image_path, prompt)
            self.app_state.mark_ready()
            self._send_sse_headers()
            sse_started = True

            client_disconnected = [False]

            def write_text(text: str) -> None:
                if not text or client_disconnected[0]:
                    return
                if not self._write_sse("token", {"text": text}):
                    client_disconnected[0] = True

            tool_call, remainder, worker_error, _ = self._consume_worker(connection, write_text)
            if tool_call is not None and not worker_error:
                extra_connection, remainder = self._handle_tool_call(
                    tool_call, write_text
                )
            if remainder and not client_disconnected[0]:
                write_text(remainder)

            if worker_error and not client_disconnected[0]:
                self._write_sse("error", {"message": "模型推理失败，请稍后重试"})
            elif not client_disconnected[0]:
                self._write_sse("done", {})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except OverflowError:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "上传内容过大"})
        except (OSError, WorkerUnavailable, WorkerProtocolError) as exc:
            self.app_state.mark_failed(str(exc))
            if sse_started:
                self._write_sse("error", {"message": "推理服务当前不可用"})
            else:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "推理服务当前不可用"})
        finally:
            for active_connection in (connection, extra_connection):
                if active_connection is not None:
                    active_connection.close()
            if image_path:
                try:
                    os.unlink(image_path)
                except FileNotFoundError:
                    pass
            if asr_paused:
                try:
                    self.app_state.asr.resume()
                except ASRUnavailable:
                    pass
            self.app_state.request_lock.release()

    def _parse_multipart(self):
        length = content_length(self.headers)
        if length is None:
            raise ValueError("请求缺少 Content-Length")
        if length <= 0:
            raise ValueError("请求内容为空")
        if length > MAX_BODY_BYTES:
            raise OverflowError()
        if self.headers.get_content_type() != "multipart/form-data":
            raise ValueError("请求必须使用 multipart/form-data")

        return cgi.FieldStorage(
            fp=self.rfile,
            headers=self.headers,
            environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(length),
            },
        )

    @staticmethod
    def _field_value(form, name: str) -> str:
        if name not in form:
            return ""
        field = form[name]
        if isinstance(field, list):
            field = field[0]
        value = field.value
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value or "")

    def _extract_request(self, form) -> Tuple[str, str]:
        prompt = self._field_value(form, "message").strip()
        if not prompt:
            raise ValueError("请输入问题")
        if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise OverflowError()

        image_path = ""
        if "image" not in form:
            return prompt, image_path

        image_field = form["image"]
        if isinstance(image_field, list):
            if len(image_field) != 1:
                raise ValueError("每条消息只能上传一张图片")
            image_field = image_field[0]
        if not getattr(image_field, "filename", None):
            return prompt, image_path

        content_type = (image_field.type or "").lower()
        suffix = IMAGE_TYPES.get(content_type)
        if suffix is None:
            suffix = IMAGE_TYPES.get(mimetypes.guess_type(image_field.filename)[0] or "")
        if suffix is None:
            raise ValueError("仅支持 JPEG、PNG 或 WebP 图片")

        image_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                prefix="qwen3-vl-", suffix=suffix, delete=False
            ) as output:
                image_path = output.name
                written = 0
                while True:
                    chunk = image_field.file.read(64 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_IMAGE_BYTES:
                        raise OverflowError()
                    output.write(chunk)
        except (OSError, OverflowError):
            if image_path:
                try:
                    os.unlink(image_path)
                except FileNotFoundError:
                    pass
            raise

        if written == 0:
            os.unlink(image_path)
            raise ValueError("图片内容为空")
        return prompt, image_path


def parse_args():
    parser = argparse.ArgumentParser(description="Qwen3-VL LAN web gateway")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--worker-socket", required=True)
    parser.add_argument(
        "--static-dir",
        default=str(Path(__file__).resolve().parent / "static"),
    )
    parser.add_argument(
        "--music-dir",
        default=str(Path(__file__).resolve().parents[3] / "music"),
        help="动态扫描的音乐目录",
    )
    parser.add_argument(
        "--music-player",
        default="mpv",
        help="音频播放器命令，默认使用 mpv",
    )
    parser.add_argument(
        "--asr-enabled",
        action="store_true",
        help="启动独立的 Sherpa-Onnx 语音识别进程",
    )
    parser.add_argument(
        "--asr-python",
        default=str(Path(__file__).resolve().parents[3] / "ASR/.venv/bin/python"),
        help="ASR 虚拟环境 Python 解释器",
    )
    parser.add_argument(
        "--asr-model-dir",
        default=str(
            Path(__file__).resolve().parents[3]
            / "ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16"
        ),
        help="Sherpa-Onnx RKNN 模型目录",
    )
    parser.add_argument(
        "--asr-runtime-dir",
        default=str(Path(__file__).resolve().parents[3] / "ASR/rknn-runtime"),
        help="ASR 专用 librknnrt.so 目录",
    )
    parser.add_argument(
        "--asr-device",
        default="plughw:3,0",
        help="ALSA 麦克风设备名",
    )
    parser.add_argument("--asr-num-threads", type=int, default=1)
    parser.add_argument("--asr-rule1-silence", type=float, default=1.6)
    parser.add_argument("--asr-rule2-silence", type=float, default=0.9)
    parser.add_argument(
        "--asr-rule3-utterance", type=float, default=20.0
    )
    parser.add_argument(
        "--enable-wake-word",
        action="store_true",
        help="启用常驻唤醒词识别",
    )
    parser.add_argument("--wake-word", default="小玉米")
    parser.add_argument("--wake-command-timeout", type=float, default=5.0)
    parser.add_argument(
        "--wake-sound",
        default=str(Path(__file__).resolve().parents[3] / "examples/song/new-message-sound.mp3"),
        help="唤醒成功提示音路径",
    )
    parser.add_argument("--wake-sound-player", default="mpv", help="提示音播放器命令")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    static_root = Path(args.static_dir).resolve()
    if not static_root.is_dir():
        raise SystemExit("静态文件目录不存在: %s" % static_root)

    asr = ASRManager(
        asr_python=args.asr_python,
        service_script=str(Path(__file__).resolve().parent / "asr_service.py"),
        model_dir=args.asr_model_dir,
        runtime_dir=args.asr_runtime_dir,
        device=args.asr_device,
        num_threads=args.asr_num_threads,
        rule1_silence=args.asr_rule1_silence,
        rule2_silence=args.asr_rule2_silence,
        rule3_utterance=args.asr_rule3_utterance,
        wake_enabled=args.enable_wake_word,
        wake_word=args.wake_word,
        wake_timeout=args.wake_command_timeout,
        enabled=args.asr_enabled,
    )
    if args.asr_enabled:
        try:
            asr.start_process()
        except ASRUnavailable as exc:
            print("[asr] %s" % exc, flush=True)

    app_state = AppState(
        WorkerClient(args.worker_socket),
        MusicController(args.music_dir, args.music_player),
        asr,
        args.wake_sound,
        args.wake_sound_player,
    )
    voice_coordinator = VoiceCoordinator(app_state)
    if args.asr_enabled:
        voice_coordinator.start()

    class Handler(WebRequestHandler):
        pass

    Handler.app_state = app_state
    Handler.static_root = static_root
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    server.allow_reuse_address = True
    print("Qwen3-VL Web listening on %s:%d" % (args.host, args.port), flush=True)

    shutdown_requested = threading.Event()

    def handle_shutdown(_signum, _frame):
        if shutdown_requested.is_set():
            return
        shutdown_requested.set()
        threading.Thread(
            target=server.shutdown,
            name="web-shutdown",
            daemon=True,
        ).start()

    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)
    try:
        server.serve_forever()
    finally:
        shutdown_requested.set()
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        server.server_close()
        voice_coordinator.close()
        app_state.music.close()
        app_state.tone.close()
        app_state.asr.close()


if __name__ == "__main__":
    main()