package kiramc;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;

import java.io.IOException;
import java.io.Reader;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * 模组配置：<game>/config/kiramc.json。
 *
 * <p>刻意与 Minecraft/Forge API 解耦（只依赖 JDK + Gson），方便其它 MC 版本复用。
 */
public final class BridgeConfig {

    public String host = "127.0.0.1";
    public int port = 18765;
    public String token = "";
    public String bot_name = "Kira";
    public String prefix = "Kira";
    public boolean show_prefix = true;
    public boolean relay_system_chat = false;
    public int poll_wait = 20;
    public int state_interval_ticks = 100;
    public boolean voice_enabled = true;
    public int voice_max_seconds = 30;
    /** 指定录音设备（按名字模糊匹配，比如 Realtek / 麦克风阵列）；留空=自动挑有声音的设备。 */
    public String voice_device = "";
    /** 是否允许执行 KiraAI 下发的指令（插件侧还有白名单，这里是第二道闸）。 */
    public boolean commands_enabled = true;
    /** 模组侧每分钟指令上限。 */
    public int command_max_per_minute = 6;
    /** 聊天框里用这个前缀直接跟她说话（比如 #我在矿洞迷路了）。 */
    public String trigger_prefix = "#";
    /** 命中前缀时是否拦截，不让这条消息发到服务器/世界里。 */
    public boolean trigger_cancel = true;
    public boolean debug = false;

    private static final Gson GSON = new GsonBuilder().setPrettyPrinting().create();

    public static BridgeConfig load(Path file) {
        BridgeConfig config = new BridgeConfig();
        try {
            if (file != null && Files.isRegularFile(file)) {
                try (Reader reader = Files.newBufferedReader(file, StandardCharsets.UTF_8)) {
                    BridgeConfig loaded = GSON.fromJson(reader, BridgeConfig.class);
                    if (loaded != null) {
                        config = loaded;
                    }
                }
            }
        } catch (Exception ignored) {
            // 配置坏了就用默认值，不要因为配置问题让游戏起不来
        }
        config.clamp();
        config.save(file);
        return config;
    }

    public void save(Path file) {
        if (file == null) {
            return;
        }
        try {
            if (file.getParent() != null) {
                Files.createDirectories(file.getParent());
            }
            try (Writer writer = Files.newBufferedWriter(file, StandardCharsets.UTF_8)) {
                GSON.toJson(this, writer);
            }
        } catch (IOException ignored) {
        }
    }

    private void clamp() {
        if (host == null || host.trim().isEmpty()) {
            host = "127.0.0.1";
        }
        if (port <= 0 || port > 65535) {
            port = 18765;
        }
        if (voice_device == null) {
            voice_device = "";
        }
        if (token == null) {
            token = "";
        }
        if (bot_name == null || bot_name.trim().isEmpty()) {
            bot_name = "Kira";
        }
        if (prefix == null || prefix.trim().isEmpty()) {
            prefix = bot_name;
        }
        if (trigger_prefix == null || trigger_prefix.trim().isEmpty()) {
            trigger_prefix = "#";
        }
        poll_wait = Math.max(0, Math.min(poll_wait, 25));
        state_interval_ticks = Math.max(20, state_interval_ticks);
        voice_max_seconds = Math.max(3, Math.min(voice_max_seconds, 120));
        command_max_per_minute = Math.max(1, Math.min(command_max_per_minute, 120));
    }
}
