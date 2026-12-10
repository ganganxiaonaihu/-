"""Minecraft 会话适配器（由 kira_mc 插件加载）。

不是真正的聊天平台：Minecraft 侧由 Forge 模组（或日志兜底监听）把聊天推进来，
她在会话里的回复再由插件写回出站队列，等模组轮询后显示在游戏聊天栏。

会话键：``mc:gm:<world|minecraft>``（临时名 ``<adapter_info.name>``）。
"""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid

from core.adapter.access import ListAccessPolicy
from core.adapter.base import AdapterTargetId, BaseAdapter
from core.adapter.capabilities import IMCapability
from core.adapter.message_format_metadata import MessageFormatMetadata
from core.chat.message_elements import Text
from core.chat.message_utils import (
    KiraIMMessage,
    KiraIMSentResult,
    KiraMessageEvent,
    MessageChain,
)
from core.chat.session import Group, User

NAME = "minecraft"
DEFAULT_WORLD = "minecraft"


def _chain_to_text(message: MessageChain) -> str:
    """把回复链里的文本拼起来；图片/语音等直接忽略（本通道只支持文字）。"""
    parts: list[str] = []
    try:
        for element in message:
            text = getattr(element, "text", None)
            if isinstance(text, str):
                parts.append(text)
    except Exception:  # noqa: BLE001
        return ""
    return "".join(parts).strip()


class McIMCapability(IMCapability):
    """把出站消息交给插件，把入站消息塞进 KiraAI 事件总线。"""

    _SUPPORTED_ELEMENTS = ["text"]

    def __init__(self, adapter: "MinecraftAdapter"):
        super().__init__(adapter)
        # 由 kira_mc 插件注入：async def sink(sid: str, chain: MessageChain)
        self.reply_sink = None

    # ------------------------------------------------------------------ 出站
    async def send_direct_message(
        self, user_id: AdapterTargetId, message: MessageChain,
    ) -> KiraIMSentResult:
        return await self._emit(f"{self.adapter.info.name}:dm:{user_id}", message)

    async def send_group_message(
        self, group_id: AdapterTargetId, message: MessageChain,
    ) -> KiraIMSentResult:
        return await self._emit(f"{self.adapter.info.name}:gm:{group_id}", message)

    async def _emit(self, sid: str, message: MessageChain) -> KiraIMSentResult:
        message_id = "mc-" + uuid.uuid4().hex[:16]
        sink = self.reply_sink
        if sink is None:
            return KiraIMSentResult(ok=True, message_id=message_id)
        try:
            result = sink(sid, message)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 - 发送失败不能影响她这一轮回复
            return KiraIMSentResult(ok=False, err="kira_mc sink error")
        return KiraIMSentResult(ok=True, message_id=message_id)

    async def get_message_metadata(self) -> MessageFormatMetadata:
        return MessageFormatMetadata(list(self._SUPPORTED_ELEMENTS))

    # ------------------------------------------------------------------ 入站
    def publish_inbound(
        self,
        player_name: str,
        text: str,
        world: str = "",
        *,
        is_voice: bool = False,
        addressed: bool = True,
    ) -> None:
        """把一条游戏内消息投进 KiraAI 管线。"""
        text = str(text or "").strip()
        if not text:
            return
        world_id = str(world or "").strip() or DEFAULT_WORLD
        player = str(player_name or "").strip() or str(
            self.adapter.config.get("player_name") or "Steve"
        )
        bot_name = str(self.adapter.config.get("bot_name") or "Kira")
        now = int(time.time())
        event = KiraMessageEvent(
            supported_elements=list(self._SUPPORTED_ELEMENTS),
            timestamp=now,
            adapter=self.adapter.info,
            message=KiraIMMessage(
                message_id="mc-" + uuid.uuid4().hex[:12],
                self_id=bot_name,
                timestamp=now,
                bot=User(bot_name, bot_name),
                sender=User(player, player),
                group=Group(world_id, world_id),
                chain=MessageChain([Text(text)]),
                is_mentioned=bool(addressed),
                is_notice=False,
                extra={"world": world_id, "voice": bool(is_voice), "source": "kira_mc"},
            ),
        )
        self.publish(event)


class MinecraftAdapter(BaseAdapter):
    """一个长期存活的适配器实例，本身不连接任何外部服务。"""

    NAME = NAME

    def __init__(self, ctx):
        super().__init__(ctx)
        self._stopped: asyncio.Event | None = None
        self.register_capability(IMCapability, McIMCapability(self))
        # 入站不做拦截（插件层用 allow_players 过滤），出站也不限制目标
        self.access.set_policy(
            capability_type=IMCapability,
            permission="im.direct.receive",
            policy=ListAccessPolicy.from_lists("deny_list", deny_list=[]),
        )
        self.access.set_policy(
            capability_type=IMCapability,
            permission="im.group.receive",
            policy=ListAccessPolicy.from_lists("deny_list", deny_list=[]),
        )

    async def start(self) -> None:
        if self._stopped is None:
            self._stopped = asyncio.Event()
        await self._stopped.wait()

    async def stop(self) -> None:
        if self._stopped is None:
            self._stopped = asyncio.Event()
        self._stopped.set()

    def get_client(self):
        return self

    # 兼容旧接口 -----------------------------------------------------------
    async def send_direct_message(
        self, user_id: AdapterTargetId, send_message_obj: MessageChain,
    ) -> KiraIMSentResult:
        return await self.get_capability(IMCapability).send_direct_message(
            user_id, send_message_obj
        )

    async def send_group_message(
        self, group_id: AdapterTargetId, send_message_obj: MessageChain,
    ) -> KiraIMSentResult:
        return await self.get_capability(IMCapability).send_group_message(
            group_id, send_message_obj
        )


__all__ = ["MinecraftAdapter", "McIMCapability", "NAME"]
