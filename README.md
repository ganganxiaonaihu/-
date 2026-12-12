<div align="center">

# 小奶狐 · Minecraft Connector (`naihu_minecraft`)

Bring Minecraft into KiraAI — she hears your in-game chat, talks back in text and voice, runs commands for you, and reacts to what happens around you.

English | [简体中文](README.zh.md)

</div>

> 🧠 **Framework:** [KiraAI](https://github.com/xxynet/KiraAI) — this is a plugin for KiraAI; install the framework first.
>
> 🧩 **Companion mod:** [kiramc-mod](https://github.com/ganganxiaonaihu/kiramc-mod) — downloads for **Forge 1.20.1** and **NeoForge 1.21.1**.
> The plugin package also ships both jars in its `mods/` folder.

A KiraAI plugin that connects Minecraft to your AI companion:

- type `#` + a message in the Minecraft chat box to talk to her privately;
- her reply is shown in the chat bar **and** spoken with the global default TTS;
- hold `V` to talk (speech is recognized with the global default STT);
- she can run vanilla or mod commands for you without touching the chat box;
- she knows your health, food, dimension, coordinates, weather, held item, what you are looking at, and more;
- she proactively comments on villages, diamonds, creepers, low health, nightfall, advancements, rain, lava, pets, and other events.

## Features

| Feature | Notes |
| --- | --- |
| `#` trigger | `#message` is intercepted by the mod and sent only to her |
| Normal chat | She hears ordinary chat too (can be disabled) |
| Hold-to-talk | Hold `V`, release to send; uses the global default STT |
| TTS replies | Text in chat + local playback with the global default TTS |
| Commands | She can execute vanilla or mod commands via packets (allowlist + rate limit in plugin config) |
| Game state | Health/food/dimension/coords/weather/time/held item/look target/movement state + inventory, effects, nearby mobs, refreshed every 5 s |
| Proactive events | Village, rare ore, pickups, fishing, advancements, creeper, mobs, low HP, hurt, death, AFK, rain, thunder, night, sunrise, nether/end, tool durability, level-up, spawner, enderman, lava, chest, dropped items, pets, hunger |
| Session merging | Game chat can be kept in its own session and compressed into a short memory for your everyday session |
| Log fallback | Without the mod, the plugin can still follow the game through `latest.log` (any MC version, text only) |

## Install

1. Install and enable the **KiraAI** framework.
2. Install this plugin into KiraAI (`naihu_minecraft`), enable it, and open the plugin page.
3. Copy the matching mod from the plugin's `mods/` folder (or from [kiramc-mod releases](https://github.com/ganganxiaonaihu/kiramc-mod/releases/latest)) into your instance's `mods/`:

| Minecraft | Loader | Mod file |
| --- | --- | --- |
| 1.20.1 | Forge 47.x | `kiramc-forge-1.20.1-1.8.1.jar` |
| 1.21.1 | NeoForge 21.1.x | `kiramc-neoforge-1.21.1-1.5.1.jar` |

4. Launch the game. When `[Kira] Connected to KiraAI` appears in chat, enter a world and press `V` or type `#hello`.

A Chinese step-by-step guide is available in [安装教程.md](安装教程.md).

## How to talk to her

| Method | Action | Goes to server? |
| --- | --- | --- |
| Mention in chat (recommended) | `#I'm lost in a cave` + Enter | No (intercepted by the mod) |
| Normal chat | Just type in chat (she replies to everyone by default) | Yes |
| Hold to talk | Hold `V`, speak, release | No |
| Ask for a command | “Set the time to day, please” | No (sent as a command packet) |
| Fallback commands | `/kira status`, `/kira reconnect`, `/kira voice`, `/kira mic` | No |

## Quick configuration

Plugin config is available in the WebUI (plugin page + full config page). Highlights:

| Key | Default | Meaning |
| --- | --- | --- |
| `session_mode` | `merge` | `merge` = join an existing session (`merge_into`); `own_auto` = new `mc:gm:<world>` per world; `own_fixed` = always use `own_session_id` |
| `own_session_id` | empty | Fixed session for `own_fixed`, e.g. `mc:gm:main`; empty falls back to `own_auto` |
| `mc_think_enabled` / `mc_think_model` | `true` / empty | Switch to the chosen LLM while the game is running |
| `mc_think_effort` | `high` | Thinking effort while in game: `none` / `low` / `medium` / `high` / `max` |
| `auto_chat_quiet_start_hour` / `..._end_hour` | `23` / `8` | No proactive chat during this window |
| `auto_chat_in_game_interval_seconds` | `60` | Proactive interval while MC is running |
| `auto_chat_out_game_min_seconds` / `..._max_seconds` | `3600` / `7200` | Random proactive interval outside MC |
| `auto_chat_out_game_chance_percent` | `50` | Chance to actually send outside MC |
| `mirror_game_turns_only` | `true` | Only replies to game-triggered turns are mirrored into the game |
| `tts_enabled` / `tts_only_in_game` | `true` / `true` | TTS on; only speak while the game is running |
| `auto_chat_enabled` / `auto_chat_interval_seconds` | `true` / `300` | Proactive chat interval |
| `auto_chat_only_in_game` | `false` | Proactive chat also works outside the game |
| `companion_events` | `true` | Proactive reactions to in-game events |
| `command_enabled` | `true` | Allow command execution |

Mod config lives in `config/kiramc.json` (`voice_device`, `trigger_prefix`, `relay_system_chat`, …).

> 💡 Clicking **Recommended setup** on the “Minecraft” plugin page (or `POST /api/plugin/naihu_minecraft/setup`) enables voice, session merging, proactive chat, and log fallback, and auto-detects the `.minecraft` log path.

## App / phone behavior

- While the game is running, replies to game-triggered turns stay **in the game only** — they are not pushed to the KiraAI app and do not appear in its history.
- Phone/app conversations keep working normally, and proactive messages are delivered to the app when the game is closed.
- Session and memory remain unified.

## Troubleshooting

- **Voice not recognized:** the mod auto-selects a capture device that actually produces sound; check the game log for `[kiramc] 录音开始 … 设备=…`, or run `/kira mic`.
- **Not connected:** make sure KiraAI is running, the plugin is enabled, and port `18765` is free.
- **No state updates:** the mod only reports while you are inside a world.

## Version

Current plugin version: **1.8.5**. Full changelog (Chinese): [README.zh.md](README.zh.md#变更记录).

## License

MIT.
