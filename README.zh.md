<div align="center">

[English](README.md) | 简体中文

</div>

# 小奶狐 · 我的世界连接器（naihu_minecraft）

> 🧠 **运行框架：**[KiraAI](https://github.com/xxynet/KiraAI) —— 本插件运行在 KiraAI 框架上，先装框架再装本插件。


> 🧩 **需要配套模组才能连游戏！** 本仓库只是 KiraAI 插件（Python 侧）。
> 请到 **[kiramc-mod 模组仓库](https://github.com/ganganxiaonaihu/kiramc-mod)** 按版本下载：
> [Forge 1.20.1](https://github.com/ganganxiaonaihu/kiramc-mod/releases/latest) ·
> [NeoForge 1.21.1](https://github.com/ganganxiaonaihu/kiramc-mod/releases/latest)，
> 放进游戏实例的 mods/ 目录。本插件包内 mods/ 也自带这两个 jar，可直接复制。


> 新手请先看 **[安装教程.md](安装教程.md)**（纯文字、按步骤走）。

把 Minecraft 接进 KiraAI：**聊天框打 `#` + 一句话就能找她，她的回复同时“说话 + 显示文字”**；
她也会听见你在游戏里的正常聊天，并能通过日志兜底在**任何 MC 版本**上工作。

- 插件 ID：`naihu_minecraft`（当前 1.8.5）
- 适配器平台：`minecraft`（实例名默认 `mc`，会话键 `mc:gm:<世界>`）
- 本地桥：`http://127.0.0.1:18765`（可改）
- 语音：**一律使用「模型配置」里的全局默认 TTS / STT**，本插件不单独选模型

## 三步上手（推荐）

1. 启用插件 —— 会自动创建 `mc` 会话，并把游戏对话并进你平时那条会话（同一份记忆）。
2. 把 `mods/kiramc-forge-1.20.1-1.8.0.jar` 复制到游戏的 `mods/` 目录（聊天栏显示 + 指令执行 + 按住 V 说话）。
3. 进游戏，聊天框打 `#天黑了，我要回家吗` 就能找她；她回你时文字和语音一起。

懒得逐项调？点「我的世界」页面上的 **一键推荐配置**（或 `POST /api/plugin/naihu_minecraft/setup`）：
自动打开语音、合并会话、主动说话、日志兜底，并自动探测 `.minecraft` 日志路径。

## 怎么跟她说话（四种入口）

| 方式 | 操作 | 是否发到服务器 |
| --- | --- | --- |
| 聊天框点名（推荐） | 在聊天框输入 `#我在矿洞迷路了` 回车 | 否，被模组拦截，只发给她 |
| 正常聊天 | 直接打字聊天（她默认会回所有人） | 是，正常出现在世界聊天 |
| 按住说话 | 按住 `V` 说完松开，自动语音识别 | 否 |
| 让她执行指令 | 直接说「帮我把时间调成白天」 | 否（模组直接发指令包） |
| 备用命令 | `/kira <话>`、`/kira status`、`/kira reconnect`、`/kira voice` | 否 |

她的回复**默认「文字 + 语音」一起**：一行行显示在聊天栏，同时用全局默认 TTS 在本机念出来
（想只显示文字，把插件配置里的 `tts_enabled` 关掉即可）。

## 会话与记忆（重要）

默认 **`session_mode = merge`**：游戏里的对话**并进你平时的统一会话**（自动选最近活跃的私聊，
例如你平时用 App 或 WebUI 聊天的那条私聊），所以：

- 你在 App / WebUI 里聊的、在游戏里 `#` 聊的，**是同一份上下文、同一份记忆**；
- 她的回复仍然走那个会话（手机上也能看到），并且**只要你在游戏里**，会同时镜像到游戏聊天栏 + 朗读；
- 判定“你在游戏里”＝最近 `mirror_window_seconds`（默认 120 秒）内有模组轮询或日志新行；
  不在游戏里时不会把 App 的回复刷进游戏（也不朗读）。

想回到“游戏单独一条会话”：把 `session_mode` 改成 `own`（会话键 `mc:gm:<世界>`，独立记忆）。
想指定并入某个会话：在 `merge_into` 填会话 SID（形如 `<适配器名>:dm:<你的用户ID>`）；留空＝自动选。

## 能做什么

| 能力 | 需要模组？ | 说明 |
| --- | --- | --- |
| 聊天框 `#` 找她 / 正常聊天被她听见 | 模组通道 或 日志兜底 | 日志兜底只能“听”，不会拦截 `#` |
| 她的话显示在游戏聊天栏 | 是 | Forge 模组 `kiramc` |
| 她的回复用 TTS 念出来 | 否 | 本机扬声器播放（MCI，失败自动回退 winsound / WPF） |
| 按住 `V` 说话 → 识别 → 她回应 | 是 | 16kHz/16bit 单声道录音，走全局默认 STT |
| 她知道你在游戏里的状态 | 是（状态）/ 部分（日志） | 生命、饱食度、维度、坐标、天气、游戏时刻、最近聊天 |
| 她的工具：`mc_game_state` / `mc_say` | — | 读状态；主动在聊天栏说一句（同样带语音） |

## 安装

### 1) 插件（KiraAI 侧）

把整个 `naihu_minecraft` 目录放到 `<KiraAI>/data/plugins/naihu_minecraft/`，在 WebUI 插件页启用。
首次加载会自动创建一个名为 `mc` 的 `minecraft` 适配器实例；失败的话在「适配器」页手动创建
（platform=`minecraft`，name=`mc`）。

插件自带 `mods/kiramc-forge-1.20.1-1.8.0.jar`，就是下一步要用的模组。

### 2) 模组（游戏侧，推荐）

```
.minecraft/versions/<实例>/mods/kiramc-forge-1.20.1-1.8.0.jar
```

- 本机编译验证版本：**Forge 1.20.1 / 47.4.23**（只装客户端即可，服务端不用装）。
- 首次进游戏生成 `config/kiramc.json`，默认连 `127.0.0.1:18765`。
- 装了模组才会拦截 `#` 并用聊天栏显示她的话。

### 3) 日志兜底（不装模组也能“听”）

插件配置 →「日志兜底」：

```json
"section_sources": {
  "log_watch_enabled": true,
  "log_paths": ["%APPDATA%\\.minecraft\\logs\\latest.log"],
  "log_poll_interval": 1.0
}
```

支持 `*` 通配符与环境变量，自动跟随最近更新的 `latest.log`。

## 使用流程

1. 启动 KiraAI，WebUI「我的世界」页应显示 `bridge 已监听 / 适配器 就绪 / tts on`。
2. 进游戏，聊天栏提示 `[Kira] 已连接 KiraAI …，聊天框打 # + 要说的话，或按住 V 说话`。
3. 想要她回应就在聊天框打：`#天黑了，我要回家吗？`
4. 她会回你几行文字（聊天栏）+ 一段语音（扬声器）；说太长会自动分段。
5. `/kira status` 看状态，`/kira reconnect` 重连，`/kira help` 帮助。

## 执行游戏指令（代替你输入，但不占聊天框）

她可以替你在游戏里执行原版指令。实现方式是模组直接发 `ServerboundChatCommandPacket`
数据包，**完全不打开、不占用你的聊天输入框**——她在后台跑 `/time set day` 的同时，
你照样可以打字、聊天、切物品栏。

怎么触发：直接跟她说，比如「帮我把时间调成白天」「给我三个钻石」「给我加个速度效果」，
她会调用 `mc_run_command`。执行时聊天栏会显示一行 `[Kira] 执行 /time set day`。

安全设计（默认就很保守）：

| 配置（「指令」段） | 默认 | 说明 |
| --- | --- | --- |
| `command_enabled` | 开 | 总开关 |
| `command_mode` | `allowlist` | `allowlist` 只跑白名单；`all` 除黑名单都行；`off` 全关 |
| `command_allowlist` | give / tp / time / weather / gamemode / effect / clear / enchant / xp / spawnpoint / summon / say / tell / me / title / subtitle / actionbar / playsound / particle / setworldspawn | 写指令名即可（不带 `/`） |
| `command_denylist` | op / deop / ban / ban-ip / pardon / whitelist / kick / stop / reload / save-* / debug | 哪怕模式是 `all` 也永远禁止 |
| `command_max_per_minute` | 6 | 每分钟上限，模组侧还有第二道同样的闸 |

另外：只在你游戏在线时才允许执行；带换行/控制字符、超长、空指令一律拒绝；
执行记录会写进 KiraAI 日志和游戏聊天栏，你能立刻看到发生了什么。
指令以**你的身份**执行，所以需要作弊/权限，没权限时服务器会直接拒绝（她也会告诉你失败了）。

## 定时主动说话

她可以隔一段时间自己找你说话，间隔按**秒**配，几秒到几小时都行：

| 配置（「主动说话」段） | 默认 | 说明 |
| --- | --- | --- |
| `auto_chat_enabled` | 开 | 总开关 |
| `auto_chat_interval_seconds` | 300 | 5=5 秒、60=1 分钟、300=5 分钟、900=15 分钟 |
| `auto_chat_jitter_percent` | 20 | 间隔上下随机浮动，0 = 严格定时 |
| `auto_chat_only_in_game` | 开 | 只在你玩 MC 时主动找你；关掉则随时 |
| `auto_chat_prompt` | 内置一句 | 触发时塞给她的提示，越长越费上下文 |
| `auto_chat_quiet_start_hour` / `auto_chat_quiet_end_hour` | 23 / 8 | 夜间静默时段，期间不主动说话（直接找她仍会回） |
| `auto_chat_in_game_interval_seconds` | 60 | 游戏内主动间隔（默认 1 分钟） |
| `auto_chat_out_game_min_seconds` / `auto_chat_out_game_max_seconds` | 3600 / 7200 | 不在 MC 时随机间隔（1–2 小时） |
| `auto_chat_out_game_chance_percent` | 50 | 不在 MC 时到点真正发送的概率，避免干等 |

规则：刚聊过（默认间隔的一半内）不会抢话；她刚说过（15 秒内）也不会；
触发后走一次正常回合——回复进同一个会话，你在游戏里时镜像到聊天栏并朗读。
**间隔太短会明显增加 API 消耗**，建议 3-10 分钟。

## 游戏模型与思考档位

MC 开着时插件可以把统一会话临时切到另一个模型，并按需开启思考：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `mc_think_enabled` | 开 | 关闭后始终使用默认模型 |
| `mc_think_model` | 空 | 任意已配置的 LLM；留空不切换 |
| `mc_think_effort` | high | `none`=关思考；`low`/`medium`/`high`/`max` 为思考强度 |

进入游戏时插件会临时修改所选模型的思考配置并切换会话；退出后自动恢复模型原配置和默认会话模型。
原始配置备份在插件数据目录的 `think_model_backup.json`。

## 配置项（插件）

| 段 | 键 | 默认 | 说明 |
| --- | --- | --- | --- |
| basic | `enabled` | true | 总开关 |
| basic | `host` / `port` | 127.0.0.1 / 18765 | 本地桥；改端口后同步改模组 `config/kiramc.json` |
| basic | `token` | 空 | 留空=仅本机；要让局域网其它机器连进来时设置，模组侧填一样值 |
| basic | `adapter_name` | mc | 会话适配器实例名 |
| basic | `allow_players` | 空 | 非空时只回应名单里的游戏 ID |
| chat | `respond_to_all` | true | 关掉后只有 `#` / `/kira` / 提到她名字才会回 |
| chat | `relay_system` | false | 死亡/进出世界等系统提示是否也交给她（默认只写进上下文） |
| chat | `max_chat_chars` | 180 | 单条最大长度，超出自动分段 |
| chat | `max_queue` / `message_ttl` | 100 / 600 | 游戏没开时排队上限与过期秒数 |
| voice | `tts_enabled` / `tts_play_local` | true / true | 文字回复是否同时朗读 / 是否本机播放 |
| voice | `tts_max_chars` / `tts_volume` | 120 / 100 | 单次朗读上限、音量 |
| voice | `tts_strip_actions` | true | 朗读时跳过括号里的动作/神态 |
| voice | `tts_merge_window` | 1.5 | 合并朗读窗口（秒），0=每条单独读 |
| voice | `stt_enabled` / `stt_max_seconds` | true / 30 | 语音输入开关、单次录音上限 |
| sources | `log_watch_enabled` / `log_paths` | false / `%APPDATA%\.minecraft\logs\latest.log` | 日志兜底 |
| auto | `auto_chat_enabled` | true | 定时主动说话开关 |
| auto | `auto_chat_interval_seconds` | 300 | 间隔秒数（5=5秒、300=5分钟） |
| auto | `auto_chat_jitter_percent` | 20 | 间隔随机抖动 |
| auto | `auto_chat_only_in_game` | true | 只在游戏在线时主动说话 |
| command | `command_enabled` | true | 允许她执行指令 |
| command | `command_mode` | allowlist | allowlist / all / off |
| command | `command_allowlist` | 20 条常用指令 | 白名单（不带 `/`） |
| command | `command_denylist` | op、ban、stop 等 | 永远禁止 |
| command | `command_max_per_minute` | 6 | 每分钟上限 |
| session | `session_mode` | merge | merge=并入现有会话；own_auto=每个世界新建；own_fixed=固定 own_session_id |
| session | `merge_into` | 空 | merge 模式的目标 SID；建议固定填写，避免自动漂移 |
| session | `own_session_id` | 空 | own_fixed 的固定会话，如 `mc:gm:main`；留空回退 own_auto |
| auto | `mc_think_enabled` | true | MC 在线时是否切换模型 |
| auto | `mc_think_model` | 空 | 切换到哪个 LLM（任意已配置模型） |
| auto | `mc_think_effort` | high | 思考档位：none / low / medium / high / max |
| auto | `mod_connected_seconds` | 15 | 模组多久没轮询算 MC 关闭 |
| auto | `game_running_window_seconds` | 20 | 无模组时日志兜底窗口 |
| auto | `auto_chat_in_game_interval_seconds` | 60 | 游戏内主动间隔 |
| auto | `auto_chat_out_game_min_seconds` / `max` | 3600 / 7200 | 非游戏随机间隔 |
| auto | `auto_chat_out_game_chance_percent` | 50 | 非游戏触发概率 |
| session | `mirror_reply_to_game` | true | 合并模式下把她的话回传游戏（仅在你游戏在线时） |
| session | `mirror_window_seconds` | 120 | 多久内有游戏动静算“在线” |

模组侧配置（`config/kiramc.json`）：`host`、`port`、`token`、`trigger_prefix`（默认 `#`）、
`trigger_cancel`（默认 true，拦截 `#` 不发服务器）、`bot_name`、`prefix`、`show_prefix`、
`relay_system_chat`、`poll_wait`、`state_interval_ticks`、`voice_enabled`、`voice_max_seconds`、`debug`。

## 语音说明

- **TTS / STT 都用全局默认模型**：WebUI「模型配置」里的 `default_tts` / `default_stt`。
  换声音、换识别模型都在那里改。
- 若日志出现 `全局默认 TTS 不可用：Provider ... is disabled`，去「模型配置」启用它即可，
  插件无需重启，下一条回复就会出声。
- 播放优先 MCI（mp3/wav）；失败自动回退 winsound（wav）或 PowerShell WPF（mp3），
  都会写清原因，不影响文字回复。

## 内存与存储（1.3.0 起全部有界）

插件运行越久越吃内存是最容易踩的坑，所以关键结构都上了上限：

| 结构 | 上限 | 说明 |
| --- | --- | --- |
| 出站队列 | `max_queue`（100） | 单条文本再截到 2000 字 |
| 聊天摘要 | 16 条 × 200 字 | 给提示词注入用 |
| 去重表 | 512 条硬上限 | 突发刷屏也不会膨胀 |
| 玩家状态快照 | 4 个 | 只留最近几个人 |
| 日志监听缓冲 | 256 KiB；单行 >8 KiB 直接跳过 | 防止无换行日志吃内存 |
| TTS 音频文件 | 最近 8 个 | 被挤出的立即删盘 |
| 录音原件 | 识别完即删，目录最多留 10 个 | `plugin_data/naihu_minecraft/inbox` |
| 上下文注入 | 最多 6 行 × 80 字 | 只在你游戏在线时注入 |

压测（`tools/bench_memory.py`）：投喂 2 万条消息后，`BridgeState` 只占 **134.9 KiB**，
出站队列停在 100、摘要停在 16、快照 3 个；1 MiB 无换行日志的待处理缓冲被压到 256 KiB。

## 排错

| 现象 | 处理 |
| --- | --- |
| 打 `#xxx` 没反应 | 是否装了 1.1.0 的模组；`config/kiramc.json` 里 `trigger_prefix` 是否被改过 |
| 打 `#xxx` 反而发到世界聊天 | 模组配置 `trigger_cancel=false`（这是“也发给服务器”的开关） |
| 游戏里提示未连接 | KiraAI 在跑吗；端口是否一致；端口被占用就换端口 |
| 有文字没声音 | 默认 TTS 是否启用；插件页 `tts` 是否 true；音量/MCI 错误见日志 |
| 按住 V 没反应 | 键位冲突（控制→按键绑定→KiraAI MC Bridge）；麦克风权限 |
| 语音识别失败 | 默认 STT 是否可用；录音需 16bit PCM（模组已按此录） |
| 她的回复太碎/太长 | 调 `max_chat_chars` |

## 安全与隐私

- 默认只监听 `127.0.0.1`，可用 `token`（请求头 `X-Kira-Token`）再加一道锁。
- 不探测游戏进程/窗口、不读写游戏内存；模组只走 HTTP，KiraAI 没开就退避重连。
- 日志兜底是只读文件；她的话由插件生成，不写回游戏日志。
- `#` 与 `/kira` 在客户端被拦截，不会真发给服务器，不需要 OP。

## 版本适配（通用所有 MC 版本）

插件与协议完全与版本无关；只有模组需要按版本编译：

1. 复制 `_kiramc_build/src/v1_20_1` → `src/vX_Y`，用该版本 SRG jar 重新 `javap` 确认方法名：
   聊天事件 `ClientChatReceivedEvent`、`Gui.m_93076_()` + `ChatComponent.m_93785_()`、
   1.21/NeoForge 的命名空间与事件总线；
2. `build.ps1` 的 `$VersionMap` 加一行（SRG jar、Forge 依赖、mods 目录、产物名）；
3. `.\build.ps1 -McVersion <版本> -Test -Install`。

`src/common/kiramc`（HTTP/配置/WAV）不用改。

## 变更记录

### 1.9.4
- 主动说话分场景：**游戏内 60 秒**一次；**不在 MC 时 1–2 小时随机**。
- 非游戏触发概率可调（默认 50%），未命中就跳过，避免她发完一直干等。
- 游戏开/关会重置计时，不会沿用上一场景的长间隔。

### 1.8.5
- App 拦截改成“按会话 + 游戏回合”精确判断：只拦游戏回合产生的回复，其他会话/非游戏回合不受影响。
- 仍是“模组 30 秒内有心跳”才生效，关掉 MC 自动放行。

### 1.8.4
- 防误挡：拦截条件改为“模组 30 秒内还有心跳”，并给拦截加 120 秒上限；关掉 MC 后主动回复会正常推 App。

### 1.8.3
- “游戏期间不推 App”改用模组心跳判断：关掉 MC 超过 60 秒后，主动回复会正常推 App，
  不会因为 120 秒宽限继续被拦。

### 1.8.2
- 游戏进行中，她的回复不再推到 App（手机）；会话与记忆仍是同一个统一会话。
  游戏关闭后自动恢复正常推送到 App。

### 1.8.1
- 补全主动互动：附近岩浆、箱子、地上掉落物、宠物在身边、饥饿；清理测试会话记忆。
- 模组同步：Forge 1.7.0 / NeoForge 1.4.0。

### 1.8.0
- 主动互动补全：工具快坏、经验升级、附近刷怪笼、末影人、下雨；模组同步 1.6.0（Forge）/1.3.0（NeoForge）。

### 1.7.1
- 补全主动互动：稀有矿/钓鱼/成就/苦力怕贴脸/挂机/日出/雷雨/下界末地。
- 成就：从系统消息里的“advancement/进度/成就”关键词识别并主动祝贺。

### 1.7.0
- 陪伴互动：附近村庄、钻石矿、怪物成群、低血量、天黑、受伤、死亡时她会主动开口
  （模组 WorldWatcher 上报事件，插件按类型冷却，不会刷屏）。
- 新增开关 `companion_events`（默认开）。
- 模组同步更新：Forge 1.20.1 → 1.4.0，NeoForge 1.21.1 → 1.1.0（`mods/` 里两个 jar 都已替换）。

### 1.6.0
- 她能感知“玩家在做什么”：手持物品、准星指向的方块、疾跑/潜行/游泳/骑乘/睡觉/使用物品、护甲、经验、朝向。
- 系统消息（死亡、成就、上床睡觉等）作为“最近发生”注入，不触发回复。

### 1.5.10
- 游戏聊天过滤 Minecraft 字体不支持的符号（颜文字/emoji → 不再显示成 ?????）；朗读也同步过滤，不再念出怪字符。
- 新增开关 `sanitize_game_text`（默认开）。

### 1.5.9
- 主动说话改为“到点即触发”：每 5 秒检查一次，改间隔立刻生效；被“刚聊过/游戏不在线”跳过时
  30~90 秒后重试，不再傻等一整个周期，也不会因为重载插件“消失很久”。

### 1.5.8
- 游戏在线期间（含主动说话回合）一律注入“专注陪玩”提示，并明确要求把生活日程先放一边；
  修复主动说话时她还提“我三点半要去吃点心”这类出戏内容。

### 1.5.7
- 她更“专心陪玩”：游戏消息后 3 分钟内的回合会注入“现场专注”提示，避免回复成“我在忙别的”。
- 注入内容补充游戏内时间（白天/黄昏/夜晚/清晨），场景描述更具体。

### 1.5.7
- 修复：主动说话（定时/自主）的回复没有显示到游戏、也不朗读的问题。
  主动说话现在带 `kira_mc_auto` 标记，镜像闸门把它当“游戏回合”处理；手机发起的仍不镜像。

### 1.5.7
- 语音识别排障：记录录音时长/峰值/RMS；太小声时自动放大（`stt_auto_amplify`）再识别一次。
- 识别为空时明确提示“可能没录到声音”，录音保留最近 5 个便于排查。

### 1.5.7
- 游戏没开时不再朗读：新增 `tts_only_in_game`（默认开），手机聊天的回复不会在电脑上出声。
- 「我的世界」面板重做：新增快速设置区（朗读/合并/主动说话/指令/日志/判定窗口），改完即时生效。
- 新增 `GET/POST /api/plugin/naihu_minecraft/quick` 接口，供面板读写常用配置。

### 1.5.7
- 修复合并会话“串线”：手机/WebUI 发起的回复不再镜像到游戏、也不在电脑上朗读；
  只有本轮由游戏消息（`#`、按住 V、日志兜底）触发时才回传游戏。
- 新增 `mirror_game_turns_only`（默认开）；关掉则恢复“整个会话都镜像”。

### 1.5.7
- 朗读改为“一轮结束才读”：缓冲本轮所有消息，在 `ON_FINAL_RESULT` 时一次合成播放，
  即使她一条回复被拆成多条消息（核心间隔 1.5~3.5 秒）也只播一个音频。
- `tts_merge_window` 语义变为兜底窗口（默认 6 秒），设 0 表示恢复逐条朗读。

### 1.5.1
- 修复：一条回复被拆成多条消息时，TTS 会连播好几段音频。新增 `tts_merge_window`（默认 1.5 秒），
  窗口内的连续片段合并成一次朗读。
- 修复：朗读会把 `（…）`、`(…)`、`【…】`、`[…]`、`*…*` 里的动作/神态念出来。新增 `tts_strip_actions`
  （默认开）：只念真正说出口的话，游戏聊天栏仍然保留动作描写。
- 播放改为“上一段放完再放下一条”，避免叠音或互相截断。

### 1.5.0
- 新增 `mc_run_command` 工具：她可以代你执行原版指令，走数据包不占用聊天输入框。
- 指令三重闸门：白名单/黑名单/每分钟限流；模组侧 `commands_enabled` + 每分钟上限二次校验。
- 新增「一键推荐配置」：页面按钮 / `POST /api/plugin/naihu_minecraft/setup`，并自动探测 `.minecraft` 日志路径
  （%APPDATA%、用户目录、各盘符两层内的 .minecraft）。
- 配置收敛：新增「快速上手」段；高级项（会话/主动说话/聊天/日志）默认折叠；日志兜底默认开启。
- 模组 1.2.0：新增 `command` 通道（`m_246979_` 无签名指令包，失败回退 `m_246623_`），
  本地回显 `[Kira] 执行 /…`，带每分钟指令上限。

### 1.3.0
- 新增「定时主动说话」：间隔按秒可调（5 秒 ~ 数小时），带随机抖动、只在游戏内、刚聊过不抢话。
- 内存与存储瘦身：outbound/游戏状态改 `slots`；队列/摘要/去重/快照/日志缓冲全部有界；
  文本截断；TTS 音频只留 8 个、录音识别完即删；提示词注入限行限长。
- 新增压测脚本 `tools/bench_memory.py`（2 万条消息后仍 134.9 KiB）。

### 1.2.0
- 新增「会话合并」：游戏消息默认并入统一会话（同一份上下文与记忆），她的回复镜像回游戏聊天栏并朗读。
- 新增配置段 `section_session`（`session_mode` / `merge_into` / `mirror_reply_to_game` / `mirror_window_seconds`）。
- 日志监听补充 `last_line_ts`，用于判断“最近是否在游戏里”。

### 1.1.0
- 新增聊天框 `#` 触发：`#` + 文字直接找她，默认拦截不发服务器（全角 `＃` 也认）。
- 进世界提示、`/kira help` 补充 `#` 用法；模组文档与版本号同步。
- 她的回复仍然是「聊天栏文字 + 全局默认 TTS 语音」一起（1.0.0 起就是这个行为）。

### 1.0.0
- 插件 + Forge 1.20.1 模组首发：聊天双向、聊天栏显示、TTS 朗读、按住 V 语音输入、游戏状态上下文。
- 日志兜底通道（任意版本可用）。
- 适配器会话 `mc:gm:<世界>`；工具 `mc_game_state`、`mc_say`；WebUI 状态页。