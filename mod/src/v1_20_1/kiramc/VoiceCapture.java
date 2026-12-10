package kiramc;

import javax.sound.sampled.AudioFormat;
import javax.sound.sampled.AudioSystem;
import javax.sound.sampled.DataLine;
import javax.sound.sampled.TargetDataLine;
import java.io.ByteArrayOutputStream;

/**
 * 按住说话的录音器：16kHz / 16bit / 单声道 PCM，松开后封成 WAV 交给插件做识别。
 *
 * <p>录音与上传都在后台线程，绝不阻塞主线程。
 */
public final class VoiceCapture {

    private final BridgeConfig config;
    private final BridgeClient bridge;
    private final ChatHook chat;

    private volatile boolean recording;
    private volatile boolean stopRequested;
    private TargetDataLine line;
    private Thread reader;
    private ByteArrayOutputStream pcm;
    private long startedAt;

    public VoiceCapture(BridgeConfig config, BridgeClient bridge, ChatHook chat) {
        this.config = config;
        this.bridge = bridge;
        this.chat = chat;
    }

    public boolean isRecording() {
        return recording;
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
            DataLine.Info info = new DataLine.Info(TargetDataLine.class, format);
            if (!AudioSystem.isLineSupported(info)) {
                chat.show("§c[Kira] 找不到可用的麦克风");
                return;
            }
            line = (TargetDataLine) AudioSystem.getLine(info);
            line.open(format);
            line.start();
        } catch (Throwable error) {
            line = null;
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
        chat.show("§d[Kira] 🎤 正在听…松开 V 发送");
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
        if (data.length < 3200) { // 少于 0.1 秒当误触
            chat.show("§7[Kira] 太短了，没发出去");
            return;
        }
        byte[] wav = WavUtil.wrapPcm16k(data);
        chat.show("§7[Kira] 识别中…");
        Thread sender = new Thread(() -> {
            String transcript = bridge.postVoice(wav, chat.playerName());
            if (transcript == null) {
                chat.show("§c[Kira] 语音识别失败（检查 KiraAI 是否在运行、STT 是否可用）");
            } else if (transcript.isEmpty()) {
                chat.show("§7[Kira] 没听清…再说一次？");
            } else {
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
