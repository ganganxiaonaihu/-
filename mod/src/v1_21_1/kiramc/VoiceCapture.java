package kiramc;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import javax.sound.sampled.AudioFormat;
import javax.sound.sampled.AudioSystem;
import javax.sound.sampled.DataLine;
import javax.sound.sampled.Mixer;
import javax.sound.sampled.TargetDataLine;
import java.io.ByteArrayOutputStream;

/**
 * 按住说话的录音器：16kHz / 16bit / 单声道 PCM，松开后封成 WAV 交给插件做识别。
 *
 * <p>录音与上传都在后台线程，绝不阻塞主线程。
 * 会自动挑一个有声音的输入设备（Windows 默认输入设备经常是静音的虚拟声卡）。
 */
public final class VoiceCapture {

    private static final Logger LOG = LogManager.getLogger("kiramc");

    private final BridgeConfig config;
    private final BridgeClient bridge;
    private final ChatHook chat;

    private volatile boolean recording;
    private volatile boolean stopRequested;
    private TargetDataLine line;
    private Thread reader;
    private ByteArrayOutputStream pcm;
    private long startedAt;
    private String chosenDevice = "";

    public VoiceCapture(BridgeConfig config, BridgeClient bridge, ChatHook chat) {
        this.config = config;
        this.bridge = bridge;
        this.chat = chat;
    }

    public boolean isRecording() {
        return recording;
    }

    /** 当前使用的录音设备描述（给 /kira mic 用）。 */
    public String describeMic() {
        if (!chosenDevice.isEmpty()) {
            return chosenDevice;
        }
        AudioFormat format = new AudioFormat(
                WavUtil.SAMPLE_RATE, WavUtil.SAMPLE_BITS, WavUtil.CHANNELS, true, false);
        try {
            DataLine.Info info = new DataLine.Info(TargetDataLine.class, format);
            if (!AudioSystem.isLineSupported(info)) {
                return "不支持 16kHz/16bit/单声道（检查系统麦克风）";
            }
            TargetDataLine probe = (TargetDataLine) AudioSystem.getLine(info);
            return probe.getLineInfo().toString();
        } catch (Throwable error) {
            return "获取麦克风失败：" + error.getClass().getSimpleName();
        }
    }

    public synchronized void toggle() {
        if (recording) {
            stopAndSend();
        } else {
            start();
        }
    }

    public synchronized void start() {
        if (!config.voice_enabled || recording) {
            return;
        }
        AudioFormat format = new AudioFormat(
                WavUtil.SAMPLE_RATE, WavUtil.SAMPLE_BITS, WavUtil.CHANNELS, true, false);
        try {
            TargetDataLine selected = pickLine(format);
            if (selected == null) {
                chat.show("§c[Kira] 找不到可用的麦克风");
                return;
            }
            line = selected;
            line.open(format);
            line.start();
        } catch (Throwable error) {
            line = null;
            LOG.warn("[kiramc] 打开麦克风失败", error);
            chat.show("§c[Kira] 打开麦克风失败：" + error.getClass().getSimpleName());
            return;
        }
        pcm = new ByteArrayOutputStream();
        stopRequested = false;
        recording = true;
        startedAt = System.currentTimeMillis();
        reader = new Thread(this::readLoop, "kiramc-voice-reader");
        reader.setDaemon(true);
        reader.start();
        LOG.info("[kiramc] 录音开始：{}Hz/{}bit/{}ch，设备={}",
                (int) WavUtil.SAMPLE_RATE, WavUtil.SAMPLE_BITS, WavUtil.CHANNELS, chosenDevice);
        chat.show("§d[Kira] 🎤 正在听（" + shortDevice() + "）…松开 V 发送");
    }

    private String shortDevice() {
        String name = chosenDevice;
        if (name == null || name.isEmpty()) {
            return "默认设备";
        }
        return name.length() > 18 ? name.substring(0, 18) + "…" : name;
    }

