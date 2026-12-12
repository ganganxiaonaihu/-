"""kira_mc 音频工具：本机播放、WAV 校验、语音文本清洗。

不依赖 KiraAI ``core.*``，也不依赖第三方库。
播放有三条路：MCI（mp3/wav 通用）→ winsound（wav）→ PowerShell WPF MediaPlayer（mp3）。
成功与否都会把原因写进日志，方便排查“明明有 mp3 却没声音”。
"""

from __future__ import annotations

import ctypes
import io
import math
import struct
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
import uuid
import wave

logger = logging.getLogger("kira_mc.voice")
_LOG = logger


def set_logger(value) -> None:
    """让插件把 voice 的日志接到自己的 logger（否则这些日志进不了 KiraAI 日志）。"""
    global _LOG
    if value is not None:
        _LOG = value


_IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WINDOWS else 0

try:  # 仅 Windows 有 winmm
    _winmm = ctypes.WinDLL("winmm") if _IS_WINDOWS else None
except Exception:  # noqa: BLE001
    _winmm = None
    logger.warning("kira_mc: 加载 winmm 失败，MCI 播放不可用")

_play_lock = threading.Lock()
_current: dict = {"alias": None, "path": None, "thread": None}



# --------------------------------------------------------------------- MCI
def _mci_send(command: str) -> int:
    if _winmm is None:
        return -1
    try:
        return int(_winmm.mciSendStringW(command, None, 0, None))
    except Exception:  # noqa: BLE001
        return -1


def _mci_query(command: str) -> str:
    if _winmm is None:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        _winmm.mciSendStringW(command, buffer, 1024, None)
        return buffer.value
    except Exception:  # noqa: BLE001
        return ""


def _mci_error(code: int) -> str:
    if _winmm is None or code == 0:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(512)
        _winmm.mciGetErrorStringW(int(code), buffer, 512)
        return buffer.value
    except Exception:  # noqa: BLE001
        return ""


def stop_audio() -> None:
    """停止并关闭当前 MCI 播放。幂等，不抛异常。"""
    with _play_lock:
        alias = _current.get("alias")
        _current["alias"] = None
        _current["path"] = None
    if alias:
        try:
            _mci_send(f"stop {alias}")
            _mci_send(f"close {alias}")
        except Exception:  # noqa: BLE001
            pass


def _start_mci(abs_path: str, alias: str, volume: int) -> tuple[bool, str]:
    """MCI 打开并播放；返回 (是否成功, 诊断文本)。"""
    code = _mci_send(f'open "{abs_path}" type mpegvideo alias {alias}')
    if code != 0:
        detail = f"open(mpegvideo)={code} {_mci_error(code)}"
        code = _mci_send(f'open "{abs_path}" alias {alias}')
        if code != 0:
            return False, detail + f"; open(plain)={code} {_mci_error(code)}"
    else:
        detail = "open(mpegvideo)=ok"

    try:
        _mci_send(f"setaudio {alias} volume to {max(0, min(100, int(volume))) * 10}")
    except Exception:  # noqa: BLE001
        pass

    play_code = _mci_send(f"play {alias}")
    if play_code != 0:
        _mci_send(f"close {alias}")
        return False, detail + f"; play={play_code} {_mci_error(play_code)}"

    def _wait_and_close() -> None:
        deadline = time.monotonic() + 180.0
        try:
            while time.monotonic() < deadline:
                if _mci_query(f"status {alias} mode").strip().lower() in ("stopped", "not ready", ""):
                    break
                time.sleep(0.2)
        finally:
            try:
                _mci_send(f"close {alias}")
            except Exception:  # noqa: BLE001
                pass
            with _play_lock:
                if _current.get("alias") == alias:
                    _current["alias"] = None
                    _current["path"] = None

    thread = threading.Thread(target=_wait_and_close, name="kira-mc-audio", daemon=True)
    thread.start()
    with _play_lock:
        _current["alias"] = alias
        _current["path"] = abs_path
        _current["thread"] = thread
    return True, detail


