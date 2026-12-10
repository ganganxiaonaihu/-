# kiramc —— KiraAI 的 Minecraft 客户端模组

把游戏聊天/状态推给本机 KiraAI 的 `kira_mc` 插件，并把 KiraAI 的话显示在聊天栏；
聊天框打 `#` + 文字可以直接找她（默认拦截，不发到服务器），也可以按住 `V` 说话。

## 结构

```
src/common/kiramc/     版本无关：BridgeClient（HTTP+JSON）、BridgeConfig、WavUtil（WAV 封装）
src/v1_20_1/kiramc/    1.20.1 专属：KiraMCMod（入口/心跳）、ChatHook（聊天/#触发//kira）、
                       VoiceCapture（录音）、KeyBinds（V 键）
res/v1_20_1/           mods.toml / pack.mcmeta / MANIFEST.MF
test/                  FakeServer.py（假插件）+ TestHttp（冒烟）+ LiveCheck（对真插件联调）
tools/                 一次性补丁脚本
build.ps1              编译/打包/安装/冒烟
```

## 构建

```powershell
cd <本目录>
.\build.ps1                     # 编译 + 打包到 dist\
.\build.ps1 -Test               # 额外跑 HTTP 冒烟（假插件）
.\build.ps1 -Install            # 额外复制到 %APPDATA%\.minecraft\versions\<版本>\mods
```

classpath 默认在同级 `_naihuregen2\cp`（`mcsrg.jar`）与 `_apophase_build\libs`（Forge/Gson 等）里找；
换了机器用 `-ClassPath "jar1;jar2;..."` 直接指定。产物：`dist/kiramc-forge-1.20.1-1.2.0.jar`

## 运行时行为

- `ClientChatEvent` 拦截：
  - `#<话>`（全角 `＃` 也认）→ 直接发给她，`addressed=true`；`trigger_cancel=true` 时这条不发给服务器，
    聊天栏只回显 `[你] <话>`；
  - `/kira <话>` 同样发给她；`/kira status|reconnect|voice|help` 是本地命令。
- `ClientChatReceivedEvent`：正常聊天 → `/v1/ingest`（`addressed` 看是否点了她名字）。
- 长轮询 `/v1/poll?wait=20`：取回她的话；`kind=say` 显示在聊天栏，`kind=command` 直接发指令包
  （`ClientPacketListener.m_246979_`，失败回退 `m_246623_`），**不打开也不占用聊天输入框**；
  语音由插件用全局默认 TTS 播放。
- 进世界后每 100 tick（约 5 秒）POST `/v1/state`，2 秒后提示一次连接状态。
- 按住 `V`：16kHz/16bit 单声道录音，松开 POST `/v1/voice`，识别文本本地回显。
- 断线只退避重试（1→30 秒），不探测游戏进程。

## 配置（config/kiramc.json，首次运行生成）

`host`、`port`、`token`、`trigger_prefix`（默认 `#`）、`trigger_cancel`（默认 true）、
`bot_name`、`prefix`、`show_prefix`、`relay_system_chat`、`poll_wait`、`state_interval_ticks`、
`voice_enabled`、`voice_max_seconds`、`commands_enabled`（默认 true）、`command_max_per_minute`（默认 6）、`debug`。

## 加新 MC 版本

1. 复制 `src/v1_20_1` → `src/vX_Y`，用该版本 SRG jar `javap` 确认方法名后改写；
2. `build.ps1` 的 `$VersionMap` 加一行（Src/Res/ExtraCp/ModsDir/Artifact）；
3. `.\build.ps1 -McVersion <版本> -Test`。

`src/common` 不需要改（不含任何 `net.minecraft` 依赖）。

## 已验证

- javac 零错误（Forge 1.20.1 / Java 17），jar 含 `META-INF/mods.toml`、`pack.mcmeta`。
- `build.ps1 -Test`：假插件冒烟 `ALL PASS`（连接/上行/状态/轮询/语音）。
- `LiveCheck` 对真实 `kira_mc` 插件联调 `LIVE PASS`。
- `#` 触发是客户端事件拦截，需要真启动 Minecraft 才能看效果；若异常看 `logs/latest.log` 的 `[kiramc]` 日志。
