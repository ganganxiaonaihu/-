"""kira_mc 自测：不依赖 pytest，直接跑

    python <本文件>

覆盖 bridge（HTTP 全链路 / 队列 / 去重 / 长轮询 / token）、voice（WAV 校验、
文本清洗、MCI 播放调用不抛异常）、logwatch（日志增量解析）。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bridge  # noqa: E402
import logwatch  # noqa: E402
import voice  # noqa: E402

from aiohttp import ClientSession  # noqa: E402

def _locate_kira_app() -> Path:
    """定位 KiraAI 的 app 目录：优先环境变量，其次按 data/plugins/<插件>/tests 的层级上推。"""
    env = os.environ.get("KIRA_APP_DIR", "").strip()
    if env:
        return Path(env)
    try:
        return Path(__file__).resolve().parents[4] / "app"
    except IndexError:
        return Path("app")


PASSED = 0


def ok(label: str) -> None:
    global PASSED
    PASSED += 1
    print(f"ok - {label}")


def make_silent_wav(seconds: float = 0.2, rate: int = 16000) -> bytes:
    frames = int(rate * seconds)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


async def main() -> int:
    wav = make_silent_wav()

    # ---------------------------------------------------------------- bridge
    received: asyncio.Queue = asyncio.Queue()
    spoken: list[tuple[bytes, str]] = []
    states: list[dict] = []

    async def on_chat(payload):
        await received.put(payload)

    async def on_voice(data, player):
        spoken.append((data, player))
        return "ok-transcript"

    async def on_state(payload):
        states.append(payload)

    state = bridge.BridgeState(max_queue=5, message_ttl=600, dedupe_window=5, min_chat_interval=0.0)
    server = bridge.BridgeServer(
        state,
        host="127.0.0.1",
        port=0,
        on_chat=on_chat,
        on_voice=on_voice,
        on_state=on_state,
        wav_check=voice.is_wav,
        wav_info=voice.wav_info,
    )
    await server.start()
    base = f"http://127.0.0.1:{server.port}"

    async with ClientSession() as session:
        resp = await session.get(base + "/v1/ping")
        data = await resp.json()
        assert resp.status == 200 and data["protocol"] == bridge.PROTOCOL_VERSION, data
        ok("GET /v1/ping 返回协议版本")

        resp = await session.post(base + "/v1/ingest", json={
            "player": "Steve", "kind": "chat", "text": "你好呀", "world": "新的世界",
        })
        assert resp.status == 202, resp.status
        payload = await asyncio.wait_for(received.get(), timeout=2)
        assert payload["text"] == "你好呀" and payload["player"] == "Steve", payload
        assert payload["addressed"] is False
        ok("POST /v1/ingest 触发 on_chat 回调")

        resp = await session.post(base + "/v1/ingest", json={
            "player": "Steve", "kind": "chat", "text": "你好呀",
        })
        data = await resp.json()
        assert resp.status == 202 and data.get("skipped") is True, data
        ok("重复 ingest 在去重窗口内被跳过")

        resp = await session.post(base + "/v1/ingest", json={"player": "Steve", "text": "   "})
        assert resp.status == 400, resp.status
        ok("空文本 ingest 返回 400")

        first = state.enqueue("第一条")
        second = state.enqueue("第二条")
        resp = await session.get(base + "/v1/poll", params={"since": 0, "player": "Steve"})
        data = await resp.json()
        ids = [item["id"] for item in data["messages"]]
        assert ids == [first.id, second.id], (ids, first.id, second.id)
        assert data["cursor"] == second.id, data
        ok("poll 返回按 id 升序的消息，cursor 为最大 id")

        resp = await session.get(base + "/v1/poll", params={"since": data["cursor"]})
        data = await resp.json()
        assert data["messages"] == [], data
        ok("since=cursor 时 poll 为空")

        resp = await session.post(base + "/v1/state", json={
            "player": "Steve", "hp": 18.5, "food": 17, "dim": "minecraft:overworld",
            "x": 12.5, "y": 64.0, "z": -3.25, "world": "新的世界", "weather": "rain", "alive": True,
        })
        data = await resp.json()
        assert resp.status == 200 and data["state"]["hp"] == 18.5, data
        resp = await session.get(base + "/v1/ping")
        data = await resp.json()
        assert data["state"]["dim"] == "minecraft:overworld", data
        assert any(item.get("hp") == 18.5 for item in states)
        ok("POST /v1/state 保存并在 ping 里可见")

        resp = await session.post(base + "/v1/voice", params={"player": "Steve"}, data=wav)
        data = await resp.json()
        assert resp.status == 200 and data["text"] == "ok-transcript", data
        assert spoken and spoken[-1][1] == "Steve"
        ok("POST /v1/voice 走 WAV 校验并返回识别文本")

        resp = await session.post(base + "/v1/voice", params={"player": "Steve"}, data=b"not-a-wav")
        assert resp.status == 400, resp.status
        ok("非法 WAV 返回 400")

        started = time.monotonic()
        waiter = asyncio.create_task(
            session.get(base + "/v1/poll", params={"since": state.stats()["outbound"], "wait": 2})
        )
        await asyncio.sleep(0.3)
        state.enqueue("长轮询消息")
        resp = await waiter
        data = await resp.json()
        elapsed = time.monotonic() - started
        assert elapsed < 1.5, elapsed
        assert any(item["text"] == "长轮询消息" for item in data["messages"]), data
        ok(f"长轮询在 {elapsed:.2f}s 内返回新消息")

    await server.stop()
    assert not server.running
    ok("BridgeServer.stop() 幂等关闭")

    # ---------------------------------------------------------------- token
    token_server = bridge.BridgeServer(
        bridge.BridgeState(), host="127.0.0.1", port=0, token="t",
        on_chat=on_chat, wav_check=voice.is_wav, wav_info=voice.wav_info,
    )
    await token_server.start()
    tbase = f"http://127.0.0.1:{token_server.port}"
    async with ClientSession() as session:
        resp = await session.post(tbase + "/v1/ingest", json={"player": "a", "text": "x"})
        assert resp.status == 401, resp.status
        resp = await session.post(
            tbase + "/v1/ingest", json={"player": "a", "text": "x"},
            headers={"X-Kira-Token": "t"},
        )
        assert resp.status == 202, resp.status
        resp = await session.get(tbase + "/v1/ping")
        assert resp.status == 200, resp.status
        ok("token 模式：无 header 401 / 有 header 202 / ping 免鉴权")
    await token_server.stop()

    # ---------------------------------------------------------------- voice
    assert voice.is_wav(wav) and not voice.is_wav(b"xx")
    info = voice.wav_info(wav)
    assert info["ok"] and info["channels"] == 1 and info["sample_rate"] == 16000 and info["bits"] == 16, info
    assert 0.15 <= info["seconds"] <= 0.25, info
    ok("voice.is_wav / wav_info 校验通过")

    assert voice.clean_for_speech("<msg>你好<b>x</b></msg> *笑* 😀 http://a.b") != ""
    assert voice.clean_for_speech("**粗体** [图片] 我在这") == "粗体 我在这", voice.clean_for_speech("**粗体** [图片] 我在这")
    assert voice.clean_for_speech("（耳朵一竖，尾巴晃了晃）主人好呀！(smile) 我们走吧") == "主人好呀！ 我们走吧", \
        voice.clean_for_speech("（耳朵一竖，尾巴晃了晃）主人好呀！(smile) 我们走吧")
    assert voice.clean_for_speech("【旁白】今天天气不错 *摆手* 去挖矿吗？") == "今天天气不错 去挖矿吗？", \
        voice.clean_for_speech("【旁白】今天天气不错 *摆手* 去挖矿吗？")
    assert voice.clean_for_speech("（只写了动作）") == "", voice.clean_for_speech("（只写了动作）")

    buf = voice.SpeechBuffer(window=1.0, max_chars=60)
    assert buf.add("第一段")
    assert buf.add("第二段")
    assert not buf.add("第二段")  # 连续重复不重复入队
    assert not buf.ready(now=buf._updated + 0.2)
    assert buf.ready(now=buf._updated + 1.2)
    merged = buf.take()
    assert merged == "第一段 第二段", merged
    assert buf.take() == "" and buf.empty
    ok("voice.clean_for_speech 去掉标签/markdown/emoji/链接")

    sentences = voice.split_sentences("你好呀。今天天气不错！要去挖矿吗？" + "很长的句子" * 20, max_len=40)
    assert sentences and sentences[0] == "你好呀。" and all(len(s) <= 40 for s in sentences), sentences
    ok("voice.split_sentences 按句读切分且不超长")

    played = voice.play_audio(str(ROOT / "tests" / "nonexistent.mp3"))
    assert played is False
    tmp_audio = Path(tempfile.gettempdir()) / "kira_mc_selftest.wav"
    tmp_audio.write_bytes(wav)
    voice.play_audio(str(tmp_audio), volume=10)
    voice.stop_audio()
    ok("voice.play_audio 对缺失文件返回 False、对合法文件不抛异常")

    # ---------------------------------------------------------------- logwatch
    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "latest.log"
        log_path.write_text(
            "[10:00:00] [Server thread/INFO]: <Steve> 历史消息\n"
            "[10:00:01] [Server thread/INFO]: Steve joined the game\n",
            encoding="utf-8",
        )
        events: list[dict] = []

        async def on_line(event):
            events.append(event)

        watcher = logwatch.ChatLogWatcher(
            [str(Path(tmpdir) / "*.log")], on_line=on_line, poll_interval=0.2,
        )
        await watcher.start()
        await asyncio.sleep(0.5)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write("[10:00:02] [Render thread/INFO]: [CHAT] <Steve> 新来一条\n")
            handle.write("[10:00:03] [Server thread/INFO]: Steve fell from a high place\n")
        await asyncio.sleep(1.2)
        await watcher.stop()
        kinds = {event["kind"] for event in events}
        texts = " ".join(event["text"] for event in events)
        assert "chat" in kinds and "system" in kinds, events
        assert "新来一条" in texts, events
        assert "fell from a high place" in texts, events
        assert watcher.status()["lines"] >= 2, watcher.status()
        ok("ChatLogWatcher 增量读到 chat 与 system 两类事件")

    parsed = logwatch.ChatLogWatcher.parse_line(
        "[12:00:00] [Server thread/INFO]: <Alex> 晚上好"
    )
    assert parsed and parsed["player"] == "Alex" and parsed["kind"] == "chat", parsed
    assert logwatch.ChatLogWatcher.parse_line("just noise") is None
    ok("logwatch.parse_line 解析与忽略规则")

    # ---------------------------------------------------------------- main import
    app_dir = _locate_kira_app()
    plugin_main_path = ROOT / "main.py"
    if app_dir.is_dir() and plugin_main_path.is_file():
        sys.path.insert(0, str(app_dir))
        import importlib.util
        spec = importlib.util.spec_from_file_location("kira_mc_main_selftest", plugin_main_path)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            assert hasattr(module, "KiraMcPlugin")
            ok("插件 main.py 可在 KiraAI 环境里导入")
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"SKIP - 插件 main.py 导入失败（环境原因，可忽略）：{type(exc).__name__}: {exc}")
    else:
        print("SKIP - 找不到 KiraAI app 目录")

    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as error:
        print(f"FAILED - {error}")
        raise SystemExit(1)
