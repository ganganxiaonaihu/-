import com.google.gson.JsonObject;
import kiramc.BridgeClient;
import kiramc.BridgeConfig;
import kiramc.WavUtil;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** 用真 BridgeClient 对 FakeServer 做冒烟，验证 HTTP 契约与重连逻辑。 */
public final class TestHttp {

    public static void main(String[] args) throws Exception {
        String host = args.length > 0 ? args[0] : "127.0.0.1";
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 18766;

        BridgeConfig config = new BridgeConfig();
        config.host = host;
        config.port = port;
        config.poll_wait = 2;
        config.state_interval_ticks = 20;
        config.debug = true;

        final CountDownLatch messageLatch = new CountDownLatch(1);
        final String[] received = new String[]{null};

        BridgeClient client = new BridgeClient(config);
        client.setMessageSink((text, style, kind) -> {
            received[0] = text;
            messageLatch.countDown();
        });
        client.setPlayerName("Steve");
        client.start();

        long deadline = System.currentTimeMillis() + 8000L;
        while (!client.isConnected() && System.currentTimeMillis() < deadline) {
            Thread.sleep(200L);
        }
        check(client.isConnected(), "connect to fake plugin");

        JsonObject state = new JsonObject();
        state.addProperty("player", "Steve");
        state.addProperty("hp", 20.0);
        state.addProperty("dim", "minecraft:overworld");
        client.postState(state);

        client.postChat("Steve", "测试消息", false, "minecraft:overworld");
        client.postSystem("Steve fell from a high place", "minecraft:overworld");
        Thread.sleep(2000L);

        String debug = get(host, port, "/v1/debug");
        check(debug.contains("测试消息"), "ingest uplink: " + shortText(debug));
        check(debug.contains("fell from a high place"), "system uplink");
        check(debug.contains("minecraft:overworld"), "state heartbeat");

        check(messageLatch.await(8, TimeUnit.SECONDS), "poll received her line");
        check("你好呀".equals(received[0]), "poll text: " + received[0]);

        String transcript = client.postVoice(WavUtil.silentWav(0.2), "Steve");
        check("假识别".equals(transcript), "voice upload/transcript: " + transcript);

        client.stop();
        System.out.println("ALL PASS");
    }

    private static void check(boolean condition, String label) {
        if (condition) {
            System.out.println("PASS " + label);
        } else {
            System.out.println("FAIL " + label);
            System.exit(1);
        }
    }

    private static String shortText(String value) {
        return value.length() > 400 ? value.substring(0, 400) + "..." : value;
    }

    private static String get(String host, int port, String path) throws Exception {
        URL url = new URL("http", host, port, path);
        HttpURLConnection connection = (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
        connection.setConnectTimeout(3000);
        connection.setReadTimeout(5000);
        try {
            int code = connection.getResponseCode();
            InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            if (stream != null) {
                try (InputStream in = stream) {
                    byte[] chunk = new byte[4096];
                    int read;
                    while ((read = in.read(chunk)) != -1) {
                        buffer.write(chunk, 0, read);
                    }
                }
            }
            return buffer.toString(StandardCharsets.UTF_8.name());
        } finally {
            connection.disconnect();
        }
    }
}
