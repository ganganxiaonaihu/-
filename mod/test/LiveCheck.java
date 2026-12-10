import com.google.gson.JsonObject;
import kiramc.BridgeClient;
import kiramc.BridgeConfig;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * 对真实插件（默认 127.0.0.1:18765）做联调：
 * 先由调用方 POST /api/plugin/kira_mc/test_say 入队一句话，这里验证模组端能轮询到；
 * 再验证状态心跳与系统消息上行。
 */
public final class LiveCheck {

    public static void main(String[] args) throws Exception {
        String host = args.length > 0 ? args[0] : "127.0.0.1";
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 18765;

        BridgeConfig config = new BridgeConfig();
        config.host = host;
        config.port = port;
        config.poll_wait = 5;
        config.debug = true;

        final CountDownLatch latch = new CountDownLatch(1);
        final String[] received = new String[]{null};

        BridgeClient client = new BridgeClient(config);
        client.setMessageSink((text, style, kind) -> {
            received[0] = text;
            latch.countDown();
        });
        client.setPlayerName("Steve");
        client.start();

        long deadline = System.currentTimeMillis() + 8000L;
        while (!client.isConnected() && System.currentTimeMillis() < deadline) {
            Thread.sleep(200L);
        }
        check(client.isConnected(), "connected to real kira_mc bridge");

        JsonObject state = new JsonObject();
        state.addProperty("player", "Steve");
        state.addProperty("hp", 12.5);
        state.addProperty("food", 15);
        state.addProperty("dim", "minecraft:overworld");
        state.addProperty("weather", "clear");
        client.postState(state);
        Thread.sleep(1200L);

        String ping = get(host, port, "/v1/ping");
        check(ping.contains("12.5"), "state heartbeat visible in /v1/ping: " + shortText(ping));

        client.postSystem("live-check-system", "minecraft:overworld");
        Thread.sleep(800L);

        check(latch.await(15, TimeUnit.SECONDS), "poll received her queued line");
        check(received[0] != null && !received[0].isEmpty(), "poll text: " + received[0]);

        client.stop();
        System.out.println("LIVE PASS");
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
        return value.length() > 300 ? value.substring(0, 300) + "..." : value;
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