    /**
     * 选输入设备：优先配置里指定的名字；否则逐个试录 250ms，挑峰值最高的。
     * Windows 默认输入设备经常是“立体声混音/Iriun 虚拟麦克风”之类没声音的设备。
     */
    private TargetDataLine pickLine(AudioFormat format) {
        DataLine.Info info = new DataLine.Info(TargetDataLine.class, format);
        String wanted = config.voice_device == null ? "" : config.voice_device.trim().toLowerCase();
        Mixer.Info[] mixers = AudioSystem.getMixerInfo();

        if (!wanted.isEmpty()) {
            TargetDataLine configured = openByName(mixers, info, wanted);
            if (configured != null) {
                return configured;
            }
            LOG.warn("[kiramc] 配置的麦克风不存在：{}", config.voice_device);
        }

        // 上一次自动选中的设备优先复用，避免每次都要探测
        if (!chosenDevice.isEmpty()) {
            TargetDataLine cached = openByName(mixers, info, chosenDevice.toLowerCase());
            if (cached != null) {
                return cached;
            }
        }

        TargetDataLine best = null;
        double bestRms = -1.0;
        for (Mixer.Info mixerInfo : mixers) {
            try {
                Mixer mixer = AudioSystem.getMixer(mixerInfo);
                if (!mixer.isLineSupported(info)) {
                    continue;
                }
                double rms;
                try (TargetDataLine probe = (TargetDataLine) mixer.getLine(info)) {
                    probe.open(format);
                    probe.start();
                    byte[] buffer = new byte[3200];
                    long sum = 0;
                    int total = 0;
                    long end = System.currentTimeMillis() + 250;
                    while (System.currentTimeMillis() < end) {
                        int read = probe.read(buffer, 0, buffer.length);
                        if (read <= 0) {
                            continue;
                        }
                        total += read;
                        for (int i = 0; i + 1 < read; i += 2) {
                            short sample = (short) ((buffer[i] & 0xFF) | (buffer[i + 1] << 8));
                            sum += (long) sample * sample;
                        }
                    }
                    probe.stop();
                    rms = total > 0 ? Math.sqrt(sum / (total / 2.0)) : 0.0;
                }
                if (rms > bestRms) {
                    bestRms = rms;
                    chosenDevice = mixerInfo.getName() + " | " + mixerInfo.getDescription();
                    best = (TargetDataLine) AudioSystem.getMixer(mixerInfo).getLine(info);
                }
            } catch (Throwable ignored) {
                // 某个设备打不开就跳过
            }
        }
        if (best != null) {
            LOG.info("[kiramc] 自动选择麦克风：{}（RMS {}）", chosenDevice, String.format("%.1f", bestRms));
            return best;
        }
        try {
            return (TargetDataLine) AudioSystem.getLine(info);
        } catch (Throwable error) {
            return null;
        }
    }

    private TargetDataLine openByName(Mixer.Info[] mixers, DataLine.Info info, String needle) {
        for (Mixer.Info mixerInfo : mixers) {
            String label = (mixerInfo.getName() + " " + mixerInfo.getDescription()).toLowerCase();
            if (!label.contains(needle)) {
                continue;
            }
            try {
                Mixer mixer = AudioSystem.getMixer(mixerInfo);
                if (!mixer.isLineSupported(info)) {
                    continue;
                }
                chosenDevice = mixerInfo.getName() + " | " + mixerInfo.getDescription();
                return (TargetDataLine) mixer.getLine(info);
            } catch (Throwable ignored) {
                // 打开失败继续找
            }
        }
        return null;
    }

    public synchronized void stopAndSend() {
        if (!recording) {
            return;
        }
        recording = false;
        stopRequested = true;
        try {
            if (line != null) {
                line.stop();
                line.close();
            }
        } catch (Throwable ignored) {
        }
        line = null;
        byte[] data = pcm != null ? pcm.toByteArray() : new byte[0];
        pcm = null;
        int bytesPerSecond = (int) (WavUtil.SAMPLE_RATE * WavUtil.CHANNELS * WavUtil.SAMPLE_BITS / 8);
        double seconds = bytesPerSecond > 0 ? data.length / (double) bytesPerSecond : 0.0;
        LOG.info("[kiramc] 录音结束：{} 字节，约 {} 秒", data.length, String.format("%.2f", seconds));
        if (data.length < 3200) { // 少于 0.1 秒当误触
            LOG.warn("[kiramc] 录音太短，丢弃（{} 字节）", data.length);
            chat.show("§7[Kira] 太短了，没发出去");
            return;
        }
        byte[] wav = WavUtil.wrapPcm16k(data);
        chat.show("§7[Kira] 识别中…");
        Thread sender = new Thread(() -> {
            String transcript = bridge.postVoice(wav, chat.playerName());
            if (transcript == null) {
                LOG.warn("[kiramc] 语音上传/识别失败（插件未连上或 STT 不可用）");
                chat.show("§c[Kira] 语音识别失败（检查 KiraAI 是否在运行、STT 是否可用）");
            } else if (transcript.isEmpty()) {
                LOG.info("[kiramc] 识别结果为空（可能没录到声音或太小）");
                chat.show("§7[Kira] 没听清…再说一次？");
            } else {
                LOG.info("[kiramc] 识别结果：{}", transcript);
                chat.show("§7[你·语音] §f" + transcript);
            }
        }, "kiramc-voice-sender");
        sender.setDaemon(true);
        sender.start();
    }

    private void readLoop() {
        byte[] buffer = new byte[3200];
        long maxMillis = Math.max(3, config.voice_max_seconds) * 1000L;
        try {
            while (!stopRequested) {
                TargetDataLine current = line;
                if (current == null) {
                    break;
                }
                int read = current.read(buffer, 0, buffer.length);
                if (read > 0 && pcm != null) {
                    pcm.write(buffer, 0, read);
                }
                if (System.currentTimeMillis() - startedAt > maxMillis) {
                    chat.show("§7[Kira] 到最长录音时间了，自动发送");
                    stopAndSend();
                    break;
                }
            }
        } catch (Throwable ignored) {
            // 录音线程异常不影响游戏
        }
    }
}
