"""kira_mc 日志兜底监听：不装模组也能“听见”游戏里发生了什么。

任意 Minecraft 版本、任意启动器，只要把 ``logs/latest.log`` 的路径（支持通配符）
配进来就能用：聊天、进服/退服、死亡提示都会被解析出来。她的话能不能显示在
聊天栏仍然取决于有没有装模组；但“听见 + 语音回复”这条路完全不依赖版本。
"""

from __future__ import annotations

import asyncio
import glob
import logging
import os
import re
import time
from typing import Awaitable, Callable

logger = logging.getLogger("kira_mc.logwatch")

_COLOR_RE = re.compile(r"\u00a7[0-9a-fk-orA-FK-OR]")
_PREFIX_RE = re.compile(r"^(?:\[[^\]]{0,80}\]\s*)+:?\s*")
_CHAT_RE = re.compile(r"^<([^<>]{1,32})>\s?(.*)$")
_CHAT_TAG_RE = re.compile(r"^\[CHAT\]\s*", re.IGNORECASE)

_MAX_PENDING = 256 * 1024  # 待处理缓冲上限
_MAX_LINE = 8192  # 单行上限，超过的行视为刷屏垃圾

_SYSTEM_KEYWORDS = (
    "joined the game",
    "left the game",
    "was slain by",
    "was killed by",
    "was blown up by",
    "was shot by",
    "was fireballed by",
    "fell from a high place",
    "fell out of the world",
    "hit the ground too hard",
    "drowned",
    "blew up",
    "starved to death",
    "burnt to death",
    "burned to death",
    "withered away",
    "suffocated in a wall",
    "was struck by lightning",
    " froze to death",
    "died",
    "加入了游戏",
    "离开了游戏",
    "被",
    "死亡",
    "掉进了虚空",
    "溺水",
    "饿死",
)


def _expand(pattern: str) -> list[str]:
    raw = os.path.expandvars(os.path.expanduser(str(pattern)))
    if any(char in raw for char in "*?["):
        return sorted(glob.glob(raw))
    return [raw] if os.path.isfile(raw) else []


class ChatLogWatcher:
    """轮询 ``latest.log`` 并与新增行对话。"""

    def __init__(
        self,
        patterns: list[str],
        on_line: Callable[[dict], Awaitable[None]] | None = None,
        poll_interval: float = 1.0,
        logger: logging.Logger | None = None,
    ):
        self.patterns = [str(item) for item in (patterns or []) if str(item).strip()]
        self.on_line = on_line
        self.poll_interval = max(0.2, float(poll_interval or 1.0))
        self.log = logger or logging.getLogger("kira_mc.logwatch")

        self._task: asyncio.Task | None = None
        self._running = False
        self._path = ""
        self._pos = 0
        self._pending = b""
        self._lines = 0
        self._errors = 0
        self._last_line_ts = 0.0

    @property
    def running(self) -> bool:
        return self._running

    def status(self) -> dict:
        return {
            "running": self._running,
            "file": self._path,
            "lines": self._lines,
            "last_line_ts": self._last_line_ts,
            "errors": self._errors,
            "patterns": list(self.patterns),
        }

    async def start(self) -> None:
        if self._running or not self.patterns:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="kira_mc_logwatch")
        self.log.info("kira_mc: 日志监听已启动 (%s 个路径)", len(self.patterns))

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                self.log.debug("kira_mc: 停止日志监听异常", exc_info=True)

    # ------------------------------------------------------------------ 内部
    async def _loop(self) -> None:
        while self._running:
            try:
                events = await asyncio.to_thread(self._read_new_events)
            except Exception:  # noqa: BLE001
                self._errors += 1
                self.log.debug("kira_mc: 读取日志失败", exc_info=True)
                events = []
            if events:
                self._last_line_ts = time.time()
            for event in events:
                self._lines += 1
                try:
                    if self.on_line is not None:
                        await self.on_line(event)
                except Exception:  # noqa: BLE001
                    self.log.debug("kira_mc: 日志事件回调异常", exc_info=True)
            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                break

    def _pick_file(self) -> str:
        candidates: list[tuple[float, str]] = []
        for pattern in self.patterns:
            for path in _expand(pattern):
                try:
                    candidates.append((os.path.getmtime(path), path))
                except OSError:
                    continue
        if not candidates:
            return ""
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _read_new_events(self) -> list[dict]:
        path = self._pick_file()
        if not path:
            return []
        if path != self._path:
            self._path = path
            self._pos = 0
            self._pending = b""
            try:
                self._pos = os.path.getsize(path)
            except OSError:
                return []
            self.log.info("kira_mc: 开始监听日志 %s", path)
            return []

        try:
            size = os.path.getsize(path)
        except OSError:
            return []
        if size < self._pos:  # 日志轮转/被截断
            self._pos = 0
            self._pending = b""
        if size == self._pos:
            return []

        try:
            with open(path, "rb") as handle:
                handle.seek(self._pos)
                chunk = handle.read()
                self._pos = handle.tell()
        except OSError:
            return []

        buffer = self._pending + chunk
        *complete, self._pending = buffer.split(b"\n")
        if len(self._pending) > _MAX_PENDING:  # 单行超长时也只留尾部，别让缓冲无限长
            self._pending = self._pending[-_MAX_PENDING:]
        events: list[dict] = []
        for raw in complete:
            if len(raw) > _MAX_LINE:  # 超长行直接跳过，不解析也不留内存
                continue
            text = raw.decode("utf-8", errors="replace")
            event = self.parse_line(text)
            if event:
                events.append(event)
        return events

    # ------------------------------------------------------------------ 解析
    @staticmethod
    def parse_line(line: str) -> dict | None:
        """把一行服务端日志解析成 ``{"player","text","kind","source"}``。"""
        if not line:
            return None
        value = _COLOR_RE.sub("", line).rstrip("\r\n")
        value = _PREFIX_RE.sub("", value).strip()
        if not value:
            return None
        value = _CHAT_TAG_RE.sub("", value).strip()

        match = _CHAT_RE.match(value)
        if match:
            player = match.group(1).strip()
            text = match.group(2).strip()
            if player and text:
                return {
                    "player": player[:32],
                    "text": text[:400],
                    "kind": "chat",
                    "source": "log",
                }

        lowered = value.lower()
        for keyword in _SYSTEM_KEYWORDS:
            if keyword in lowered:
                player = value.split(" ")[0] if " " in value else ""
                return {
                    "player": player[:32],
                    "text": value[:400],
                    "kind": "system",
                    "source": "log",
                }
        return None


__all__ = ["ChatLogWatcher"]
