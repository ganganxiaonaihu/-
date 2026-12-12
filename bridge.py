"""kira_mc 通信层：本机 HTTP 桥 + 出站队列 + 游戏状态缓存。

本模块刻意不依赖 KiraAI 的 ``core.*``，可以脱离框架单独运行和单测。
游戏侧（Forge 模组）通过 ``http://127.0.0.1:<port>`` 把聊天/状态推上来，
再从这里轮询她要说的话。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from aiohttp import web

PROTOCOL_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765

logger = logging.getLogger("kira_mc.bridge")


@dataclass(slots=True)
class Outbound:
    """一条待发给游戏的话。"""

    id: int
    text: str
    style: str = "kira"
    player: str = ""
    ts: float = 0.0
    tts: bool = False
    kind: str = "say"  # "say" 显示在聊天栏；"command" 交给模组直接执行

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "style": self.style,
            "player": self.player,
            "ts": self.ts,
            "tts": self.tts,
            "kind": self.kind,
        }


@dataclass(slots=True)
class GameState:
    """模组上报的游戏运行时状态。"""

    player: str = ""
    hp: float | None = None
    food: int | None = None
    dim: str = ""
    x: float | None = None
    y: float | None = None
    z: float | None = None
    world: str = ""
    weather: str = ""
    game_time: int | None = None
    alive: bool = True
    updated_at: float = 0.0
    # 玩家正在做什么
    held: str = ""
    using_item: str = ""
    armor: int | None = None
    xp: int | None = None
    sprint: bool = False
    sneak: bool = False
    water: bool = False
    ground: bool = True
    sleep: bool = False
    ride: bool = False
    look: str = ""
    yaw: float | None = None
    pitch: float | None = None
    inventory: list[str] = field(default_factory=list)
    inventory_count: int = 0
    effects: list[str] = field(default_factory=list)
    nearby_monsters: int = 0
    nearby_entities: int = 0

    def to_dict(self) -> dict:
        return {
            "player": self.player,
            "hp": self.hp,
            "food": self.food,
            "dim": self.dim,
            "x": self.x,
            "y": self.y,
            "z": self.z,
            "world": self.world,
            "weather": self.weather,
            "game_time": self.game_time,
            "alive": self.alive,
            "updated_at": self.updated_at,
            "held": self.held,
            "using_item": self.using_item,
            "armor": self.armor,
            "xp": self.xp,
            "sprint": self.sprint,
            "sneak": self.sneak,
            "water": self.water,
            "ground": self.ground,
            "sleep": self.sleep,
            "ride": self.ride,
            "look": self.look,
            "yaw": self.yaw,
            "pitch": self.pitch,
            "inventory": list(self.inventory),
            "inventory_count": self.inventory_count,
            "effects": list(self.effects),
            "nearby_monsters": self.nearby_monsters,
            "nearby_entities": self.nearby_entities,
        }


_STATE_FIELDS = (
    "hp", "food", "dim", "x", "y", "z", "world",
    "weather", "game_time", "alive",
    "held", "using_item", "armor", "xp", "sprint", "sneak",
    "water", "ground", "sleep", "ride", "look", "yaw", "pitch",
    "inventory", "inventory_count", "effects", "nearby_monsters", "nearby_entities",
)


class BridgeState:
    """出站队列 / 游戏状态 / 去重限流。线程安全（内部一把锁）。"""

    def __init__(
        self,
        max_queue: int = 100,
        message_ttl: float = 600.0,
        dedupe_window: float = 5.0,
        min_chat_interval: float = 0.8,
    ):
        self.max_queue = max(1, int(max_queue))
        self.message_ttl = max(10.0, float(message_ttl))
        self.dedupe_window = max(0.0, float(dedupe_window))
        self.min_chat_interval = max(0.0, float(min_chat_interval))

        self._lock = threading.Lock()
        self._next_id = 1
        self._queue: list[Outbound] = []
        self._states: dict[str, GameState] = {}
        self._chat: deque = deque(maxlen=16)
        self._dedupe: dict[tuple[str, str], float] = {}
        self._last_chat: dict[str, float] = {}

        self._ingested = 0
        self._skipped = 0
        self._outbound = 0
        self._last_ingest_ts = 0.0
        self._last_poll_ts = 0.0
        self._last_seen_ts = 0.0

        # 由 BridgeServer 注入：enqueue 时唤醒长轮询
        self.notify: Callable[[], None] | None = None

    # ------------------------------------------------------------------ 状态
    def set_state(self, payload: dict) -> GameState:
        player = str(payload.get("player") or "").strip() or "default"
        now = time.time()
        with self._lock:
            state = self._states.get(player) or GameState(player=player)
            for key in _STATE_FIELDS:
                if key not in payload:
                    continue
                value = payload.get(key)
                if value is None:
                    continue
                try:
                    if key in ("hp", "x", "y", "z", "yaw", "pitch"):
                        value = float(value)
                    elif key in ("food", "game_time", "armor", "xp", "inventory_count", "nearby_monsters", "nearby_entities"):
                        value = int(value)
                    elif key == "effects":
                        value = [str(x)[:60] for x in value][:16] if isinstance(value, list) else []
                    elif key == "inventory":
                        value = [str(x)[:80] for x in value][:48] if isinstance(value, list) else []
                    elif key in ("alive", "sprint", "sneak", "water", "ground", "sleep", "ride"):
                        value = value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
                    else:
                        value = str(value)
                except (TypeError, ValueError):
                    continue
                setattr(state, key, value)
            state.updated_at = now
            self._states[player] = state
            if len(self._states) > 4:  # 只保留最近几个玩家快照
                oldest = min(self._states.values(), key=lambda s: s.updated_at)
                self._states.pop(oldest.player, None)
            self._last_seen_ts = now
            return state

    def get_state(self, player: str = "") -> GameState | None:
        player = str(player or "").strip()
        with self._lock:
            if player and player in self._states:
                return self._states[player]
            if not self._states:
                return None
            return max(self._states.values(), key=lambda s: s.updated_at)

    # ------------------------------------------------------------------ 出站
    def enqueue(
        self,
        text: str,
        *,
        style: str = "kira",
        player: str = "",
        tts: bool = False,
        kind: str = "say",
    ) -> Outbound:
        now = time.time()
        with self._lock:
            item = Outbound(
                id=self._next_id,
                text=str(text)[:2000],
                style=str(style or "kira"),
                player=str(player or ""),
                ts=now,
                tts=bool(tts),
                kind=str(kind or "say"),
            )
            self._next_id += 1
            self._queue.append(item)
            self._outbound += 1
            if len(self._queue) > self.max_queue:
                drop = len(self._queue) - self.max_queue
                del self._queue[:drop]
            notify = self.notify
        if notify is not None:
            try:
                notify()
            except Exception:  # noqa: BLE001 - 通知失败不能影响入队
                logger.debug("kira_mc: 唤醒长轮询失败", exc_info=True)
        return item

    def poll(self, since: int = 0, player: str = "") -> tuple[int, list[Outbound]]:
        now = time.time()
        player = str(player or "")
        with self._lock:
            cursor = self._next_id - 1
            self._last_poll_ts = now
            alive: list[Outbound] = []
            kept: list[Outbound] = []
            for item in self._queue:
                if now - item.ts > self.message_ttl:
                    continue
                kept.append(item)
                if item.id <= since:
                    continue
                if player and item.player and item.player != player:
                    continue
                alive.append(item)
            self._queue = kept
            self._last_seen_ts = now
        return cursor, alive

    # ------------------------------------------------------------------ 去重
    def note_ingest(self, player: str, text: str, kind: str = "chat") -> bool:
        now = time.time()
        key = (str(player or ""), str(text or ""))
        with self._lock:
            if self.dedupe_window > 0:
                if len(self._dedupe) > 512:  # 硬上限：突发刷屏也不让去重表膨胀
                    for old_key, _old_ts in sorted(
                        self._dedupe.items(), key=lambda kv: kv[1]
                    )[:256]:
                        self._dedupe.pop(old_key, None)
                for old_key, old_ts in list(self._dedupe.items()):
                    if now - old_ts > self.dedupe_window * 4:
                        self._dedupe.pop(old_key, None)
                last = self._dedupe.get(key)
                if last is not None and now - last <= self.dedupe_window:
                    self._skipped += 1
                    return False
            if kind == "chat":
                last_chat = self._last_chat.get(key[0], 0.0)
                if self.min_chat_interval > 0 and now - last_chat < self.min_chat_interval:
                    self._skipped += 1
                    return False
                self._last_chat[key[0]] = now
            self._dedupe[key] = now
            self._ingested += 1
            self._last_ingest_ts = now
            return True

    # ------------------------------------------------------------------ 聊天记录
    def record_chat(self, player: str, text: str) -> None:
        with self._lock:
            self._chat.append((str(player or ""), str(text or "")))
            if len(self._chat) > 30:
                del self._chat[:-30]

    def recent_chat(self, limit: int = 8) -> list[tuple[str, str]]:
        limit = max(0, int(limit))
        with self._lock:
            if limit <= 0:
                return []
            return list(self._chat)[-limit:]

    # ------------------------------------------------------------------ 统计
    def stats(self) -> dict:
        with self._lock:
            return {
                "protocol": PROTOCOL_VERSION,
                "ingested": self._ingested,
                "skipped": self._skipped,
                "outbound": self._outbound,
                "queue_size": len(self._queue),
                "players": sorted(self._states.keys()),
                "last_ingest_ts": self._last_ingest_ts,
                "last_poll_ts": self._last_poll_ts,
                "last_seen_ts": self._last_seen_ts,
            }


class BridgeServer:
    """给 Minecraft 模组用的本机 HTTP 服务。"""

    def __init__(
        self,
        state: BridgeState,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        token: str = "",
        on_chat: Callable[[dict], Awaitable[None]] | None = None,
        on_voice: Callable[[bytes, str], Awaitable[str]] | None = None,
        on_state: Callable[[dict], Awaitable[None]] | None = None,
        wav_check: Callable[[bytes], bool] | None = None,
        wav_info: Callable[[bytes], dict] | None = None,
        logger: logging.Logger | None = None,
    ):
        self.state = state
        self.host = host or DEFAULT_HOST
        try:
            self._port = int(port) if port is not None else DEFAULT_PORT
        except (TypeError, ValueError):
            self._port = DEFAULT_PORT
        if self._port < 0:
            self._port = DEFAULT_PORT
        self.token = str(token or "")
        self.on_chat = on_chat
        self.on_voice = on_voice
        self.on_state = on_state
        self.wav_check = wav_check
        self.wav_info = wav_info
        self.log = logger or logging.getLogger("kira_mc.bridge")

        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.running = False

    @property
    def port(self) -> int:
        return self._port

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self.running:
            return
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self.state.notify = self._notify

        app = web.Application(middlewares=[self._auth_middleware])
        app.add_routes([
            web.get("/v1/ping", self._handle_ping),
            web.get("/v1/health", self._handle_ping),
            web.post("/v1/ingest", self._handle_ingest),
            web.get("/v1/poll", self._handle_poll),
            web.post("/v1/state", self._handle_state),
            web.post("/v1/voice", self._handle_voice),
        ])
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self._port)
        await site.start()  # 端口占用等错误直接抛给调用方

        server = getattr(site, "_server", None)
        sockets = getattr(server, "sockets", None)
        if sockets:
            self._port = int(sockets[0].getsockname()[1])
        self._runner = runner
        self._site = site
        self.running = True
        self.log.info("kira_mc: bridge listening on http://%s:%s", self.host, self._port)

    async def stop(self) -> None:
        if not self.running:
            return
        self.state.notify = None
        runner, self._runner = self._runner, None
        self._site = None
        self.running = False
        if runner is not None:
            try:
                await runner.cleanup()
            except Exception:  # noqa: BLE001
                self.log.warning("kira_mc: bridge 关闭异常", exc_info=True)
        wake = self._wake
        self._wake = None
        if wake is not None:
            wake.set()

    def _notify(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ HTTP
    @web.middleware
    async def _auth_middleware(self, request: web.Request, handler):
        if not self.token or request.path in ("/v1/ping", "/v1/health"):
            return await handler(request)
        if request.headers.get("X-Kira-Token", "") != self.token:
            return web.json_response(
                {"ok": False, "err": "unauthorized"}, status=401
            )
        return await handler(request)

    async def _handle_ping(self, request: web.Request) -> web.Response:
        state = self.state.get_state("")
        return web.json_response({
            "ok": True,
            "protocol": PROTOCOL_VERSION,
            "plugin": "kira_mc",
            "running": self.running,
            "queue_size": self.state.stats()["queue_size"],
            "players": self.state.stats()["players"],
            "state": state.to_dict() if state else None,
            "token_required": bool(self.token),
        })

    async def _handle_ingest(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"ok": False, "err": "bad json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"ok": False, "err": "bad json"}, status=400)
        text = str(payload.get("text") or "").strip()
        if not text:
            return web.json_response({"ok": False, "err": "empty text"}, status=400)
        player = str(payload.get("player") or "").strip()
        kind = str(payload.get("kind") or "chat").strip() or "chat"
        payload["player"] = player
        payload["kind"] = kind
        payload["text"] = text
        payload["addressed"] = bool(payload.get("addressed", False))

        if not self.state.note_ingest(player, text, kind):
            return web.json_response({"ok": True, "skipped": True}, status=202)
        if self.on_chat is not None:
            try:
                await self.on_chat(payload)
            except Exception:  # noqa: BLE001
                self.log.exception("kira_mc: on_chat 处理异常")
        return web.json_response({"ok": True}, status=202)

    async def _handle_poll(self, request: web.Request) -> web.Response:
        try:
            since = int(request.query.get("since", "0") or 0)
        except ValueError:
            since = 0
        player = request.query.get("player", "")
        try:
            wait = int(float(request.query.get("wait", "0") or 0))
        except ValueError:
            wait = 0
        wait = max(0, min(wait, 25))

        deadline = time.monotonic() + wait
        while True:
            cursor, messages = self.state.poll(since, player)
            if messages or wait <= 0:
                return web.json_response({
                    "ok": True,
                    "cursor": cursor,
                    "messages": [item.to_dict() for item in messages],
                })
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return web.json_response({
                    "ok": True, "cursor": cursor, "messages": [],
                })
            wake = self._wake
            if wake is None:
                await asyncio.sleep(min(remaining, 0.2))
                continue
            try:
                await asyncio.wait_for(wake.wait(), timeout=min(remaining, 5.0))
            except asyncio.TimeoutError:
                pass
            finally:
                wake.clear()

    async def _handle_state(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"ok": False, "err": "bad json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"ok": False, "err": "bad json"}, status=400)
        state = self.state.set_state(payload)
        if self.on_state is not None:
            try:
                await self.on_state(payload)
            except Exception:  # noqa: BLE001
                self.log.debug("kira_mc: on_state 处理异常", exc_info=True)
        return web.json_response({"ok": True, "state": state.to_dict()})

    async def _handle_voice(self, request: web.Request) -> web.Response:
        data = await request.read()
        player = request.query.get("player", "")
        if self.wav_check is not None and not self.wav_check(data):
            return web.json_response({"ok": False, "err": "not a wav"}, status=400)
        if self.wav_info is not None:
            try:
                info = self.wav_info(data)
            except Exception:  # noqa: BLE001
                info = {"ok": False}
            if not info.get("ok"):
                return web.json_response({"ok": False, "err": "bad wav"}, status=400)
        if self.on_voice is None:
            return web.json_response({"ok": False, "err": "stt disabled"}, status=503)
        try:
            text = await self.on_voice(data, player)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("kira_mc: 语音识别失败: %s", exc)
            return web.json_response({"ok": False, "err": str(exc)}, status=500)
        return web.json_response({"ok": True, "text": text or ""})


__all__ = [
    "BridgeServer",
    "BridgeState",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "GameState",
    "Outbound",
    "PROTOCOL_VERSION",
]
