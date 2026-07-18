#!/usr/bin/env python3
"""Tool-call parsing and safe local music control."""

import json
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Dict[str, object]


_TOOL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.IGNORECASE | re.DOTALL)
_FUNCTION_TAG_RE = re.compile(
    r"<function=([A-Za-z_][A-Za-z0-9_]*)>\s*(.*?)\s*</function>",
    re.IGNORECASE | re.DOTALL,
)


TOOL_PREFIXES = (
    "<tool_call",
    "<function=",
    "<|tool_call|>",
    "tool_call",
    "assistant to=",
    "```",
)


def is_tool_call_candidate(text: str) -> bool:
    """Detect the prefixes used by native and OpenAI-style tool output."""
    stripped = text.lstrip()
    if not stripped:
        return False
    if stripped.startswith(TOOL_PREFIXES):
        return True
    return stripped[0] in "[{"


class ToolCallBuffer:
    """Hold only the ambiguous prefix so normal answers remain streaming."""

    def __init__(self) -> None:
        self._buffer = ""
        self._forwarded = False
        self._tool_mode = False

    def feed(self, text: str) -> List[str]:
        if self._forwarded:
            return [text]
        self._buffer += text
        stripped = self._buffer.lstrip()
        if is_tool_call_candidate(self._buffer):
            self._tool_mode = True
            return []
        if (
            len(stripped) < 64
            and stripped.startswith("<")
            and any(prefix.startswith(stripped) for prefix in TOOL_PREFIXES)
        ):
            return []
        self._forwarded = True
        value = self._buffer
        self._buffer = ""
        return [value]

    def finish(self) -> Tuple[Optional[ToolCall], str]:
        if self._forwarded:
            return None, ""
        call = parse_tool_call(self._buffer) if self._tool_mode else None
        if call is not None:
            return call, ""
        return None, self._buffer


def _arguments(value: object) -> Optional[Dict[str, object]]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _from_object(value: object) -> Optional[ToolCall]:
    if not isinstance(value, dict):
        return None

    calls = value.get("tool_calls")
    if isinstance(calls, list) and calls:
        first = calls[0]
        if isinstance(first, dict):
            function = first.get("function")
            if isinstance(function, dict):
                name = function.get("name")
                arguments = _arguments(function.get("arguments", {}))
                if isinstance(name, str) and arguments is not None:
                    return ToolCall(name=name, arguments=arguments)

    function = value.get("function")
    if isinstance(function, dict):
        name = function.get("name")
        arguments = _arguments(function.get("arguments", {}))
        if isinstance(name, str) and arguments is not None:
            return ToolCall(name=name, arguments=arguments)

    name = value.get("name", value.get("tool"))
    arguments = _arguments(value.get("arguments", {}))
    if isinstance(name, str) and arguments is not None:
        return ToolCall(name=name, arguments=arguments)
    return None


def _parse_tool_body(body: str, function_name: str = "") -> Optional[ToolCall]:
    body = body.strip()
    if body.startswith("```") and body.endswith("```"):
        lines = body.splitlines()
        body = "\n".join(lines[1:-1]).strip()

    try:
        parsed = json.loads(body)
    except (TypeError, ValueError):
        parsed = None
    call = _from_object(parsed)
    if call is not None:
        return call

    if function_name:
        arguments = _arguments(parsed if parsed is not None else body)
        if arguments is not None:
            return ToolCall(name=function_name, arguments=arguments)
    return None


def parse_tool_call(text: str) -> Optional[ToolCall]:
    """Parse one constrained call without evaluating model-provided code."""
    for match in _TOOL_TAG_RE.finditer(text):
        call = _parse_tool_body(match.group(1))
        if call is not None:
            return call

    for match in _FUNCTION_TAG_RE.finditer(text):
        call = _parse_tool_body(match.group(2), match.group(1))
        if call is not None:
            return call

    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        stripped = "\n".join(lines[1:-1]).strip()

    try:
        call = _from_object(json.loads(stripped))
    except (TypeError, ValueError):
        call = None
    if call is not None:
        return call

    decoder = json.JSONDecoder()
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except (TypeError, ValueError):
            continue
        call = _from_object(value)
        if call is not None:
            return call
    return None


