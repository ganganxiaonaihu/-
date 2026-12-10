package kiramc;

import net.minecraft.client.Minecraft;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.network.chat.Component;
import net.minecraftforge.client.event.ClientChatEvent;
import net.minecraftforge.client.event.ClientChatReceivedEvent;
import net.minecraftforge.eventbus.api.SubscribeEvent;

import java.util.ArrayDeque;
import java.util.Deque;

/**
 * 聊天桥：游戏聊天 → KiraAI；KiraAI 的话 → 聊天栏。
 *
 * <p>同时接管 /kira 指令（用 ClientChatEvent 拦截，不真发给服务器，所以不吃服务器权限）。
 */
public final class ChatHook {

    private final BridgeConfig config;
    private final BridgeClient bridge;
    private final Deque<String> shown = new ArrayDeque<>();
    private final Deque<Long> commandTimes = new ArrayDeque<>();
    private volatile VoiceCapture voice;

    public ChatHook(BridgeConfig config, BridgeClient bridge) {
        this.config = config;
        this.bridge = bridge;
    }

    public void setVoice(VoiceCapture voice) {
        this.voice = voice;
    }

    // ------------------------------------------------------------------ 上行
    @SubscribeEvent
    public void onChatReceived(ClientChatReceivedEvent event) {
        try {
            String plain = event.getMessage().getString();
            if (plain == null || plain.isEmpty()) {
                return;
            }
            if (event.isSystem()) {
                if (config.relay_system_chat) {
                    bridge.postSystem(plain, worldId());
                }
                return;
            }
            String name = "";
            String text = plain;
            int close = plain.indexOf('>');
            if (plain.charAt(0) == '<' && close > 1) {
                name = plain.substring(1, close).trim();
                text = plain.substring(close + 1).trim();
            }
            if (text.isEmpty()) {
                return;
            }
            if (name.isEmpty()) {
                name = playerName();
            }
            if (isShown(text)) {
                return; // 自己刚显示过的内容不回流
            }
            bridge.postChat(name, text, isAddressed(text), worldId());
        } catch (Throwable ignored) {
            // 聊天解析绝不能影响游戏
        }
    }

    private boolean isAddressed(String text) {
        String lower = text.toLowerCase();
        String bot = config.bot_name.toLowerCase();
        return lower.startsWith(bot) || lower.contains("@" + bot) || lower.startsWith("kira");
    }

    private boolean isShown(String text) {
        synchronized (shown) {
            return shown.contains(text);
        }
    }

    private void remember(String text) {
        synchronized (shown) {
            shown.addLast(text);
            while (shown.size() > 24) {
                shown.removeFirst();
            }
        }
    }

    // ------------------------------------------------------------------ /kira
    @SubscribeEvent
    public void onClientChat(ClientChatEvent event) {
        try {
            String raw = event.getMessage();
            if (raw == null) {
                return;
            }
            String message = raw.trim();

            // ① 聊天框直接找她：# + 要说的话（全角 ＃ 也认）
            String trigger = config.trigger_prefix == null ? "#" : config.trigger_prefix.trim();
            String normalized = message.replace('\uFF03', '#');
            if (!trigger.isEmpty() && normalized.startsWith(trigger)) {
                String said = normalized.substring(trigger.length()).trim();
                if (config.trigger_cancel) {
                    event.setCanceled(true);
                } else {
                    remember(message); // 不拦截时，服务器会把这句回显成聊天，别重复触发
                }
                if (said.isEmpty()) {
                    show("§7在 " + trigger + " 后面写要跟她说的话，例如 " + trigger + "我在矿洞迷路了");
                    return;
                }
                show("§7[你] §f" + said);
                bridge.postChat(playerName(), said, true, worldId());
                return;
            }

            String lower = message.toLowerCase();
            String rest;
            if (lower.startsWith("/kira")) {
                rest = message.substring(5).trim();
            } else if (lower.startsWith("@kira")) {
                rest = message.substring(5).trim();
            } else {
                return;
            }
            event.setCanceled(true);

            if (rest.isEmpty()) {
                show("§7用法：" + trigger + "<要说的话>　/kira status　/kira reconnect　/kira voice");
                return;
            }
            String command = rest.toLowerCase();
            if (command.equals("help")) {
                show("§7" + trigger + "<话> 和她说 · status 连接状态 · reconnect 重连 · voice 录音 · mic 看麦克风");
                return;
            }
            if (command.equals("status")) {
                show("§7[KiraAI] " + bridge.statusText());
                return;
            }
            if (command.equals("reconnect")) {
                bridge.stop();
                bridge.start();
                show("§d[Kira] 正在重连…");
                return;
            }
            if (command.equals("mic")) {
                VoiceCapture capture = voice;
                show("§7[Kira] 麦克风：" + (capture == null ? "语音模块不可用" : capture.describeMic()));
                return;
            }
            if (command.equals("voice")) {
                VoiceCapture capture = voice;
                if (capture == null) {
                    show("§c[Kira] 语音模块不可用");
                } else {
                    capture.toggle();
                }
                return;
            }
            show("§7[你] §f" + rest);
            bridge.postChat(playerName(), rest, true, worldId());
        } catch (Throwable ignored) {
            // 指令处理异常不能影响游戏
        }
    }

