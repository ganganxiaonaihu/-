package kiramc;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/** WAV 封装工具（16bit PCM 单声道），与 MC 版本无关。 */
public final class WavUtil {

    public static final float SAMPLE_RATE = 16000f;
    public static final int SAMPLE_BITS = 16;
    public static final int CHANNELS = 1;

    private WavUtil() {
    }

    /** 把裸 PCM 数据封成标准 WAV 字节。 */
    public static byte[] wrapPcm(byte[] pcm, float sampleRate, int channels, int bits) {
        byte[] data = pcm == null ? new byte[0] : pcm;
        int byteRate = (int) (sampleRate * channels * bits / 8);
        int blockAlign = channels * bits / 8;

        ByteBuffer buffer = ByteBuffer.allocate(44 + data.length).order(ByteOrder.LITTLE_ENDIAN);
        buffer.put("RIFF".getBytes());
        buffer.putInt(36 + data.length);
        buffer.put("WAVE".getBytes());
        buffer.put("fmt ".getBytes());
        buffer.putInt(16);
        buffer.putShort((short) 1); // PCM
        buffer.putShort((short) channels);
        buffer.putInt((int) sampleRate);
        buffer.putInt(byteRate);
        buffer.putShort((short) blockAlign);
        buffer.putShort((short) bits);
        buffer.put("data".getBytes());
        buffer.putInt(data.length);
        buffer.put(data);
        return buffer.array();
    }

    public static byte[] wrapPcm16k(byte[] pcm) {
        return wrapPcm(pcm, SAMPLE_RATE, CHANNELS, SAMPLE_BITS);
    }

    /** 生成一段静音 WAV，供自测使用。 */
    public static byte[] silentWav(double seconds) {
        int frames = (int) (SAMPLE_RATE * Math.max(0.01, seconds));
        ByteArrayOutputStream pcm = new ByteArrayOutputStream();
        for (int i = 0; i < frames; i++) {
            pcm.write(0);
            pcm.write(0);
        }
        return wrapPcm16k(pcm.toByteArray());
    }
}
