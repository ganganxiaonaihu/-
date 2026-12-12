"""kira_mc —— 把 Minecraft 接进 KiraAI。

三条通道：
1. Forge 模组（任意版本各自编译）→ 本机 HTTP 桥：聊天上行、她的话下行显示在聊天栏、
   按住 V 录音上行做语音识别；
2. 日志兜底（``logwatch``）：不装模组也能从 ``logs/latest.log`` 里听见聊天与死亡提示，
   适合任何 MC 版本、任何启动器；
3. 语音：朗读一律使用「模型配置」里的**全局默认** TTS，识别使用全局默认 STT。

她与游戏之间的会话由本插件自动创建的 ``minecraft`` 适配器实例（默认名 ``mc``）承载，
会话键是 ``mc:gm:<世界>``，所以人格、记忆、工具全部照常生效。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import os
import random
import tempfile
import time
import uuid
from collections import deque
from pathlib import Path

from core.adapter.capabilities import IMCapability
from core.chat.message_elements import Record, Text
from core.chat.message_utils import KiraIMMessage, KiraIMSentResult, KiraMessageEvent, MessageChain
from core.chat.session import Group, User
from core.plugin import BasePlugin, Priority, logger, on, register
from core.provider.llm_model import LLMRequest
from core.plugin.pages import PageMenu, PluginPage
from core.prompt_manager import Prompt
from core.utils.common_utils import speech_to_text, text_to_speech

from starlette.requests import Request

try:  # 正常加载：plugins.kira_mc.main（包内相对导入）
    from . import bridge, logwatch, voice
except ImportError:  # 单文件方式加载（自测/热重载工具）
    import bridge  # type: ignore
    import logwatch  # type: ignore
    import voice  # type: ignore

PLUGIN_ID = "naihu_minecraft"
ADAPTER_PLATFORM = "minecraft"
DEFAULT_ADAPTER_NAME = "mc"

DEFAULT_AUTO_PROMPT = (
    "（你在陪主人玩 Minecraft。现在可以主动跟他说一句话：结合你们刚才聊的、"
    "以及他当前在游戏里的状态，用你自己的语气，一两句就好。"
    "不要提起这条提示，也不要写旁白解释。）"
)
SECTIONS = ("section_basic", "section_chat", "section_voice", "section_sources", "section_session", "section_auto", "section_command", "section_quick")

_TAG = "[naihu-mc]"


class KiraMcPlugin(BasePlugin):
    """Minecraft ↔ KiraAI 桥。"""

    def __init__(self, ctx, cfg):
        super().__init__(ctx, cfg)
        self._state: bridge.BridgeState | None = None
        self._server: bridge.BridgeServer | None = None
        self._watcher: logwatch.ChatLogWatcher | None = None
        self._adapter_inst = None
        self._data_dir: Path | None = None
        self._speech_queue: asyncio.Queue | None = None
        self._speech_task: asyncio.Task | None = None
        self._speech_buffers: dict[str, voice.SpeechBuffer] = {}
        self._speech_flush_tasks: dict[str, asyncio.Task] = {}
        self._audio_files: deque = deque(maxlen=8)
        self._auto_task: asyncio.Task | None = None
        self._cmd_times: deque = deque(maxlen=32)
        self._log_paths: list[str] = []
        self._last_reply_ts = 0.0
        self._last_user_ts = 0.0
        self._tts_ok: bool | None = None
        self._stt_ok: bool | None = None
        self._started_at = 0.0
        self._initialized = False
        self._merge_sid = ""
        self._merge_warned = False
        self._debug_inject_at = 0.0
        self._last_game_inbound_ts = 0.0
        self._recent_events = deque(maxlen=24)
        self._last_world = ""
        self._auto_next_ts = 0.0
        self._auto_running_state = None
        self._game_turns: dict[str, float] = {}
        self._wrapped_cap = None
        self._event_cooldowns: dict[str, float] = {}
        self._last_proactive_event = 0.0
        self._model_ref = "__unset__"
        self._think_effort_applied = None
        self._summary_task: asyncio.Task | None = None
        self._summary_state: dict = {}
        self._summary_state_path: Path | None = None
        self._game_proc_cache_ts = 0.0
        self._game_proc_cache_val = False
        self._game_running_cache_ts = 0.0
        self._game_running_cache_val = False
        self._last_game_running = False
        self._last_summary_ts = 0.0

    # ------------------------------------------------------------------ 配置
    def _cfg_get(self, key, default=None):
        cfg = self.plugin_cfg if isinstance(self.plugin_cfg, dict) else {}
        for section in SECTIONS:
            block = cfg.get(section)
            if isinstance(block, dict) and block.get(key) is not None:
                return block[key]
        if cfg.get(key) is not None:
            return cfg[key]
        return default

    def _cfg_str(self, key, default=""):
        value = self._cfg_get(key, default)
        return value if isinstance(value, str) else str(value)

    def _cfg_int(self, key, default=0):
        try:
            return int(self._cfg_get(key, default))
        except (TypeError, ValueError):
            return default

    def _cfg_float(self, key, default=0.0):
        try:
            return float(self._cfg_get(key, default))
        except (TypeError, ValueError):
            return default

    def _cfg_bool(self, key, default=False):
        value = self._cfg_get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def _cfg_list(self, key, default=None):
        value = self._cfg_get(key, None)
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [item.strip() for item in value.split(",") if item.strip()]
        return list(default or [])

    @property
    def _adapter_name(self) -> str:
        return self._cfg_str("adapter_name", DEFAULT_ADAPTER_NAME) or DEFAULT_ADAPTER_NAME

    def _player_name(self) -> str:
        config = getattr(self._adapter_inst, "config", None) or {}
        name = str(config.get("player_name") or "").strip()
        return name or "Steve"

    def _bot_name(self) -> str:
        config = getattr(self._adapter_inst, "config", None) or {}
        name = str(config.get("bot_name") or "").strip()
        return name or "Kira"

    # ------------------------------------------------------------------ 生命周期
    async def initialize(self):
        self._initialized = True
        try:
            voice.set_logger(logger)
        except Exception:  # noqa: BLE001
            pass
        self._started_at = time.time()
        self._data_dir = self._plugin_data_dir()

        if not self._cfg_bool("enabled", True):
            logger.info("%s 插件已在配置中停用，跳过启动", _TAG)
            return

        max_queue = max(10, self._cfg_int("max_queue", 100))
        ttl = max(10, self._cfg_int("message_ttl", 600))
        self._state = bridge.BridgeState(max_queue=max_queue, message_ttl=ttl)

        await self._start_bridge()
        await self._ensure_adapter()
        await self._resolve_session_mode()
        self._wrap_app_delivery()
        self._probe_models()

        self._speech_queue = asyncio.Queue()
        self._speech_task = asyncio.create_task(self._speech_worker(), name="kira_mc_speech")
        self._auto_task = asyncio.create_task(self._auto_chat_loop(), name="kira_mc_auto")
        self._summary_state_path = (Path(self._data_dir) / "mc_summary_state.json") if self._data_dir else None
        try:
            if self._summary_state_path and self._summary_state_path.exists():
                self._summary_state = json.loads(self._summary_state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            self._summary_state = {}
        self._summary_task = asyncio.create_task(self._summary_loop(), name="kira_mc_summary")

        await self._start_logwatch()

        logger.info(
            "%s 已启动：bridge=http://%s:%s，adapter=%s，tts=%s，stt=%s，日志监听=%s",
            _TAG,
            self._cfg_str("host", bridge.DEFAULT_HOST),
            self._server.port if self._server else self._cfg_int("port", bridge.DEFAULT_PORT),
            self._adapter_name,
            "on" if self._tts_ok else ("off" if self._tts_ok is False else "unknown"),
            "on" if self._stt_ok else ("off" if self._stt_ok is False else "unknown"),
            "on" if (self._watcher and self._watcher.running) else "off",
        )

    async def terminate(self):
        try:
            await self._terminate_impl()
        except Exception:  # noqa: BLE001
            logger.exception("%s terminate 失败", _TAG)
            raise

    async def _terminate_impl(self):
        # 插件卸载/重载时恢复游戏模型，避免会话一直停在思考模型。
        try:
            sid = self._merge_sid or self._active_sid()
        except Exception:  # noqa: BLE001
            logger.exception("%s 计算游戏会话失败", _TAG)
            sid = self._merge_sid
        if sid:
            try:
                await self.ctx.session_mgr.update_session(sid, llm_model=None)
            except Exception:  # noqa: BLE001
                logger.debug("%s 恢复会话模型失败", _TAG, exc_info=True)
        self._restore_think_profile()
        self._think_effort_applied = None
        self._model_ref = None
        self._restore_app_delivery()
        self._initialized = False
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            try:
                await watcher.stop()
            except Exception:  # noqa: BLE001
                logger.debug("%s 停止日志监听失败", _TAG, exc_info=True)

        summary, self._summary_task = self._summary_task, None
        if summary is not None:
            summary.cancel()
            try:
                await summary
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.debug("%s 停止游戏摘要任务失败", _TAG, exc_info=True)
        auto, self._auto_task = self._auto_task, None
        if auto is not None:
            auto.cancel()
            try:
                await auto
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.debug("%s 停止主动说话任务失败", _TAG, exc_info=True)

        flush_tasks = list(self._speech_flush_tasks.values())
        self._speech_flush_tasks.clear()
        for flush in flush_tasks:
            flush.cancel()
            try:
                await flush
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.debug("%s 停止语音合并任务失败", _TAG, exc_info=True)
        self._speech_buffers.clear()

        task, self._speech_task = self._speech_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.debug("%s 停止语音任务失败", _TAG, exc_info=True)
        self._speech_queue = None
        try:
            voice.stop_audio()
        except Exception:  # noqa: BLE001
            pass

        server, self._server = self._server, None
        if server is not None:
            try:
                await server.stop()
            except Exception:  # noqa: BLE001
                logger.warning("%s 停止 bridge 失败", _TAG, exc_info=True)

        try:
            cap = self._capability()
            if cap is not None:
                cap.reply_sink = None
        except Exception:  # noqa: BLE001
            pass
        self._adapter_inst = None
        logger.info("%s 已卸载", _TAG)

    def _save_plugin_config(self, config: dict) -> bool:
        """把配置写回 data/config/plugins/kira_mc.json（插件自己维护默认值）。"""
        try:
            data_dir = Path(self._data_dir).parents[1] if self._data_dir else None
            if data_dir is None:
                return False
            target = data_dir / "config" / "plugins" / f"{PLUGIN_ID}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as fh:
                json.dump(config, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            return True
        except Exception:  # noqa: BLE001
            logger.debug("%s 保存插件配置失败", _TAG, exc_info=True)
            return False

    def _plugin_data_dir(self) -> Path:
        try:
            path = self.ctx.get_plugin_data_dir()
            if path:
                directory = Path(path)
                directory.mkdir(parents=True, exist_ok=True)
                return directory
        except Exception:  # noqa: BLE001
            logger.debug("%s 获取插件数据目录失败", _TAG, exc_info=True)
        fallback = Path(tempfile.gettempdir()) / PLUGIN_ID
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    # ------------------------------------------------------------------ bridge
    async def _start_bridge(self):
        host = self._cfg_str("host", bridge.DEFAULT_HOST) or bridge.DEFAULT_HOST
        port = self._cfg_int("port", bridge.DEFAULT_PORT)
        token = self._cfg_str("token", "")
        server = bridge.BridgeServer(
            self._state,
            host=host,
            port=port,
            token=token,
            on_chat=self._on_chat,
            on_voice=self._on_voice,
            on_state=self._on_state,
            wav_check=voice.is_wav,
            wav_info=voice.wav_info,
            logger=logger,
        )
        try:
            await server.start()
            self._server = server
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "%s bridge 启动失败（%s:%s）：%s；端口可能被占用，可在插件配置里换一个",
                _TAG, host, port, exc,
            )
            self._server = None

    # ------------------------------------------------------------------ 适配器
    async def _ensure_adapter(self):
        try:
            await self.ctx.register_adapter("adapter")
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 注册适配器平台失败（可能已注册）：%s", _TAG, exc)

        adapter = await self._wait_adapter()
        if adapter is None and self._cfg_bool("auto_create_adapter", True):
            try:
                logger.info("%s 尝试自动创建会话适配器 %s", _TAG, self._adapter_name)
                await self.ctx.adapter_mgr.create_adapter(
                    name=self._adapter_name,
                    platform=ADAPTER_PLATFORM,
                    status="active",
                    description="我的世界（kira_mc）",
                    config={
                        "player_name": "Steve",
                        "nickname": "主人",
                        "bot_name": "Kira",
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("%s 自动创建会话适配器失败：%s", _TAG, exc)
            adapter = await self._wait_adapter()

        if adapter is None:
            logger.warning(
                "%s 没有可用的 Minecraft 会话适配器（可在 WebUI「适配器」里手动创建一个 platform=minecraft、name=%s 的实例）",
                _TAG, self._adapter_name,
            )
            return

        self._adapter_inst = adapter
        try:
            cap = adapter.get_capability(IMCapability)
            cap.reply_sink = self._on_reply
            logger.info("%s 会话适配器已就绪：%s", _TAG, adapter.info.name)
        except Exception as exc:  # noqa: BLE001
            logger.error("%s 取不到 IM 能力：%s", _TAG, exc)

    async def _wait_adapter(self, timeout: float = 10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                adapter = self.ctx.adapter_mgr.get_adapter(self._adapter_name)
            except Exception:  # noqa: BLE001
                adapter = None
            if adapter is not None:
                return adapter
            await asyncio.sleep(0.1)
        return None

    def _capability(self):
        adapter = self._adapter_inst
        if adapter is None:
            return None
        try:
            return adapter.get_capability(IMCapability)
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ 会话模式
    def _session_mode(self) -> str:
        mode = self._cfg_str("session_mode", "merge").strip().lower()
        if mode == "own":
            mode = "own_auto"
        return mode if mode in ("merge", "own_auto", "own_fixed") else "merge"

    def _fixed_own_world(self) -> str:
        raw = self._cfg_str("own_session_id", "").strip()
        if not raw:
            return ""
        for prefix in (f"{self._adapter_name}:gm:", "mc:gm:", "minecraft:gm:"):
            if raw.startswith(prefix):
                return raw[len(prefix):].strip()
        # 纯世界名（不含冒号）才接受；完整会话 ID（default:dm:... 等）视为无效
        return raw if ":" not in raw else ""

    async def _resolve_session_mode(self) -> None:
        self._merge_sid = ""
        mode = self._session_mode()
        if mode == "own_fixed":
            world = self._fixed_own_world()
            if not world:
                logger.warning("%s 固定会话未配置 own_session_id，回退为按世界自动新建", _TAG)
            else:
                logger.info("%s 会话模式：固定独立会话 %s:gm:%s", _TAG, self._adapter_name, world)
                return
        if mode != "merge":
            logger.info("%s 会话模式：独立（%s:gm:<世界>，每个世界一条）", _TAG, self._adapter_name)
            return
        target = self._cfg_str("merge_into", "").strip()
        if not target:
            target = await self._discover_merge_target()
        if not target:
            logger.warning("%s 会话合并已开启，但找不到可用的目标会话，回退为独立会话", _TAG)
            return
        adapter_name = target.split(":", 1)[0]
        try:
            adapter = self.ctx.adapter_mgr.get_adapter(adapter_name)
        except Exception:  # noqa: BLE001
            adapter = None
        if adapter is None:
            logger.warning(
                "%s 合并目标 %s 的适配器 %s 不在线，回退为独立会话",
                _TAG, target, adapter_name,
            )
            return
        self._merge_sid = target
        logger.info("%s 会话合并已开启：游戏消息并入 %s（她的话镜像回游戏聊天栏）", _TAG, target)

    async def _discover_merge_target(self) -> str:
        """没配置时自动挑最近活跃的私聊会话（排除 mc / gamehub / subagent）。"""
        try:
            sessions = await self.ctx.session_mgr.get_sessions(include_content=False, kind="im")
        except Exception:  # noqa: BLE001
            logger.debug("%s 枚举会话失败", _TAG, exc_info=True)
            return ""
        excluded = {"mc", "gamehub", "subagent"}
        best_sid = ""
        best_ts = 0.0
        for session in sessions or []:
            try:
                parts = str(getattr(session, "sid", "")).split(":", 2)
                if len(parts) != 3:
                    continue
                adapter_name, session_type, _session_id = parts
                if adapter_name in excluded or session_type != "dm":
                    continue
                ts = float(
                    getattr(session, "updated_at", None)
                    or getattr(session, "timestamp", None)
                    or 0
                )
                if ts >= best_ts:
                    best_ts = ts
                    best_sid = str(session.sid)
            except Exception:  # noqa: BLE001
                continue
        return best_sid

    def _publish_merged(self, payload: dict) -> bool:
        """把一条游戏内消息写进合并会话（用目标会话自己的 adapter 与发送者身份）。"""
        sid = self._merge_sid
        if not sid:
            return False
        try:
            adapter_name, session_type, session_id = sid.split(":", 2)
        except ValueError:
            return False
        try:
            adapter = self.ctx.adapter_mgr.get_adapter(adapter_name)
        except Exception:  # noqa: BLE001
            adapter = None
        if adapter is None:
            if not self._merge_warned:
                self._merge_warned = True
                logger.warning("%s 合并会话的适配器 %s 不在线，暂时丢弃游戏消息", _TAG, adapter_name)
            return False
        try:
            cap = adapter.get_capability(IMCapability)
        except Exception:  # noqa: BLE001
            return False

        text = str(payload.get("text") or "").strip()
        if not text:
            return False
        player = str(payload.get("player") or "").strip() or self._player_name()
        kind = str(payload.get("kind") or "chat")
        world = self._world_of(str(payload.get("world") or ""))
        now = int(time.time())
        bot_name = self._bot_name()
        sender = User(session_id if session_type == "dm" else player, player)
        group = None if session_type == "dm" else Group(session_id, session_id)
        event = KiraMessageEvent(
            supported_elements=["text"],
            timestamp=now,
            adapter=adapter.info,
            message=KiraIMMessage(
                message_id="mc-" + uuid.uuid4().hex[:12],
                self_id=bot_name,
                timestamp=now,
                bot=User(bot_name, bot_name),
                sender=sender,
                group=group,
                chain=MessageChain([Text(text)]),
                is_mentioned=True,
                is_notice=False,
                extra={
                    "world": world,
                    "voice": kind == "voice",
                    "source": "kira_mc",
                    "merged_from": "minecraft",
                },
            ),
        )
        try:
            cap.publish(event)
        except Exception:  # noqa: BLE001
            logger.warning("%s 写入合并会话失败", _TAG, exc_info=True)
            return False
        return True

    def _game_active(self) -> bool:
        """最近是否有人在游戏里：模组在轮询，或日志还在冒新行。"""
        if self._state is None:
            return False
        window = max(10, self._cfg_int("mirror_window_seconds", 90))
        try:
            stats = self._state.stats()
            last = max(
                float(stats.get("last_poll_ts") or 0.0),
                float(stats.get("last_seen_ts") or 0.0),
            )
        except Exception:  # noqa: BLE001
            last = 0.0
        try:
            if self._watcher is not None:
                last = max(last, float(self._watcher.status().get("last_line_ts") or 0.0))
        except Exception:  # noqa: BLE001
            pass
        return bool(last) and (time.time() - last) <= window

    def _probe_models(self):
        try:
            self.ctx.provider_mgr.get_default_tts()
            self._tts_ok = True
        except Exception as exc:  # noqa: BLE001
            self._tts_ok = False
            logger.info("%s 全局默认 TTS 不可用：%s", _TAG, exc)
        try:
            self.ctx.provider_mgr.get_default_stt()
            self._stt_ok = True
        except Exception as exc:  # noqa: BLE001
            self._stt_ok = False
            logger.info("%s 全局默认 STT 不可用：%s", _TAG, exc)

    # ------------------------------------------------------------------ 日志兜底
    @staticmethod
    def _detect_log_paths() -> list[str]:
        """没配置日志路径时自动找：%APPDATA%、用户目录，以及各盘符下两层的 .minecraft。"""
        roots: list[Path] = []
        seen: set[str] = set()

        def add_root(path: Path) -> None:
            try:
                key = str(path).lower()
                if key in seen or not path.is_dir():
                    return
                if not (path / "logs").is_dir() and not (path / "versions").is_dir():
                    return
                seen.add(key)
                roots.append(path)
            except OSError:
                return

        appdata = os.environ.get("APPDATA")
        if appdata:
            add_root(Path(appdata) / ".minecraft")
        home = Path.home()
        add_root(home / ".minecraft")

        skip = {
            "windows", "program files", "program files (x86)", "programdata",
            "$recycle.bin", "system volume information", "perflogs", "recovery",
            "appdata", "intel", "nvidia", "amd", "temp", "tmp",
        }
        deadline = time.monotonic() + 2.0
        for letter in (C, D, E, F, G):
            root_dir = Path(letter + ":" + os.sep)
            try:
                if not root_dir.is_dir():
                    continue
                first = list(root_dir.iterdir())
            except OSError:
                continue
            for level1 in first[:80]:
                if time.monotonic() > deadline:
                    break
                try:
                    if not level1.is_dir():
                        continue
                    name = level1.name.lower()
                    if name == ".minecraft":
                        add_root(level1)
                        continue
                    if name in skip or name.startswith("."):
                        continue
                    try:
                        second = list(level1.iterdir())
                    except OSError:
                        continue
                    for level2 in second[:60]:
                        if time.monotonic() > deadline:
                            break
                        try:
                            if level2.is_dir() and level2.name.lower() == ".minecraft":
                                add_root(level2)
                        except OSError:
                            continue
                except OSError:
                    continue

        patterns: list[str] = []
        for root in roots:
            try:
                patterns.append(str(root / "logs" / "latest.log"))
                if (root / "versions").is_dir():
                    patterns.append(str(root / "versions" / "*" / "logs" / "latest.log"))
            except OSError:
                continue
        return patterns

    async def _start_logwatch(self):
        if not self._cfg_bool("log_watch_enabled", False):
            return
        patterns = self._cfg_list("log_paths", [])
        if not patterns:
            patterns = self._detect_log_paths()
            if patterns:
                logger.info("%s 未配置日志路径，已自动探测 %s 个候选", _TAG, len(patterns))
        self._log_paths = list(patterns)
        if not patterns:
            logger.info("%s 日志监听已开启但没有可用路径，跳过", _TAG)
            return
        watcher = logwatch.ChatLogWatcher(
            patterns,
            on_line=self._on_log_line,
            poll_interval=self._cfg_float("log_poll_interval", 1.0),
            logger=logger,
        )
        try:
            await watcher.start()
            self._watcher = watcher
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 日志监听启动失败：%s", _TAG, exc)

    async def _on_log_line(self, line: dict):
        text = str(line.get("text") or "").strip()
        if not text:
            return
        player = str(line.get("player") or "").strip()
        kind = str(line.get("kind") or "chat")
        if self._state is None:
            return
        if not self._state.note_ingest(player, text, kind):
            return
        await self._on_chat({
            "player": player,
            "text": text,
            "kind": kind,
            "addressed": True,
            "source": "log",
        })

    # ------------------------------------------------------------------ 入站
    async def _on_chat(self, payload: dict):
        if not self._cfg_bool("enabled", True):
            return
        text = str(payload.get("text") or "").strip()
        if not text:
            return
        self._last_user_ts = time.time()
        self._last_game_inbound_ts = time.time()
        player = str(payload.get("player") or "").strip() or self._player_name()
        kind = str(payload.get("kind") or "chat")
        addressed = bool(payload.get("addressed", False))
        world = str(payload.get("world") or "").strip()
        system = kind == "system"

        allow = [item.lower() for item in self._cfg_list("allow_players", [])]
        if allow and player.lower() not in allow:
            logger.debug("%s 忽略不在允许名单里的玩家：%s", _TAG, player)
            return

        if self._state is not None:
            self._state.record_chat(player, text)

        if system:
            # 系统消息（死亡/成就/睡觉…）只作为“现场事件”记录，不触发回复
            self._recent_events.append((time.time(), text))
            lowered = text.lower()
            if any(word in lowered for word in ("advancement", "challenge", "goal ")) or any(
                word in text for word in ("进度", "成就")
            ):
                await self._maybe_react_to_event("advancement", text, player)
            return

        if kind == "event":
            self._recent_events.append((time.time(), text))
            await self._maybe_react_to_event(str(payload.get("event") or ""), text, player)
            return
        if (not system) and (not self._cfg_bool("respond_to_all", True)) and not addressed:
            return

        if self._merge_sid:
            if self._publish_merged({
                "player": player,
                "text": text,
                "kind": kind,
                "world": world,
                "addressed": addressed,
            }):
                return
            # 合并会话暂时写不进去时，退回独立会话，至少别把消息丢了

        cap = self._capability()
        if cap is None:
            logger.warning("%s 会话适配器未就绪，丢弃来自 %s 的消息：%s", _TAG, player, text[:40])
            return
        try:
            cap.publish_inbound(
                player,
                text,
                self._world_of(world),
                is_voice=(kind == "voice"),
                addressed=True,
            )
        except Exception:  # noqa: BLE001
            logger.warning("%s 投递入站消息失败", _TAG, exc_info=True)

    def _active_sid(self) -> str:
        """当前游戏会话：合并目标或独立游戏会话。"""
        return self._merge_sid or f"{self._adapter_name}:gm:{self._world_of('')}"

    def _save_summary_state(self) -> None:
        try:
            if self._summary_state_path is not None:
                self._summary_state_path.parent.mkdir(parents=True, exist_ok=True)
                self._summary_state_path.write_text(
                    json.dumps(self._summary_state, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            logger.debug("%s 保存游戏摘要状态失败", _TAG, exc_info=True)

    @staticmethod
    def _content_text(entry) -> str:
        parts = []
        try:
            for msg in (entry or []):
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "")
                content = msg.get("content")
                if isinstance(content, list):
                    content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
                text = str(content or "").strip()
                if text:
                    text = re.sub(r"</?[a-zA-Z][\w:-]*(?:\s[^<>]{0,120})?/?>", "", text)
                    parts.append(f"[{role}] {text}")
        except Exception:
            pass
        return "\n".join(parts)

    async def _sync_game_summary(self, force: bool = False) -> None:
        """把独立游戏会话压缩成一条记忆写进主会话，不搬运原始游戏对话。"""
        if not self._cfg_bool("sync_summary_enabled", True):
            return
        target = self._cfg_str("sync_summary_into", "").strip()
        if not target:
            return
        sid = self._active_sid()
        if not sid:
            return
        try:
            session = await self.ctx.session_mgr.get_session(sid, include_content=True)
        except Exception:  # noqa: BLE001
            return
        if session is None or not isinstance(getattr(session, "content", None), list):
            return
        content = list(session.content)
        if not content:
            return
        state = self._summary_state.get(sid) or {}
        last_id = str(state.get("last_id") or "")
        try:
            last_count = int(state.get("last_count") or 0)
        except (TypeError, ValueError):
            last_count = 0
        start = 0
        if last_id:
            for i, entry in enumerate(content):
                text = json.dumps(entry, ensure_ascii=False)
                if last_id in text:
                    start = i + 1
                    break
            else:
                start = min(last_count, len(content))
        elif last_count:
            start = min(last_count, len(content))
        pending = content[start:]
        if not pending:
            return
        transcript = "\n".join(self._content_text(e) for e in pending[-40:])
        transcript = transcript[-8000:]
        if not transcript.strip():
            return
        summary = ""
        try:
            client = self.ctx.get_default_fast_llm_client()
            if client is not None:
                req = LLMRequest(messages=[
                    {"role": "system", "content": (
                        "你是记忆压缩器。把下面的 Minecraft 游戏会话压缩成 120-250 字中文记忆，"
                        "保留主人做了什么、她答应了什么、关键事件/物品/指令/地点和结果；"
                        "不要逐句复述，不要编造，不要输出提示词或分析过程，只输出记忆正文。"
                    )},
                    {"role": "user", "content": transcript},
                ])
                resp = await client.chat(req)
                summary = str(getattr(resp, "text_response", None) or "").strip()
        except Exception:  # noqa: BLE001
            logger.debug("%s 游戏摘要生成失败", _TAG, exc_info=True)
        if not summary:
            summary = "（自动摘要失败，保留最近片段）" + transcript[-500:]
        summary = "【Minecraft 游戏记忆】" + summary[:1200]
        try:
            tgt = await self.ctx.session_mgr.get_session(target, include_content=True)
            tcontent = list(getattr(tgt, "content", []) or [])
            tcontent.append([{"role": "assistant", "content": summary}])
            await self.ctx.session_mgr.update_session(target, content=tcontent)
            last_entry = pending[-1]
            entry_id = ""
            try:
                entry_id = str((last_entry[0] or {}).get("_extra", {}).get("llm_message_id") or "")
            except Exception:
                entry_id = ""
            if not entry_id:
                entry_id = hashlib.md5(json.dumps(last_entry, ensure_ascii=False).encode()).hexdigest()
            self._summary_state[sid] = {
                "last_id": entry_id, "last_count": len(content), "updated": time.time(),
            }
            self._save_summary_state()
            logger.info("%s 游戏记忆已压缩同步到 %s（%s 条）", _TAG, target, len(pending))
        except Exception:  # noqa: BLE001
            logger.warning("%s 游戏记忆写入主会话失败", _TAG, exc_info=True)

    async def _summary_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(60)
                running = self._game_running()
                interval = max(3, self._cfg_int("sync_summary_interval_minutes", 10)) * 60
                now = time.time()
                if (running and now - self._last_summary_ts >= interval) or (
                    self._last_game_running and not running
                ):
                    await self._sync_game_summary()
                    self._last_summary_ts = now
                self._last_game_running = running
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.debug("%s 游戏摘要循环异常", _TAG, exc_info=True)

    def _world_of(self, world: str) -> str:
        if self._session_mode() == "own_fixed":
            fixed = self._fixed_own_world()
            if fixed:
                return fixed
        world = str(world or "").strip()
        if world:
            return world
        state = self._state.get_state() if self._state is not None else None
        if state is not None and state.world:
            return state.world
        return "minecraft"

    async def _on_state(self, payload: dict):
        # 状态由 BridgeState 负责保存；这里只留一个挂钩方便将来扩展
        return None

    # ------------------------------------------------------------------ 语音识别
    async def _on_voice(self, wav: bytes, player: str) -> str:
        if not self._cfg_bool("stt_enabled", True):
            raise RuntimeError("语音输入已在插件配置里关闭")
        info = voice.wav_info(wav)
        if not info.get("ok"):
            raise RuntimeError("录音不是有效的 WAV")
        if int(info.get("bits") or 0) != 16:
            raise RuntimeError("需要 16bit PCM 录音")
        limit = max(3, self._cfg_int("stt_max_seconds", 30))
        if float(info.get("seconds") or 0.0) > limit:
            raise RuntimeError(f"录音超过 {limit} 秒")

        player = str(player or "").strip() or self._player_name()
        target = (self._data_dir or Path(tempfile.gettempdir())) / "inbox"
        stamp = int(time.time() * 1000)
        stats = voice.wav_stats(wav)
        logger.info(
            "%s 收到语音（%s）：%.1f 秒，峰值 %s，RMS %s",
            _TAG, player, stats.get("seconds", 0.0), stats.get("peak", 0), stats.get("rms", 0.0),
        )
        payload = wav
        gain = 1.0
        if self._cfg_bool("stt_auto_amplify", True) and stats.get("ok"):
            peak = int(stats.get("peak") or 0)
            if 0 < peak < 4000:  # 明显偏小：正常说话峰值通常上万
                payload, gain = voice.amplify_wav(wav)
                if gain > 1.0:
                    logger.info("%s 音量偏低，自动放大 %.1fx 后再识别", _TAG, gain)
        path = voice.save_bytes(str(target / f"{stamp}_{player}.wav"), payload)
        try:
            client = self.ctx.provider_mgr.get_default_stt()
            transcript = await speech_to_text(client, Record(path, mime="audio/wav"))
            transcript = (transcript or "").strip()
            if not transcript and gain > 1.0:
                original = voice.save_bytes(str(target / f"{stamp}_{player}_orig.wav"), wav)
                logger.info("%s 增益后仍为空，用原音重试一次", _TAG)
                transcript = (await speech_to_text(
                    client, Record(original, mime="audio/wav")
                ) or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 语音识别失败：%s", _TAG, exc)
            self._prune_inbox(target, keep=5)
            raise
        if not transcript:
            logger.warning(
                "%s 语音识别结果为空（峰值 %s，时长 %.1fs），可能没录到声音或麦克风太小",
                _TAG, stats.get("peak", 0), stats.get("seconds", 0.0),
            )
        self._prune_inbox(target, keep=5)
        if transcript:
            logger.info("%s 语音识别结果（%s）：%s", _TAG, player, transcript[:80])
            await self._on_chat({
                "player": player,
                "kind": "voice",
                "text": transcript,
                "addressed": True,
            })
        return transcript

    # ------------------------------------------------------------------ 出站
    async def _on_reply(self, sid: str, chain) -> None:
        text = self._chain_text(chain)
        if not text:
            return
        if self._state is None:
            return
        self._last_reply_ts = time.time()
        for segment in self._split_chat(text):
            self._state.enqueue(segment, style="kira")
        self._note_speech(text, sid)

    @staticmethod
    def _chain_text(chain) -> str:
        parts: list[str] = []
        try:
            for element in chain:
                text = getattr(element, "text", None)
                if isinstance(text, str):
                    parts.append(text)
        except Exception:  # noqa: BLE001
            return ""
        return "".join(parts).strip()

    def _split_chat(self, text: str) -> list[str]:
        limit = max(40, self._cfg_int("max_chat_chars", 180))
        segments: list[str] = []
        for line in str(text).splitlines():
            raw = line.strip()
            if not raw:
                continue
            line = voice.clean_for_game(raw).strip() if self._cfg_bool("sanitize_game_text", True) else raw
            if len(line) <= limit:
                segments.append(line)
                continue
            buffer = ""
            for sentence in voice.split_sentences(line, limit):
                if len(buffer) + len(sentence) <= limit:
                    buffer += sentence
                else:
                    if buffer:
                        segments.append(buffer)
                    buffer = sentence
            if buffer:
                segments.append(buffer)
        return segments[:8]

    # ------------------------------------------------------------------ TTS
    def _speech_window(self) -> float:
        """兜底合并窗口：正常按“一轮结束”冲刷；<=0 表示逐条朗读。"""
        value = self._cfg_float("tts_merge_window", 6.0)
        if value <= 0:
            return 0.0
        return max(4.0, value)

    def _speech_sid(self) -> str:
        """没有明确会话时（工具/测试），按合并会话或游戏会话记账。"""
        return self._merge_sid or f"{self._adapter_name}:gm:{self._world_of('')}"

    def _buffer_for(self, sid: str) -> voice.SpeechBuffer:
        max_chars = max(20, self._cfg_int("tts_max_chars", 120))
        buffer = self._speech_buffers.get(sid)
        if buffer is None or buffer.max_chars != max_chars:
            leftover = buffer.take() if buffer is not None else ""
            buffer = voice.SpeechBuffer(window=0.0, max_chars=max_chars)
            if leftover:
                buffer.add(leftover)
            self._speech_buffers[sid] = buffer
        return buffer

    def _enqueue_speech(self, text: str) -> None:
        """把合并好的整段文本放进播放队列。"""
        queue = self._speech_queue
        if queue is None or not text:
            return
        try:
            while queue.qsize() >= 2:
                queue.get_nowait()
            queue.put_nowait(text)
        except Exception:  # noqa: BLE001
            logger.debug("%s 语音入队失败", _TAG, exc_info=True)

    def _note_speech(self, text: str, sid: str | None = None) -> None:
        """把一段回复记进该会话的朗读缓冲。

        一条回复常被拆成多条消息（核心每条之间还隔 1.5~3.5 秒），所以不在这里立刻合成：
        等这一轮结束（ON_FINAL_RESULT）再一次性朗读；兜底窗口到期也会强行冲刷。
        """
        if not self._cfg_bool("tts_enabled", True) or self._speech_queue is None:
            return
        cleaned = voice.clean_for_speech(
            text,
            self._cfg_int("tts_max_chars", 120),
            strip_actions=self._cfg_bool("tts_strip_actions", True),
        )
        if not cleaned:
            return
        window = self._speech_window()
        if window <= 0:
            self._enqueue_speech(cleaned)
            return
        key = str(sid or self._speech_sid())
        buffer = self._buffer_for(key)
        if not buffer.add(cleaned):
            return

        task = self._speech_flush_tasks.get(key)
        if task is not None and not task.done():
            task.cancel()
        self._speech_flush_tasks[key] = asyncio.create_task(
            self._flush_speech_later(key), name="kira_mc_speech_flush"
        )

    async def _flush_speech_later(self, sid: str) -> None:
        try:
            await asyncio.sleep(self._speech_window())
            self._flush_speech(sid)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("%s 语音兜底合并失败", _TAG, exc_info=True)

    def _flush_speech(self, sid: str) -> None:
        buffer = self._speech_buffers.pop(sid, None)
        if buffer is None:
            return
        text = buffer.take()
        if not text:
            return
        task = self._speech_flush_tasks.pop(sid, None)
        if task is not None and not task.done():
            task.cancel()
        self._enqueue_speech(text)

    async def _speech_worker(self) -> None:
        queue = self._speech_queue
        if queue is None:
            return
        while True:
            text = await queue.get()
            try:
                await self._say_aloud(text)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.warning("%s 朗读失败", _TAG, exc_info=True)
            finally:
                queue.task_done()

    async def _say_aloud(self, text: str) -> None:
        if not self._cfg_bool("tts_enabled", True):
            return
        if self._cfg_bool("tts_only_in_game", True) and not self._game_running():
            logger.debug("%s 游戏不在线，跳过本机朗读", _TAG)
            return
        try:
            client = self.ctx.provider_mgr.get_default_tts()
        except Exception as exc:  # noqa: BLE001
            logger.info("%s 全局默认 TTS 不可用：%s", _TAG, exc)
            return
        try:
            record = await text_to_speech(client, text)
        except Exception:  # noqa: BLE001
            logger.warning("%s TTS 合成失败", _TAG, exc_info=True)
            return
        if record is None:
            return
        try:
            path = await record.to_path()
        except Exception:  # noqa: BLE001
            logger.warning("%s TTS 结果落盘失败", _TAG, exc_info=True)
            return
        if path:
            self._track_audio(path)
        if path and self._cfg_bool("tts_play_local", True):
            played = voice.play_audio(path, volume=self._cfg_int("tts_volume", 100))
            logger.info("%s 语音播放%s：%s", _TAG, "已开始" if played else "失败", path)
            if played:
                # 等这段放完再处理下一条，避免叠音/互相截断
                await asyncio.to_thread(voice.wait_until_done, 180.0)

    def _track_audio(self, path: str) -> None:
        """只留最近 8 个自己播放过的音频，被挤出去的立刻删盘。"""
        try:
            if self._audio_files.maxlen and len(self._audio_files) >= self._audio_files.maxlen:
                old = self._audio_files.popleft()
                try:
                    Path(old).unlink()
                except OSError:
                    pass
            self._audio_files.append(str(path))
        except Exception:  # noqa: BLE001
            logger.debug("%s 记录音频文件失败", _TAG, exc_info=True)

    @staticmethod
    def _prune_inbox(folder: Path, keep: int = 10) -> None:
        """录音原件只留最近 keep 个，避免 inbox 无限长。"""
        try:
            files = [item for item in folder.glob("*.wav") if item.is_file()]
            if len(files) <= keep:
                return
            files.sort(key=lambda item: item.stat().st_mtime)
            for item in files[: len(files) - keep]:
                try:
                    item.unlink()
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 提示词注入
    @on.llm_request(priority=Priority.LOW)
    async def inject_game_state(self, event, req, tag_set, *_):
        try:
            if self._state is None:
                return
            session = getattr(event, "session", None)
            if session is None:
                return
            sid = str(getattr(session, "sid", "") or "")
            own_session = sid.startswith(f"{self._adapter_name}:")
            merged_session = bool(self._merge_sid) and sid == self._merge_sid
            if not (own_session or merged_session):
                return
            if merged_session and not self._game_running():
                return
            lines: list[str] = []
            state = self._state.get_state()
            if state is not None:
                details = []
                if state.hp is not None:
                    details.append(f"生命 {state.hp:g}/20")
                if state.food is not None:
                    details.append(f"饱食度 {state.food}")
                if state.dim:
                    details.append(f"维度 {state.dim}")
                if state.x is not None and state.y is not None and state.z is not None:
                    details.append(f"坐标 {state.x:.0f},{state.y:.0f},{state.z:.0f}")
                if state.weather:
                    details.append(f"天气 {state.weather}")
                if state.game_time is not None:
                    hour = int(state.game_time) % 24000
                    if hour < 12000:
                        period = "白天"
                    elif hour < 13000:
                        period = "黄昏"
                    elif hour < 23000:
                        period = "夜晚"
                    else:
                        period = "清晨"
                    details.append(f"游戏内时间 {period}")
                if not state.alive:
                    details.append("状态 已死亡/等待重生")
                if getattr(state, "xp", None) is not None:
                    details.append(f"经验等级 {state.xp}")
                inv = getattr(state, "inventory", None) or []
                if inv:
                    shown = "，".join(str(x) for x in inv[:12])
                    more = f" 等 {len(inv)} 格" if len(inv) > 12 else ""
                    details.append(f"背包：{shown}{more}")
                effects = getattr(state, "effects", None) or []
                if effects:
                    details.append("效果：" + "，".join(effects[:8]))
                try:
                    monsters = int(getattr(state, "nearby_monsters", 0) or 0)
                    entities = int(getattr(state, "nearby_entities", 0) or 0)
                    if monsters or entities:
                        details.append(f"附近：怪物 {monsters}，生物 {entities}")
                except (TypeError, ValueError):
                    pass
                if details:
                    lines.append(
                        "你现在就在主人身边、和他一起玩 Minecraft（不是旁观）："
                        + "，".join(details)
                    )
            if state is not None:
                world = str(getattr(state, "world", "") or getattr(state, "dim", "") or "")
                if world and world != self._last_world:
                    switched = bool(self._last_world)
                    self._last_world = world
                    self._recent_events.clear()
                    if switched:
                        lines.append("主人刚切换到新世界/存档：" + world)
                age = time.time() - float(getattr(state, "updated_at", 0) or 0)
                if age > 60:
                    lines.append(f"（游戏状态是 {int(age)} 秒前的，可能已经变了）")
                activity = self._describe_activity(state)
                if activity:
                    lines.append("主人现在正在：" + activity)
            event_limit = max(1, min(24, self._cfg_int("game_event_lines", 12)))
            events = list(self._recent_events)[-event_limit:]
            if events:
                lines.append(
                    "最近发生："
                    + "；".join(
                        f"{time.strftime('%H:%M', time.localtime(ts))} {str(text)[:140]}"
                        for ts, text in events
                    )
                )
            chat_limit = max(1, min(12, self._cfg_int("recent_chat_lines", 10)))
            recent = self._state.recent_chat(chat_limit)
            if recent:
                lines.append(
                    "最近的游戏内聊天："
                    + "；".join(f"{str(who)[:16]}: {str(what)[:80]}" for who, what in recent)
                )
            if not lines:
                return
            game_turn = self._batch_from_game(event) and self._game_running()
            if game_turn:
                self._game_turns[sid] = time.time() + 180.0
            recent_game = bool(self._last_game_inbound_ts) and (time.time() - self._last_game_inbound_ts) < 180
            if self._cmd_enabled():
                lines.append(
                    "需要改时间/天气/给物品/传送/加效果时，直接调用 mc_run_command 执行，"
                    "不要只口头答应或说做不到。"
                )
            if game_turn or recent_game:
                lines.append(
                    "主人现在就在游戏里，这一轮把注意力放在他和游戏上：直接回应他说的事、顺着游戏里的情况聊。"
                    "你自己原本的日程（吃饭、睡觉、看书、吃点心等）先放一边，等他不玩了再去；"
                    "不要用“我正在忙别的/等我忙完”把他晾着。"
                )
            content = "【Minecraft 现场】" + " ".join(lines) + "（回复会直接显示在游戏聊天栏）"
            max_chars = max(1200, self._cfg_int("game_context_max_chars", 8000))
            if len(content) > max_chars:
                content = content[:max_chars] + "…（游戏信息过长已截断）"
            system_prompt = getattr(req, "system_prompt", None)
            if not self._debug_inject_at or time.time() - self._debug_inject_at > 20:
                self._debug_inject_at = time.time()
                logger.info("%s 注入游戏上下文（%s）：%s", _TAG, sid, content[:160])
            if isinstance(system_prompt, list):
                system_prompt.append(Prompt(
                    content=content, name="mc_state", source="system", persist=False,
                ))
        except Exception:  # noqa: BLE001
            logger.debug("%s 注入游戏状态失败", _TAG, exc_info=True)

    _EVENT_COOLDOWNS = {
        "ore_near": 300.0,
        "rare_item": 300.0,
        "fish": 300.0,
        "advancement": 300.0,
        "creeper": 120.0,
        "afk": 600.0,
        "sunrise": 1800.0,
        "thunder": 900.0,
        "nether": 600.0,
        "end": 600.0,
        "dimension": 600.0,
        "village": 1800.0,
        "monsters": 180.0,
        "low_hp": 300.0,
        "hurt": 120.0,
        "death": 180.0,
        "night": 1800.0,
        "tool_low": 600.0,
        "levelup": 300.0,
        "spawner": 1800.0,
        "enderman": 300.0,
        "rain": 900.0,
        "lava_near": 180.0,
        "chest_near": 900.0,
        "items_near": 300.0,
        "pet_near": 600.0,
        "hunger": 600.0,
    }

    def _is_game_reply(self, adapter_name: str, target_id) -> bool:
        """这条发送是否属于某个“游戏中”的会话（只拦这一条）。"""
        now = time.time()
        target = str(target_id)
        for sid, expire in list(self._game_turns.items()):
            if expire < now:
                self._game_turns.pop(sid, None)
                continue
            parts = sid.split(":", 2)
            if len(parts) != 3:
                continue
            if parts[0] == adapter_name and str(parts[2]) == target:
                return True
        return False

    def _mod_connected(self) -> bool:
        """模组 60 秒内还轮询过 = 游戏确实开着（比 120 秒宽限更准）。"""
        state = self._state
        if state is None:
            return False
        try:
            return (time.time() - float(state.stats().get("last_poll_ts", 0) or 0)) < max(3, self._cfg_int("mod_connected_seconds", 15))
        except Exception:  # noqa: BLE001
            return False

    def _think_backup_path(self):
        try:
            base = self.ctx.get_plugin_data_dir()
        except Exception:
            base = None
        if base is None:
            return None
        return base / "think_model_backup.json"

    def _read_think_backup(self):
        path = self._think_backup_path()
        if path is None or not path.exists():
            return None
        try:
            import json as _json
            return _json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _write_think_backup(self, data):
        path = self._think_backup_path()
        if path is None:
            return
        try:
            import json as _json
            if data is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            logger.debug("%s 保存思考模型备份失败", _TAG, exc_info=True)

    def _apply_think_profile(self, ref: str, effort: str) -> bool:
        """把所选模型临时改成指定思考档位，并记录原始配置用于恢复。"""
        try:
            pid, mid = ref.split(":", 1)
        except ValueError:
            return False
        providers = self.ctx.config.get("providers", {}) or {}
        entry = ((providers.get(pid) or {}).get("model_config") or {}).get("llm", {}).get(mid)
        if not isinstance(entry, dict):
            logger.warning("%s 找不到思考模型配置：%s", _TAG, ref)
            return False
        current = entry.get("config") or {}
        backup = self._read_think_backup()
        if backup is None:
            self._write_think_backup({"ref": ref, "config": current})
        import copy as _copy
        cfg = _copy.deepcopy(current)
        advanced = cfg.get("section_advanced")
        if not isinstance(advanced, dict):
            advanced = {}
        extra = advanced.get("extra_body")
        if not isinstance(extra, dict):
            extra = {}
        effort = (effort or "high").strip().lower()
        if effort in ("", "none", "off", "disabled", "0"):
            extra["thinking"] = {"type": "disabled"}
            extra.pop("reasoning_effort", None)
        else:
            extra["thinking"] = {"type": "enabled"}
            extra["reasoning_effort"] = effort
        advanced["extra_body"] = extra
        cfg["section_advanced"] = advanced
        ok = self.ctx.provider_mgr.update_model(pid, "llm", mid, config=cfg)
        if ok:
            logger.info("%s 思考模型 %s 档位已设为 %s", _TAG, ref, effort or "none")
        return bool(ok)

    def _restore_think_profile(self) -> None:
        backup = self._read_think_backup()
        if not backup:
            return
        try:
            ref = str(backup.get("ref") or "")
            pid, mid = ref.split(":", 1)
            cfg = backup.get("config") or {}
            if self.ctx.provider_mgr.update_model(pid, "llm", mid, config=cfg):
                logger.info("%s 思考模型配置已恢复", _TAG)
        except Exception:
            logger.warning("%s 恢复思考模型配置失败", _TAG, exc_info=True)
        self._write_think_backup(None)

    async def _sync_game_model(self) -> None:
        """MC 打开时切到所选模型并套用思考档位；关闭后恢复默认与原始配置。"""
        sid = self._active_sid()
        if not sid:
            return
        enabled = self._cfg_bool("mc_think_enabled", True)
        ref = self._cfg_str("mc_think_model", "").strip() if enabled else ""
        effort = self._cfg_str("mc_think_effort", "high").strip().lower()
        running = self._game_running()
        want = ref if (running and ref) else None
        if want:
            if self._model_ref == want and self._think_effort_applied == effort:
                return
            if self._model_ref != want or self._think_effort_applied != effort:
                self._restore_think_profile()
                if not self._apply_think_profile(want, effort):
                    return
                self._think_effort_applied = effort
            try:
                await self.ctx.session_mgr.update_session(sid, llm_model=want)
                self._model_ref = want
                logger.info("%s 会话模型已切换：%s（思考 %s）", _TAG, want, effort)
            except Exception:  # noqa: BLE001
                logger.warning("%s 切换会话模型失败", _TAG, exc_info=True)
            return
        # 关闭游戏或禁用：清空会话覆盖并恢复原始模型配置
        self._restore_think_profile()
        self._think_effort_applied = None
        if self._model_ref not in ("__unset__", None):
            try:
                await self.ctx.session_mgr.update_session(sid, llm_model=None)
                logger.info("%s 会话模型已恢复：默认", _TAG)
            except Exception:  # noqa: BLE001
                logger.warning("%s 恢复会话模型失败", _TAG, exc_info=True)
        self._model_ref = None

    def _minecraft_process_running(self) -> bool:
        """通过进程命令行确认 Minecraft 客户端是否真的开着（10 秒缓存，避免反复扫进程）。"""
        now = time.time()
        ttl = max(3, self._cfg_int("game_process_cache_seconds", 10))
        if now - self._game_proc_cache_ts < ttl:
            return self._game_proc_cache_val
        result = False
        try:
            import psutil
            for proc in psutil.process_iter(["name", "cmdline"]):
                name = str(proc.info.get("name") or "").lower()
                if name not in ("javaw.exe", "java.exe"):
                    continue
                cmd = " ".join(proc.info.get("cmdline") or []).lower()
                if any(k in cmd for k in ("minecraft", ".minecraft", "net.minecraft", "neoforge", "forge", "fabric")):
                    result = True
                    break
        except Exception:
            result = False
        self._game_proc_cache_ts = now
        self._game_proc_cache_val = result
        return result

    def _game_running(self) -> bool:
        """精确判断游戏是否开着：模组轮询 > MC 进程 > 短窗口日志（2 秒缓存）。"""
        now = time.time()
        if now - self._game_running_cache_ts < 2.0:
            return self._game_running_cache_val
        if self._mod_connected():
            self._game_running_cache_ts = now
            self._game_running_cache_val = True
            return True
        if self._minecraft_process_running():
            self._game_running_cache_ts = now
            self._game_running_cache_val = True
            return True
        try:
            if self._watcher is not None:
                last_line = float(self._watcher.status().get("last_line_ts") or 0.0)
                window = max(5, self._cfg_int("game_running_window_seconds", 20))
                if last_line and (time.time() - last_line) <= window:
                    self._game_running_cache_ts = now
                    self._game_running_cache_val = True
                    return True
        except Exception:
            pass
        self._game_running_cache_ts = now
        self._game_running_cache_val = False
        return False

    def _wrap_app_delivery(self) -> None:
        """游戏进行中拦截发往 App 的回复（内存/历史仍照常记录）。"""
        try:
            adapter_name = (self._merge_sid or "").split(":", 1)[0] or "default"
            adapter = self.ctx.adapter_mgr.get_adapter(adapter_name)
            if adapter is None:
                return
            cap = adapter.get_capability(IMCapability)
            if getattr(cap, "_kira_mc_wrapped", False):
                self._wrapped_cap = cap
                return
            orig_direct = cap.send_direct_message
            orig_group = cap.send_group_message
            adapter_name = str(getattr(adapter.info, "name", "") or "")

            async def send_direct(user_id, message):
                if self._game_running() and self._is_game_reply(adapter_name, user_id):
                    logger.info("%s 游戏回合：拦截一条发往 App 的回复（会话 %s）", _TAG, user_id)
                    return KiraIMSentResult()
                return await orig_direct(user_id, message)

            async def send_group(group_id, message):
                if self._game_running() and self._is_game_reply(adapter_name, group_id):
                    logger.info("%s 游戏回合：拦截一条发往 App 的回复（群 %s）", _TAG, group_id)
                    return KiraIMSentResult()
                return await orig_group(group_id, message)

            cap.send_direct_message = send_direct
            cap.send_group_message = send_group
            cap._kira_mc_wrapped = True
            cap._kira_mc_orig = (orig_direct, orig_group)
            self._wrapped_cap = cap
            logger.info("%s 已启用「游戏期间不推 App」拦截器（%s）", _TAG, adapter_name)
        except Exception:  # noqa: BLE001
            logger.debug("%s 挂载 App 拦截器失败", _TAG, exc_info=True)

    def _restore_app_delivery(self) -> None:
        cap = self._wrapped_cap
        self._wrapped_cap = None
        if cap is None:
            return
        try:
            orig = getattr(cap, "_kira_mc_orig", None)
            if orig:
                cap.send_direct_message, cap.send_group_message = orig
            for attr in ("_kira_mc_wrapped", "_kira_mc_orig"):
                if hasattr(cap, attr):
                    delattr(cap, attr)
        except Exception:  # noqa: BLE001
            logger.debug("%s 恢复 App 发送失败", _TAG, exc_info=True)

    async def _maybe_react_to_event(self, event_type: str, text: str, player: str = "") -> None:
        """游戏事件（村庄/钻石/被围/血少）→ 她主动说一句。"""
        if not self._cfg_bool("companion_events", True):
            return
        if not text or not self._game_running():
            return
        now = time.time()
        cooldown = self._EVENT_COOLDOWNS.get(event_type, 300.0)
        if now - self._event_cooldowns.get(event_type, 0.0) < cooldown:
            return
        if now - self._last_proactive_event < 60.0:
            return
        sid = self._active_sid()
        if not sid:
            return
        prompt = (
            f"（你注意到主人游戏里发生了：{text}。你现在正陪他玩，"
            "用你自己的语气自然地跟他说一句，别像系统播报，也不要提这条提示。）"
        )
        try:
            await self._publish_auto_notice(sid, prompt)
            self._event_cooldowns[event_type] = now
            self._last_proactive_event = now
            logger.info("%s 主动互动（%s）：%s", _TAG, event_type, text[:60])
        except Exception:  # noqa: BLE001
            logger.debug("%s 主动互动失败", _TAG, exc_info=True)

    @staticmethod
    def _describe_activity(state) -> str:
        """把模组上报的状态拼成“玩家正在做什么”。"""
        parts: list[str] = []
        held = getattr(state, "held", "") or ""
        if held:
            parts.append("手持" + held)
        look = getattr(state, "look", "") or ""
        if look:
            parts.append("准星对着" + look)
        if getattr(state, "sleep", False):
            parts.append("躺在床上睡觉")
        if getattr(state, "ride", False):
            parts.append("骑着载具")
        if getattr(state, "water", False):
            parts.append("在水里")
        elif not getattr(state, "ground", True):
            parts.append("在空中")
        if getattr(state, "sprint", False):
            parts.append("在奔跑")
        elif getattr(state, "sneak", False):
            parts.append("在潜行")
        using = getattr(state, "using_item", "") or ""
        if using:
            parts.append("正在使用" + using)
        armor = getattr(state, "armor", None)
        if armor:
            parts.append(f"护甲 {armor}")
        return "，".join(parts)

    @staticmethod
    def _batch_from_game(event) -> bool:
        """这一轮是不是由游戏消息触发的（#、语音、日志兜底）。

        合并会话里手机和游戏共用一条会话，只有游戏触发的回合才应该镜像回游戏/朗读。
        游戏入站消息在 KiraIMMessage.extra 里带有 source=kira_mc / merged_from=minecraft。
        """
        messages = getattr(event, "messages", None) or ()
        try:
            for message in messages:
                extra = getattr(message, "extra", None) or {}
                if not isinstance(extra, dict):
                    continue
                if extra.get("source") in ("kira_mc", "kira_mc_auto"):
                    return True
                if extra.get("merged_from") in ("minecraft", "minecraft_auto"):
                    return True
        except Exception:  # noqa: BLE001
            pass
        single = getattr(event, "message", None)
        extra = getattr(single, "extra", None) if single is not None else None
        if isinstance(extra, dict):
            if extra.get("source") in ("kira_mc", "kira_mc_auto"):
                return True
            if extra.get("merged_from") in ("minecraft", "minecraft_auto"):
                return True
        return False

    # ------------------------------------------------------------------ 合并模式回传
    @on.message_sent(priority=Priority.LOW)
    async def mirror_reply_to_game(self, event, chain, result, *_):
        """合并会话模式下，把她发到统一线的话镜像到游戏聊天栏并朗读。

        只有“最近真的在游戏里”才投递（避免把 App/WebUI 的回复也刷进游戏队列）。
        """
        try:
            if not self._merge_sid or self._state is None:
                return
            if not self._cfg_bool("mirror_reply_to_game", True):
                return
            session = getattr(event, "session", None)
            sid = str(getattr(session, "sid", "") or "")
            if sid != self._merge_sid:
                return
            if not self._game_running():
                return
            if self._cfg_bool("mirror_game_turns_only", True) and not self._batch_from_game(event):
                return
            text = self._chain_text(chain)
            if not text:
                return
            self._last_reply_ts = time.time()
            for segment in self._split_chat(text):
                self._state.enqueue(segment, style="kira")
            self._note_speech(text, sid)
        except Exception:  # noqa: BLE001
            logger.debug("%s 镜像回复到游戏失败", _TAG, exc_info=True)

    # ------------------------------------------------------------------ 一轮结束：朗读
    @on.final_result(priority=Priority.LOW)
    async def flush_speech_on_turn_end(self, event, final_result, *_):
        """这一轮消息全部发完后，把本轮攒下的文本一次性朗读。"""
        try:
            session = getattr(event, "session", None)
            sid = str(getattr(session, "sid", "") or "")
            if not sid:
                return
            self._game_turns.pop(sid, None)
            if sid in self._speech_buffers:
                self._flush_speech(sid)
        except Exception:  # noqa: BLE001
            logger.debug("%s 轮末朗读失败", _TAG, exc_info=True)

    # ------------------------------------------------------------------ 工具
    @register.tool(
        name="mc_game_state",
        description=(
            "查看主人在 Minecraft 里的当前状态（生命、饱食度、维度、坐标、天气、是否存活）"
            "以及最近几条游戏内聊天。主人聊到游戏里的事、或你想知道他那边的情况时调用。"
        ),
        params={
            "type": "object",
            "properties": {
                "player": {"type": "string", "description": "可选：玩家名，留空则取最近上报状态"}
            },
            "additionalProperties": False,
        },
    )
    async def tool_game_state(self, event, player: str = "", **kwargs):
        state = self._state.get_state(player) if self._state is not None else None
        payload = {
            "ok": True,
            "connected": bool(state and (time.time() - state.updated_at) < 30),
            "state": state.to_dict() if state else None,
            "recent_chat": [[who, what] for who, what in (self._state.recent_chat(12) if self._state else [])],
            "recent_events": [
                [int(ts), str(text)[:200]] for ts, text in list(self._recent_events)[-12:]
            ],
        }
        return json.dumps(payload, ensure_ascii=False)

    @register.tool(
        name="mc_say",
        description=(
            "主动往主人的 Minecraft 聊天栏发一句话（会同时用 TTS 念出来）。"
            "当你想在游戏里主动找他、或他让你在游戏里说点什么时调用。"
        ),
        params={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要说的话，一两句，别太长"}
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    )
    async def tool_say(self, event, text: str = "", **kwargs):
        text = str(text or "").strip()
        if not text:
            return json.dumps({"ok": False, "error": "empty text"}, ensure_ascii=False)
        if self._state is None:
            return json.dumps({"ok": False, "error": "bridge not ready"}, ensure_ascii=False)
        segments = self._split_chat(text)
        for segment in segments:
            self._state.enqueue(segment, style="kira")
        self._note_speech(text, self._speech_sid())
        return json.dumps({"ok": True, "queued": len(segments)}, ensure_ascii=False)

    # ------------------------------------------------------------------ 定时主动说话
    async def _auto_chat_loop(self) -> None:
        """每 5 秒检查一次：到点就主动说一句，被跳过时短时间重试。

        不再一次性 sleep 整个间隔——这样改配置立即生效，也不会因为重载插件而“消失很久”。
        """
        while True:
            try:
                await asyncio.sleep(5)
                await self._sync_game_model()
                running = self._game_running()
                if running != self._auto_running_state:
                    self._auto_running_state = running
                    self._auto_next_ts = 0
                if running:
                    interval = max(10, self._cfg_int("auto_chat_in_game_interval_seconds", 60))
                    chance = 100.0
                else:
                    omin = max(60, self._cfg_int("auto_chat_out_game_min_seconds", 3600))
                    omax = max(omin, self._cfg_int("auto_chat_out_game_max_seconds", 7200))
                    interval = random.uniform(omin, omax)
                    chance = max(0, min(100, self._cfg_int("auto_chat_out_game_chance_percent", 50)))
                jitter = max(0, min(90, self._cfg_int("auto_chat_jitter_percent", 20)))
                now = time.time()
                if self._auto_next_ts <= 0:
                    factor = random.uniform(1.0 - jitter / 100.0, 1.0 + jitter / 100.0)
                    self._auto_next_ts = now + max(5.0, interval * factor)
                    continue
                if now < self._auto_next_ts:
                    continue
                if not self._cfg_bool("auto_chat_enabled", True):
                    self._auto_next_ts = now + 30
                    continue
                outcome = await self._auto_chat_once(int(interval), chance)
                now = time.time()
                if outcome == "fired":
                    factor = random.uniform(1.0 - jitter / 100.0, 1.0 + jitter / 100.0)
                    self._auto_next_ts = now + max(5.0, interval * factor)
                elif outcome == "skipped":
                    self._auto_next_ts = 0  # 下一轮重新抽 1-2 小时
                elif outcome == "recent":
                    self._auto_next_ts = now + max(30.0, min(90.0, interval * 0.3))
                else:
                    self._auto_next_ts = now + 30
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.debug("%s 主动说话循环异常", _TAG, exc_info=True)
                await asyncio.sleep(30)

    async def _publish_auto_notice(self, sid: str, text: str) -> None:
        """发布主动说话触发事件（带 source=kira_mc_auto 标记，便于镜像回游戏）。"""
        try:
            target = await self.ctx.session_mgr.resolve_session(sid)
        except Exception:  # noqa: BLE001
            return
        adapter = self.ctx.adapter_mgr.get_adapter(target.adapter_name)
        if adapter is None:
            return
        cap = None
        try:
            cap = adapter.get_capability(IMCapability)
        except Exception:  # noqa: BLE001
            cap = None
        now = int(time.time())
        event = KiraMessageEvent(
            supported_elements=["text"],
            timestamp=now,
            adapter=adapter.info,
            message=KiraIMMessage(
                message_id="mc-auto-" + uuid.uuid4().hex[:10],
                self_id=self._bot_name(),
                timestamp=now,
                bot=User(self._bot_name(), self._bot_name()),
                sender=User(
                    target.session_id if target.session_type == "dm" else "system",
                    "system",
                ),
                group=Group(target.session_id) if target.session_type == "gm" else None,
                chain=MessageChain([Text(text)]),
                is_notice=True,
                is_mentioned=True,
                extra={"source": "kira_mc_auto", "merged_from": "minecraft_auto"},
            ),
        )
        if cap is not None:
            cap.publish(event)

    async def _auto_chat_once(self, interval: int, chance: float = 100.0) -> str:
        if not self._cfg_bool("auto_chat_enabled", True):
            return "disabled"
        if self._cfg_bool("auto_chat_only_in_game", True) and not self._game_running():
            return "inactive"
        hour = time.localtime().tm_hour
        quiet_start = self._cfg_int("auto_chat_quiet_start_hour", 23)
        quiet_end = self._cfg_int("auto_chat_quiet_end_hour", 8)
        if quiet_start != quiet_end:
            in_quiet = (
                quiet_start <= hour or hour < quiet_end
            ) if quiet_start > quiet_end else (quiet_start <= hour < quiet_end)
            if in_quiet:
                return "quiet"
        now = time.time()
        if now - self._last_user_ts < max(30.0, interval * 0.5):
            return "recent"
        if now - self._last_reply_ts < max(15.0, interval * 0.3):
            return "recent"
        if chance < 100.0:
            roll = random.uniform(0.0, 100.0)
            if roll > chance:
                logger.info("%s 主动说话概率未命中（%s%% / 掷出 %.1f），本次跳过", _TAG, chance, roll)
                return "skipped"

        sid = self._merge_sid
        if not sid:
            own = f"{self._adapter_name}:gm:{self._world_of('')}"
            try:
                session = await self.ctx.session_mgr.get_session(own, include_content=False)
            except Exception:  # noqa: BLE001
                session = None
            if session is None:
                return "inactive"
            sid = own

        prompt = self._cfg_str("auto_chat_prompt", DEFAULT_AUTO_PROMPT) or DEFAULT_AUTO_PROMPT
        try:
            await self._publish_auto_notice(sid, prompt)
            self._last_reply_ts = now  # 粗粒度防连发
            logger.info("%s 已触发主动说话（每 %s 秒 ±%s%%）", _TAG, interval,
                        self._cfg_int("auto_chat_jitter_percent", 20))
            return "fired"
        except Exception as exc:  # noqa: BLE001
            logger.debug("%s 主动说话失败：%s", _TAG, exc)
            return "error"

    # ------------------------------------------------------------------ 指令（可选）
    def _cmd_enabled(self) -> bool:
        return self._cfg_bool("command_enabled", True) and self._cfg_str("command_mode", "allowlist") != "off"

    @staticmethod
    def _norm_command(raw: str) -> str:
        value = str(raw or "").strip()
        while value.startswith("/"):
            value = value[1:].lstrip()
        return value

    def _check_command(self, raw: str) -> tuple[str, str]:
        """返回 (规范化指令, 拒绝原因)；原因为空表示通过。"""
        if not self._cfg_bool("command_enabled", True):
            return "", "指令执行已在插件配置里关闭"
        mode = self._cfg_str("command_mode", "allowlist").strip().lower()
        if mode == "off":
            return "", "指令执行模式为 off"
        if any(ch in raw for ch in ("\n", "\r", "\x00")):
            return "", "指令里不能有换行/控制字符"
        command = self._norm_command(raw)
        if not command:
            return "", "指令为空"
        if len(command) > 200:
            return "", "指令太长了"
        name = command.split(" ", 1)[0].lower()
        if not name or not all(ch.isalnum() or ch in "_-" for ch in name):
            return "", f"无法识别的指令名：{name}"

        deny = {str(item).strip().lstrip("/").lower() for item in self._cfg_list("command_denylist", [])}
        if name in deny:
            return "", f"/{name} 在黑名单里，永远不允许她执行"
        if mode != "all":
            allow = [
                str(item).strip().lstrip("/").lower()
                for item in self._cfg_list("command_allowlist", [])
            ]
            if name not in allow:
                return "", f"/{name} 不在白名单里（可在插件配置的「指令」段添加）"

        # 限流
        limit = max(1, self._cfg_int("command_max_per_minute", 6))
        now = time.time()
        recent = [ts for ts in self._cmd_times if now - ts < 60]
        if len(recent) >= limit:
            return "", f"一分钟内最多执行 {limit} 条指令"
        self._cmd_times.clear()
        self._cmd_times.extend(recent)
        self._cmd_times.append(now)
        return command, ""

    @register.tool(
        name="mc_run_command",
        description=(
            "在主人的 Minecraft 里以他的身份执行一条指令（原版或已安装模组，如 /projecte setemc；走数据包，不占用聊天输入框）。"
            "只有主人明确要求改时间/天气/给物品/传送/加效果等才调用，用标准语法，例如 "
            "/give @s diamond 3、/time set day、/effect give @s speed 60 1。"
            "受插件白名单限制（/op、/ban、/stop 等永远禁止）；执行前不要说废话，执行后简短说明做了什么。"
            "他不在游戏里时不要调用。"
        ),
        params={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "完整指令，带或不带开头的 / 都行"},
                "reason": {"type": "string", "description": "可选：为什么执行"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    )
    async def tool_run_command(self, event, command: str = "", reason: str = "", **kwargs):
        if self._state is None:
            return json.dumps({"ok": False, "error": "bridge not ready"}, ensure_ascii=False)
        if not self._game_running():
            return json.dumps({"ok": False, "error": "主人现在不在游戏里"}, ensure_ascii=False)
        normalized, why = self._check_command(command)
        if why:
            logger.info("%s 拒绝指令 %r：%s", _TAG, command, why)
            return json.dumps({"ok": False, "error": why}, ensure_ascii=False)
        self._state.enqueue("/" + normalized, style="command", kind="command")
        logger.info("%s 已排队指令 /%s（%s）", _TAG, normalized, reason or "无理由")
        return json.dumps({"ok": True, "queued": True, "command": "/" + normalized}, ensure_ascii=False)

    # ------------------------------------------------------------------ WebUI API
    @register.api(method="POST", path="/setup", auth=True)
    async def api_setup(self, request: Request):
        """一键推荐配置：合并会话 + 语音 + 主动说话 + 日志兜底 + 指令白名单。"""
        try:
            detected = self._detect_log_paths()
            cfg = dict(self.plugin_cfg or {})
            basic = dict(cfg.get("section_basic") or {})
            basic.update({
                "enabled": True,
                "host": "127.0.0.1",
                "port": self._cfg_int("port", bridge.DEFAULT_PORT),
                "adapter_name": self._cfg_str("adapter_name", DEFAULT_ADAPTER_NAME),
                "auto_create_adapter": True,
            })
            chat = dict(cfg.get("section_chat") or {})
            chat.setdefault("respond_to_all", True)
            voice = dict(cfg.get("section_voice") or {})
            voice.update({"tts_enabled": True, "tts_play_local": True, "stt_enabled": True})
            session = dict(cfg.get("section_session") or {})
            session.update({"session_mode": "merge", "mirror_reply_to_game": True})
            auto = dict(cfg.get("section_auto") or {})
            auto.update({"auto_chat_enabled": True, "auto_chat_interval_seconds": 300})
            sources = dict(cfg.get("section_sources") or {})
            existing = [str(item) for item in (sources.get("log_paths") or []) if str(item).strip()]
            merged_paths: list[str] = []
            for item in existing + detected:
                if item and item not in merged_paths:
                    merged_paths.append(item)
            sources.update({"log_watch_enabled": True, "log_paths": merged_paths})
            command = dict(cfg.get("section_command") or {})
            command.setdefault("command_enabled", True)
            command.setdefault("command_mode", "allowlist")

            cfg.update({
                "section_basic": basic,
                "section_chat": chat,
                "section_voice": voice,
                "section_session": session,
                "section_auto": auto,
                "section_sources": sources,
                "section_command": command,
            })
            self.plugin_cfg = cfg
            saved = self._save_plugin_config(cfg)
            logger.info("%s 已应用一键推荐配置（保存=%s，日志候选=%s）", _TAG, saved, len(detected))
            return {
                "ok": True,
                "saved": saved,
                "log_paths": merged_paths,
                "note": "已应用推荐配置；重载插件后生效",
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 一键配置失败：%s", _TAG, exc)
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ 快速设置
    _QUICK_SECTIONS = {
        "enabled": "section_basic",
        "tts_enabled": "section_voice",
        "tts_only_in_game": "section_voice",
        "tts_strip_actions": "section_voice",
        "session_mode": "section_session",
        "mirror_game_turns_only": "section_session",
        "mirror_window_seconds": "section_session",
        "auto_chat_enabled": "section_auto",
        "auto_chat_interval_seconds": "section_auto",
        "command_enabled": "section_command",
        "log_watch_enabled": "section_sources",
    }
    _QUICK_META = {
        "enabled": {"label": "插件总开关", "type": "switch"},
        "tts_enabled": {"label": "朗读她的回复", "type": "switch"},
        "tts_only_in_game": {"label": "只在游戏开着时朗读", "type": "switch",
                             "hint": "关掉后手机聊天也会在电脑上读（不建议）"},
        "tts_strip_actions": {"label": "朗读跳过动作描写", "type": "switch"},
        "session_mode": {"label": "会话模式", "type": "enum", "options": ["merge", "own_auto", "own_fixed"],
                         "hint": "merge=并入平时会话；own_auto=每个世界自动新建；own_fixed=固定使用 own_session_id"},
        "mirror_game_turns_only": {"label": "只回传游戏回合", "type": "switch"},
        "mirror_window_seconds": {"label": "游戏在线判定窗口（秒）", "type": "integer",
                                  "min": 10, "max": 600},
        "auto_chat_enabled": {"label": "定时主动说话", "type": "switch"},
        "auto_chat_interval_seconds": {"label": "主动说话间隔（秒）", "type": "integer",
                                       "min": 5, "max": 86400},
        "command_enabled": {"label": "允许执行游戏指令", "type": "switch"},
        "log_watch_enabled": {"label": "日志兜底（不装模组也能听）", "type": "switch"},
    }

    def _quick_value(self, key: str):
        value = self._cfg_get(key, None)
        section = self._QUICK_SECTIONS.get(key)
        if value is None and section:
            block = (self.plugin_cfg or {}).get(section) or {}
            value = block.get(key)
        return value

    def _apply_quick_value(self, key: str, value):
        meta = self._QUICK_META.get(key) or {}
        kind = meta.get("type")
        if kind == "switch":
            if isinstance(value, str):
                value = value.strip().lower() in ("1", "true", "yes", "on")
            else:
                value = bool(value)
        elif kind == "integer":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} 需要整数")
            value = max(int(meta.get("min", 0)), min(int(meta.get("max", 10 ** 9)), value))
        elif kind == "enum":
            options = meta.get("options") or []
            if value not in options:
                raise ValueError(f"{key} 只能是 {options}")
        section = self._QUICK_SECTIONS.get(key)
        if not section:
            raise ValueError(f"不支持的设置项：{key}")
        block = dict((self.plugin_cfg or {}).get(section) or {})
        block[key] = value
        cfg = dict(self.plugin_cfg or {})
        cfg[section] = block
        self.plugin_cfg = cfg
        return value

    @register.api(method="GET", path="/quick", auth=True)
    async def api_quick_get(self, request: Request):
        values = {}
        for key in self._QUICK_SECTIONS:
            values[key] = self._quick_value(key)
        return {"ok": True, "values": values, "meta": self._QUICK_META,
                "game_active": self._game_active()}

    @register.api(method="POST", path="/quick", auth=True)
    async def api_quick_set(self, request: Request):
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "bad json"}
        values = (payload or {}).get("values") or {}
        if not isinstance(values, dict):
            return {"ok": False, "error": "values 需要是对象"}
        changed = []
        try:
            for key, value in values.items():
                if key not in self._QUICK_SECTIONS:
                    raise ValueError(f"不支持的设置项：{key}")
                self._apply_quick_value(key, value)
                changed.append(key)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if changed:
            self._save_plugin_config(self.plugin_cfg or {})
        # 改会话模式后重新解析目标；改日志开关后重启监听
        if "session_mode" in changed:
            try:
                await self._resolve_session_mode()
            except Exception:  # noqa: BLE001
                logger.debug("%s 应用会话模式失败", _TAG, exc_info=True)
        if "log_watch_enabled" in changed:
            try:
                if self._watcher is not None:
                    await self._watcher.stop()
                    self._watcher = None
                await self._start_logwatch()
            except Exception:  # noqa: BLE001
                logger.debug("%s 重启用日志监听失败", _TAG, exc_info=True)
        logger.info("%s 快速设置已更新：%s", _TAG, ", ".join(changed) or "无变化")
        return {
            "ok": True,
            "changed": changed,
            "values": {key: self._quick_value(key) for key in self._QUICK_SECTIONS},
            "game_active": self._game_active(),
        }

    @register.api(method="GET", path="/status", auth=True)
    async def api_status(self, request: Request):
        stats = self._state.stats() if self._state is not None else {}
        watcher = self._watcher.status() if self._watcher is not None else {"running": False}
        return {
            "ok": True,
            "enabled": self._cfg_bool("enabled", True),
            "running": bool(self._server and self._server.running),
            "host": self._cfg_str("host", bridge.DEFAULT_HOST),
            "port": self._server.port if self._server else self._cfg_int("port", bridge.DEFAULT_PORT),
            "adapter": self._adapter_name,
            "adapter_ready": self._adapter_inst is not None,
            "session": self._merge_sid or f"{self._adapter_name}:gm:<世界>",
            "session_mode": self._session_mode(),
            "merge_into": self._merge_sid,
            "game_active": self._game_active(),
            "commands": {
                "enabled": self._cfg_bool("command_enabled", True),
                "mode": self._cfg_str("command_mode", "allowlist"),
                "allowlist": self._cfg_list("command_allowlist", []),
                "max_per_minute": self._cfg_int("command_max_per_minute", 6),
            },
            "log_paths": self._log_paths,
            "auto_chat": {
                "enabled": self._cfg_bool("auto_chat_enabled", True),
                "interval_seconds": self._cfg_int("auto_chat_interval_seconds", 300),
                "only_in_game": self._cfg_bool("auto_chat_only_in_game", True),
            },
            "tts": self._tts_ok,
            "stt": self._stt_ok,
            "logwatch": watcher,
            "stats": stats,
            "state": (self._state.get_state().to_dict() if (self._state and self._state.get_state()) else None),
            "recent_chat": [[who, what] for who, what in (self._state.recent_chat(10) if self._state else [])],
            "uptime": round(time.time() - self._started_at, 1) if self._started_at else 0,
        }

    @register.api(method="POST", path="/test_say", auth=True)
    async def api_test_say(self, request: Request):
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "bad json"}
        text = str((payload or {}).get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "empty text"}
        if self._state is None:
            return {"ok": False, "error": "bridge not ready"}
        segments = self._split_chat(text)
        for segment in segments:
            self._state.enqueue(segment, style="kira")
        self._note_speech(text, self._speech_sid())
        return {"ok": True, "queued": len(segments)}

    # ------------------------------------------------------------------ 页面
    @register.page(
        "/status",
        menu=PageMenu(
            label={"zh": "我的世界", "en": "Minecraft"},
            icon="Monitor",
            order=60,
        ),
    )
    def page_status(self):
        return PluginPage.from_folder("./web")