    // ------------------------------------------------------------------ 下行分发
    /** kind=command 走指令通道，其余显示在聊天栏。 */
    public void handleOutbound(String text, String style, String kind) {
        if (text == null || text.isEmpty()) {
            return;
        }
        if ("command".equals(kind)) {
            runCommand(text);
        } else {
            displayKira(text, style);
        }
    }

    /** 以玩家的身份发一条原版指令：直接走数据包，不打开/占用聊天输入框。 */
    public void runCommand(String raw) {
        String command = raw == null ? "" : raw.trim();
        while (command.startsWith("/")) {
            command = command.substring(1).trim();
        }
        if (command.isEmpty()) {
            return;
        }
        if (!config.commands_enabled) {
            show("§c[Kira] 指令执行已在 config/kiramc.json 里关闭");
            return;
        }
        long now = System.currentTimeMillis();
        while (!commandTimes.isEmpty() && now - commandTimes.peekFirst() > 60_000L) {
            commandTimes.pollFirst();
        }
        if (commandTimes.size() >= Math.max(1, config.command_max_per_minute)) {
            show("§c[Kira] 指令太频繁，已拦截");
            return;
        }
        commandTimes.addLast(now);
        final String payload = command;

        Minecraft minecraft = Minecraft.m_91087_();
        if (minecraft == null) {
            return;
        }
        minecraft.execute(() -> {
            try {
                net.minecraft.client.multiplayer.ClientPacketListener connection = minecraft.m_91403_();
                if (connection == null) {
                    show("§c[Kira] 还没进世界，指令没发出去");
                    return;
                }
                show("§7[Kira] 执行 /" + payload);
                boolean sent = connection.m_246979_(payload);
                if (!sent) {
                    connection.m_246623_(payload);
                }
            } catch (Throwable error) {
                show("§c[Kira] 指令发送失败：" + error.getClass().getSimpleName());
            }
        });
    }

    // ------------------------------------------------------------------ 显示
    /** 显示一条 KiraAI 的话（必须切回主线程）。 */
    public void displayKira(String text, String style) {
        if (text == null || text.isEmpty()) {
            return;
        }
        remember(text);
        String prefix = config.show_prefix ? ("§d" + config.prefix + "§r ") : "§d";
        String color = "action".equals(style) ? "§7§o" : "";
        show(prefix + color + text);
    }

    /** 在本地聊天栏显示一行（不会发到服务器）。 */
    public void show(String text) {
        if (text == null || text.isEmpty()) {
            return;
        }
        Minecraft minecraft = Minecraft.m_91087_();
        if (minecraft == null) {
            return;
        }
        minecraft.execute(() -> {
            try {
                if (minecraft.f_91065_ != null) {
                    minecraft.f_91065_.m_93076_().m_93785_(Component.m_237113_(text));
                }
            } catch (Throwable ignored) {
            }
        });
    }

    // ------------------------------------------------------------------ 工具
    public String playerName() {
        Minecraft minecraft = Minecraft.m_91087_();
        if (minecraft == null || minecraft.f_91074_ == null) {
            return "";
        }
        try {
            return minecraft.f_91074_.m_7755_().getString();
        } catch (Throwable ignored) {
            return "";
        }
    }

    public String worldId() {
        Minecraft minecraft = Minecraft.m_91087_();
        if (minecraft == null || minecraft.f_91073_ == null) {
            return "";
        }
        try {
            return minecraft.f_91073_.m_46472_().m_135782_().toString();
        } catch (Throwable ignored) {
            return "";
        }
    }

    public static String nameOf(LocalPlayer player) {
        if (player == null) {
            return "";
        }
        try {
            return player.m_7755_().getString();
        } catch (Throwable ignored) {
            return "";
        }
    }
}