def tool_result_json(payload: Dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class MusicControlError(RuntimeError):
    """A safe music operation could not be completed."""


class MusicController:
    """Resolve tracks dynamically inside one directory and control one player."""

    allowed_extensions = frozenset({".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"})

    def __init__(self, music_dir: str, player: str = "mpv") -> None:
        self.music_dir = Path(music_dir).expanduser().resolve()
        self.player = shutil.which(player) or (player if Path(player).is_file() else "")
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def execute(self, call: ToolCall) -> Dict[str, object]:
        try:
            if call.name == "play_music":
                return self._play(call.arguments)
            if call.name == "stop_music":
                return self._stop()
            return {"ok": False, "error": "不支持的音乐工具：%s" % call.name}
        except MusicControlError as exc:
            return {"ok": False, "error": str(exc)}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"ok": False, "error": "音乐控制失败：%s" % exc}

    @classmethod
    def voice_intent(cls, prompt: str) -> Optional[ToolCall]:
        """Map unambiguous Chinese voice commands when the model emits no tool call."""
        text = re.sub(r"[，。！？、,.!?；;：:]", "", prompt).strip()
        if re.fullmatch(r"(?:停止|关闭)(?:音乐|播放)?", text):
            return ToolCall(name="stop_music", arguments={})

        match = re.fullmatch(r"(?:来首|播放|放一首|放)(.+?)(?:音乐|歌曲)?", text)
        if match:
            name = match.group(1).strip()
            if name:
                return ToolCall(name="play_music", arguments={"name": name})
        return None

    def _tracks(self) -> List[Path]:
        if not self.music_dir.is_dir():
            raise MusicControlError("音乐目录不存在")
        try:
            return sorted(
                (
                    path
                    for path in self.music_dir.iterdir()
                    if path.is_file()
                    and not path.is_symlink()
                    and path.suffix.casefold() in self.allowed_extensions
                ),
                key=lambda path: path.name.casefold(),
            )
        except OSError as exc:
            raise MusicControlError("无法读取音乐目录") from exc

    @staticmethod
    def _normalise(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).casefold()
        return re.sub(r"[\s\-_—–·'\".!?，。！？、()\[\]{}]+", "", value)

    def _resolve_track(self, requested_name: object) -> Path:
        if not isinstance(requested_name, str) or not requested_name.strip():
            raise MusicControlError("没有识别出要播放的歌曲名称")
        name = requested_name.strip()
        if "/" in name or "\\" in name or name in {".", ".."}:
            raise MusicControlError("歌曲名称不能包含路径")

        tracks = self._tracks()
        query = self._normalise(name)
        exact_name = [path for path in tracks if self._normalise(path.name) == query]
        if len(exact_name) == 1:
            return exact_name[0]

        exact_stem = [path for path in tracks if self._normalise(path.stem) == query]
        if len(exact_stem) == 1:
            return exact_stem[0]

        similar = [
            path
            for path in tracks
            if query and (query in self._normalise(path.stem) or self._normalise(path.stem) in query)
        ]
        if len(similar) == 1:
            return similar[0]
        if len(similar) > 1:
            names = "、".join(path.name for path in similar[:8])
            raise MusicControlError("歌曲名称不唯一，请确认：%s" % names)
        raise MusicControlError("音乐目录中没有找到《%s》" % name)

    def _player_args(self, track: Path) -> List[str]:
        if not self.player:
            raise MusicControlError("未找到可用的音频播放器，请安装 mpv")
        player_name = Path(self.player).name.casefold()
        if player_name in {"ffplay", "ffplay.exe"}:
            return [self.player, "-nodisp", "-autoexit", "-loglevel", "error", str(track)]
        return [self.player, "--no-video", "--really-quiet", "--force-window=no", "--", str(track)]

    def _stop_locked(self) -> bool:
        process = self._process
        self._process = None
        if process is None:
            return False
        if process.poll() is not None:
            return True
        try:
            process.terminate()
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1.0)
        except OSError:
            return False
        return True

    def _play(self, arguments: Dict[str, object]) -> Dict[str, object]:
        track = self._resolve_track(arguments.get("name"))
        with self._lock:
            self._stop_locked()
            try:
                process = subprocess.Popen(
                    self._player_args(track),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError as exc:
                raise MusicControlError("无法启动音频播放器") from exc
            time.sleep(0.08)
            if process.poll() is not None:
                raise MusicControlError("音频播放器未能打开该文件")
            self._process = process
        return {"ok": True, "message": "已开始播放《%s》" % track.name, "name": track.name}

    def _stop(self) -> Dict[str, object]:
        with self._lock:
            stopped = self._stop_locked()
        if stopped:
            return {"ok": True, "message": "已停止播放"}
        return {"ok": True, "message": "当前没有正在播放的音乐"}

    def close(self) -> None:
        with self._lock:
            self._stop_locked()