def _play_wav_winsound(abs_path: str) -> tuple[bool, str]:
    try:
        import winsound

        winsound.PlaySound(abs_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        return True, "winsound ok"
    except Exception as exc:  # noqa: BLE001
        return False, f"winsound failed: {exc}"


def _play_mp3_powershell(abs_path: str) -> tuple[bool, str]:
    """最后兜底：用 WPF MediaPlayer 放 mp3（独立进程，不阻塞插件）。"""
    script = (
        "Add-Type -AssemblyName PresentationCore;"
        "$p = New-Object System.Windows.Media.MediaPlayer;"
        "$p.Open([uri]'" + abs_path.replace("'", "''") + "');"
        "$p.Volume = 1.0;"
        "$p.Play();"
        "Start-Sleep -Milliseconds 300;"
        "$last = -1; $still = 0;"
        "while ($still -lt 3) {"
        "  Start-Sleep -Milliseconds 400;"
        "  $pos = [int]$p.Position.TotalMilliseconds;"
        "  if ($pos -eq $last) { $still++ } else { $still = 0; $last = $pos }"
        "}"
        "$p.Close()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
            creationflags=_CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, "powershell mediaplayer spawned"
    except Exception as exc:  # noqa: BLE001
        return False, f"powershell failed: {exc}"


def normalize_wav_header(path: str) -> str:
    """把流式 WAV 的 data/RIFF 长度改成真实值，避免播放器在结尾截断。"""
    try:
        with open(path, "rb") as fh:
            data = bytearray(fh.read())
        if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            return path
        pos = 12
        while pos + 8 <= len(data):
            chunk_id = bytes(data[pos:pos + 4])
            size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            if chunk_id == b"data":
                actual = len(data) - (pos + 8)
                if size != actual:
                    data[pos + 4:pos + 8] = struct.pack("<I", actual)
                    data[4:8] = struct.pack("<I", len(data) - 8)
                    with open(path, "wb") as fh:
                        fh.write(data)
                    _LOG.info("kira_mc: 已修正 WAV 头长度 %s -> %s", size, actual)
                return path
            if size in (0xFFFFFFFF, 0x7FFFFFFF, 0x3FFFFFED) or size > len(data):
                break
            pos += 8 + size + (size & 1)
    except Exception as exc:  # noqa: BLE001
        _LOG.debug("kira_mc: 修正 WAV 头失败 %s: %s", path, exc)
    return path


def play_audio(path: str, *, volume: int = 100, timeout: float = 180.0) -> bool:
    """后台播放一个音频文件（mp3/wav）；立刻返回是否成功开始。"""
    if not path or not os.path.isfile(path):
        _LOG.warning("kira_mc: 播放失败，文件不存在: %s", path)
        return False
    abs_path = os.path.abspath(path).replace('"', "'")
    if abs_path.lower().endswith(".wav"):
        normalize_wav_header(abs_path)

    if _IS_WINDOWS and _winmm is not None:
        stop_audio()
        alias = "kira_tts_" + uuid.uuid4().hex[:10]
        try:
            ok, detail = _start_mci(abs_path, alias, volume)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"mci exception: {exc}"
        if ok:
            return True
        _LOG.info("kira_mc: MCI 播放未成功（%s），尝试兜底", detail)
    else:
        detail = "winmm unavailable"

    lower = abs_path.lower()
    if lower.endswith(".wav"):
        ok, why = _play_wav_winsound(abs_path)
    else:
        ok, why = _play_mp3_powershell(abs_path)
    if ok:
        _LOG.info("kira_mc: 兜底播放已启动（%s）", why)
    else:
        _LOG.warning("kira_mc: 本机播放失败（mci: %s；fallback: %s）", detail, why)
    return ok


# --------------------------------------------------------------------- WAV
def is_wav(data: bytes) -> bool:
    return (
        isinstance(data, (bytes, bytearray))
        and len(data) >= 44
        and data[:4] == b"RIFF"
        and data[8:12] == b"WAVE"
    )


def wav_info(data: bytes) -> dict:
    result = {"ok": False, "channels": 0, "sample_rate": 0, "bits": 0, "seconds": 0.0}
    if not is_wav(data):
        return result
    try:
        with wave.open(io.BytesIO(bytes(data)), "rb") as handle:
            channels = handle.getnchannels()
            rate = handle.getframerate()
            width = handle.getsampwidth()
            frames = handle.getnframes()
    except Exception:  # noqa: BLE001
        return result
    result.update({
        "ok": channels > 0 and rate > 0 and width > 0,
        "channels": int(channels),
        "sample_rate": int(rate),
        "bits": int(width) * 8,
        "seconds": round(frames / float(rate), 3) if rate else 0.0,
    })
    return result


def save_bytes(path: str, data: bytes) -> str:
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(abs_path, "wb") as handle:
        handle.write(data)
    return abs_path


# --------------------------------------------------------------------- 文本
_TAG_RE = re.compile(r"</?[a-zA-Z][\w:-]*(?:\s[^<>]{0,120})?/?>")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_MD_RE = re.compile(r"[*_`#>~|]+")
_PLACEHOLDER_RE = re.compile(r"\[(?:图片|语音|视频|文件|表情|表情包|image|voice|video|file|sticker)\]", re.IGNORECASE)
_SPACES_RE = re.compile(r"[ \t\u3000]+")
_BREAKS_RE = re.compile(r"\n{3,}")
_SENTENCE_RE = re.compile(r"[^。！？!?；;…\n]*[。！？!?；;…]+|[^。！？!?；;…\n]+")
_ACTION_PAREN_RE = re.compile(r"[（(][^（）()]{0,200}[）)]")
_ACTION_BRACKET_RE = re.compile(r"【[^【】]{0,200}】")
_ACTION_SQUARE_RE = re.compile(r"\[[^\[\]]{0,200}\]")
_ACTION_STAR_RE = re.compile(r"(?<!\*)\*[^*\n]{1,120}\*(?!\*)")
_DUP_PUNCT_RE = re.compile(r"([，。！？、；：,.!?;:])\1+")


def _is_emoji(char: str) -> bool:
    code = ord(char)
    if 0x1F000 <= code <= 0x1FAFF:
        return True
    if 0x2600 <= code <= 0x27BF:
        return True
    if 0xFE00 <= code <= 0xFE0F:
        return True
    if code == 0x200D:
        return True
    return unicodedata.category(char) in ("So", "Sk")


def _is_renderable(ch: str) -> bool:
    """Minecraft 默认字体能渲染的字符（用于游戏聊天栏）。"""
    code = ord(ch)
    if ch in "\n\t ":
        return True
    if 0x21 <= code <= 0x7E:  # ASCII 可见字符
        return True
    if 0x2010 <= code <= 0x2027:  # — – ‘ ’ “ ” …
        return True
    if 0x3000 <= code <= 0x303F:  # 中文标点
        return True
    if 0x3040 <= code <= 0x30FF:  # 假名
        return True
    if 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF:  # 汉字
        return True
    if 0xF900 <= code <= 0xFAFF:  # 兼容汉字
        return True
    if 0xFF01 <= code <= 0xFF60 or 0xFFE0 <= code <= 0xFFEF:  # 全角（排除半角假名/标点）
        return True
    if ch in "°±×÷":
        return True
    return False


def clean_for_game(text: str) -> str:
    """去掉 MC 字体渲染不了的字符（颜文字/emoji/泰文/谚文等），避免聊天栏出现 ?????。"""
    if not text:
        return ""
    value = "".join(ch for ch in str(text) if _is_renderable(ch))
    value = re.sub(r"[ \t\u3000]{2,}", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    return value


def clean_for_speech(text: str, max_len: int = 200, strip_actions: bool = True) -> str:
    """把一条聊天文本收拾成适合 TTS 的纯文本。

    strip_actions=True 时去掉括号里的动作/神态描写（（…）(…)【…】[…]）与 *…*，
    这类内容只在游戏聊天栏显示，不该被念出来。
    """
    if not text:
        return ""
    value = clean_for_game(str(text))
    value = _TAG_RE.sub(" ", value)
    value = _PLACEHOLDER_RE.sub(" ", value)
    if strip_actions:
        for _ in range(3):  # 处理一层嵌套
            value = _ACTION_PAREN_RE.sub(" ", value)
        value = _ACTION_BRACKET_RE.sub(" ", value)
        value = _ACTION_SQUARE_RE.sub(" ", value)
        value = _ACTION_STAR_RE.sub(" ", value)
        value = _DUP_PUNCT_RE.sub(r"\1", value)
        value = value.strip(" ，,、；;：:")
    value = _URL_RE.sub(" ", value)
    value = "".join(" " if _is_emoji(ch) else ch for ch in value)
    value = _MD_RE.sub("", value)
    value = value.replace("&nbsp;", " ").replace("&amp;", "&")
    value = _SPACES_RE.sub(" ", value)
    value = re.sub(r" *\n *", "\n", value)
    value = _BREAKS_RE.sub("\n\n", value).strip()
    if not value:
        return ""
    if len(value) > max_len:
        cut = value[:max_len]
        for stop in ("。", "！", "？", "!", "?", "；", ";", "，", ","):
            index = cut.rfind(stop)
            if index >= max_len * 0.5:
                return cut[: index + 1].strip()
        return cut.strip()
    return value


def split_sentences(text: str, max_len: int = 60) -> list[str]:
    if not text:
        return []
    value = str(text).strip()
    if not value:
        return []
    pieces = [m.group(0).strip() for m in _SENTENCE_RE.finditer(value)]
    result: list[str] = []
    for piece in pieces:
        if not piece:
            continue
        if len(piece) <= max_len:
            result.append(piece)
            continue
        start = 0
        while start < len(piece):
            result.append(piece[start: start + max_len].strip())
            start += max_len
    return [item for item in result if item]


def wait_until_done(timeout: float = 180.0) -> None:
    """等当前 MCI 播放结束（或超时）；没有播放时立刻返回。"""
    if _winmm is None:
        return
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        with _play_lock:
            alias = _current.get("alias")
        if not alias:
            return
        time.sleep(0.15)


class SpeechBuffer:
    """把同一条回复拆出的多条消息合并成一次朗读（防抖）。"""

    def __init__(self, window: float = 1.5, max_chars: int = 120):
        self.window = max(0.0, float(window))
        self.max_chars = max(20, int(max_chars))
        self._parts: list[str] = []
        self._updated = 0.0

    @property
    def empty(self) -> bool:
        return not self._parts

    def add(self, text: str) -> bool:
        value = (text or "").strip()
        if not value:
            return False
        if self._parts and self._parts[-1] == value:
            return False
        self._parts.append(value)
        self._updated = time.monotonic()
        return True

    def ready(self, now: float | None = None) -> bool:
        if not self._parts:
            return False
        current = time.monotonic() if now is None else now
        return (current - self._updated) >= self.window

    def take(self) -> str:
        if not self._parts:
            return ""
        text = " ".join(self._parts)
        self._parts.clear()
        self._updated = 0.0
        if len(text) > self.max_chars:
            cut = text[: self.max_chars]
            for stop in ("。", "！", "？", "!", "?", "；", ";", "，", ","):
                index = cut.rfind(stop)
                if index >= self.max_chars * 0.5:
                    return cut[: index + 1].strip()
            return cut.strip()
        return text


def wav_stats(data: bytes) -> dict:
    """统计 16bit PCM WAV 的音量：峰值、RMS、时长（用于判断麦克风是不是没录到）。"""
    result = {"ok": False, "seconds": 0.0, "peak": 0, "rms": 0.0, "channels": 0, "sample_rate": 0}
    info = wav_info(data)
    if not info.get("ok"):
        return result
    result.update(channels=info["channels"], sample_rate=info["sample_rate"])
    try:
        with wave.open(io.BytesIO(bytes(data)), "rb") as handle:
            frames = handle.readframes(handle.getnframes())
            width = handle.getsampwidth()
    except Exception:  # noqa: BLE001
        return result
    if width != 2 or not frames:
        result["ok"] = True
        return result
    total = len(frames) // 2
    peak = 0
    acc = 0
    unpack = struct.unpack
    for index in range(0, total, 4096):
        chunk = frames[index * 2:(index + 4096) * 2]
        for sample in unpack("<%dh" % (len(chunk) // 2), chunk):
            value = abs(sample)
            if value > peak:
                peak = value
            acc += sample * sample
    result.update(
        ok=True,
        seconds=round(total / float(info["channels"] * info["sample_rate"]), 3),
        peak=peak,
        rms=round(math.sqrt(acc / total), 1) if total else 0.0,
    )
    return result


def amplify_wav(data: bytes, target_peak: float = 0.8, max_gain: float = 8.0) -> tuple[bytes, float]:
    """把 16bit PCM WAV 按峰值放大（最多 max_gain 倍），返回 (新 wav, 实际增益)。"""
    info = wav_info(data)
    stats = wav_stats(data)
    peak = int(stats.get("peak") or 0)
    if not info.get("ok") or peak <= 0:
        return data, 1.0
    gain = min(max_gain, (target_peak * 32767.0) / peak)
    if gain <= 1.05:
        return data, 1.0
    try:
        with wave.open(io.BytesIO(bytes(data)), "rb") as handle:
            params = handle.getparams()
            frames = handle.readframes(handle.getnframes())
        samples = struct.unpack("<%dh" % (len(frames) // 2), frames)
        boosted = []
        for sample in samples:
            value = int(sample * gain)
            boosted.append(32767 if value > 32767 else (-32768 if value < -32768 else value))
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setparams(params)
            out.writeframes(struct.pack("<%dh" % len(boosted), *boosted))
        return buffer.getvalue(), round(gain, 2)
    except Exception:  # noqa: BLE001
        return data, 1.0


__all__ = [
    "clean_for_game",
    "clean_for_speech",
    "SpeechBuffer",
    "wait_until_done",
    "amplify_wav",
    "is_wav",
    "play_audio",
    "save_bytes",
    "set_logger",
    "split_sentences",
    "stop_audio",
    "wav_stats",
    "wav_info",
]
