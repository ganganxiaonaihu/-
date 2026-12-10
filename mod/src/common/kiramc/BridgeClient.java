package kiramc;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

/**
 * 与 KiraAI 的 kira_mc 插件通信的 HTTP 客户端。
 *
 * <p>只依赖 JDK + Gson，不引用任何 net.minecraft 类，因此可以被所有 MC 版本复用。
 * 连接策略是“不断重试”，不做任何游戏进程探测：KiraAI 没开就安静地退避重连，
 * 开了就自动恢复，不会因为启动顺序把她弄掉线。
 */
public final class BridgeClient {

    /** 收到她的话时回调（在工作线程里调用，调用方负责切回主线程）。
     *  kind == "command" 表示这是一条要执行的指令，而不是聊天文本。 */
    public interface MessageSink {
        void onMessage(String text, String style, String kind);
    }

    private static final Logger LOG = LogManager.getLogger("kiramc");
    private static final AtomicLong THREAD_SEQ = new AtomicLong();

    private final BridgeConfig config;
    private final BlockingQueue<JsonObject> outbox = new LinkedBlockingQueue<>();
    private final AtomicLong cursor = new AtomicLong(0L);

    private volatile boolean running;
    private volatile boolean connected;
    private volatile boolean everConnected;
    private volatile String pendingState;
    private volatile String lastError = "";
    private volatile String playerName = "";
    private volatile MessageSink sink;
    private volatile long lastStateAt;

    private Thread senderThread;
    private Thread pollThread;

    public BridgeClient(BridgeConfig config) {
        this.config = config;
    }

    public void setMessageSink(MessageSink sink) {
        this.sink = sink;
    }

    public void setPlayerName(String name) {
        if (name != null && !name.isEmpty()) {
            this.playerName = name;
        }
    }

    public boolean isConnected() {
        return connected;
    }

    public boolean wasEverConnected() {
        return everConnected;
    }

    public synchronized void start() {
        if (running) {
            return;
        }
        running = true;
        senderThread = new Thread(this::senderLoop, "kiramc-sender-" + THREAD_SEQ.incrementAndGet());
        pollThread = new Thread(this::pollLoop, "kiramc-poll-" + THREAD_SEQ.incrementAndGet());
        senderThread.setDaemon(true);
        pollThread.setDaemon(true);
        senderThread.start();
        pollThread.start();
        if (config.debug) {
            LOG.info("[kiramc] bridge started -> " + config.host + ":" + config.port);
        }
    }

    public synchronized void stop() {
        running = false;
        if (senderThread != null) {
            senderThread.interrupt();
        }
        if (pollThread != null) {
            pollThread.interrupt();
        }
        senderThread = null;
        pollThread = null;
    }

    // ------------------------------------------------------------------ 上行
    public void postChat(String player, String text, boolean addressed, String world) {
        JsonObject payload = new JsonObject();
        payload.addProperty("player", player == null ? "" : player);
        payload.addProperty("kind", "chat");
        payload.addProperty("text", text == null ? "" : text);
        payload.addProperty("ts", System.currentTimeMillis() / 1000.0);
        payload.addProperty("addressed", addressed);
        if (world != null && !world.isEmpty()) {
            payload.addProperty("world", world);
        }
        outbox.offer(payload);
    }

    public void postSystem(String text, String world) {
        JsonObject payload = new JsonObject();
        payload.addProperty("player", "");
        payload.addProperty("kind", "system");
        payload.addProperty("text", text == null ? "" : text);
        payload.addProperty("ts", System.currentTimeMillis() / 1000.0);
        payload.addProperty("addressed", true);
        if (world != null && !world.isEmpty()) {
            payload.addProperty("world", world);
        }
        outbox.offer(payload);
    }

    /** 游戏事件（附近村庄/钻石/危险等），插件据此决定是否主动互动。 */
    public void postEvent(String type, String text, String world) {
        JsonObject payload = new JsonObject();
        payload.addProperty("player", playerName == null ? "" : playerName);
        payload.addProperty("kind", "event");
        payload.addProperty("event", type == null ? "" : type);
        payload.addProperty("text", text == null ? "" : text);
        payload.addProperty("ts", System.currentTimeMillis() / 1000.0);
        payload.addProperty("addressed", true);
        if (world != null && !world.isEmpty()) {
            payload.addProperty("world", world);
        }
        outbox.offer(payload);
    }

    public void postState(JsonObject state) {
        if (state == null) {
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastStateAt < 2000L && pendingState != null) {
            return; // 心跳太密时只保留最新一条
        }
        lastStateAt = now;
        pendingState = state.toString();
    }

    /** 同步上传 WAV 并等待识别文本；失败返回 null。 */
    public String postVoice(byte[] wav, String player) {
        if (wav == null || wav.length == 0) {
            return null;
        }
        try {
            String path = "/v1/voice?player=" + encode(player == null ? "" : player);
            JsonObject resp = send("POST", path, wav, "application/octet-stream", 90);
            if (resp.has("ok") && resp.get("ok").getAsBoolean()) {
                markConnected();
                return resp.has("text") ? resp.get("text").getAsString() : "";
            }
            return null;
        } catch (Exception ex) {
            markDisconnected(ex);
            return null;
        }
    }

    // ------------------------------------------------------------------ 内部线程
    private void senderLoop() {
        JsonObject pending = null;
        while (running) {
            try {
                if (pending == null) {
                    pending = outbox.poll(400, TimeUnit.MILLISECONDS);
                }
                String state = pendingState;
                if (state != null) {
                    pendingState = null;
                    try {
                        send("POST", "/v1/state", state.getBytes(StandardCharsets.UTF_8),
                                "application/json; charset=utf-8", 10);
                        markConnected();
                    } catch (Exception ex) {
                        pendingState = state; // 下一轮再试
                        markDisconnected(ex);
                    }
                }
                if (pending == null) {
                    continue;
                }
                JsonObject payload = pending;
                send("POST", "/v1/ingest",
                        payload.toString().getBytes(StandardCharsets.UTF_8),
                        "application/json; charset=utf-8", 15);
                markConnected();
                pending = null;
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            } catch (Exception ex) {
                markDisconnected(ex);
                sleepQuietly(1200);
            }
        }
    }

    private void pollLoop() {
        int failures = 0;
        while (running) {
            try {
                String path = "/v1/poll?since=" + cursor.get()
                        + "&player=" + encode(playerName)
                        + "&wait=" + Math.max(0, config.poll_wait);
                long startedAt = System.currentTimeMillis();
                JsonObject resp = send("GET", path, null, null, config.poll_wait + 20);
                failures = 0;
                markConnected();
                if (System.currentTimeMillis() - startedAt < 250L) {
                    sleepQuietly(200L); // 服务端没长轮询时别空转
                }
                if (resp.has("cursor") && !resp.get("cursor").isJsonNull()) {
                    cursor.set(resp.get("cursor").getAsLong());
                }
                JsonElement messages = resp.get("messages");
                if (messages != null && messages.isJsonArray()) {
                    JsonArray array = messages.getAsJsonArray();
                    for (JsonElement element : array) {
                        if (!element.isJsonObject()) {
                            continue;
                        }
                        JsonObject message = element.getAsJsonObject();
                        String text = message.has("text") ? message.get("text").getAsString() : "";
                        String style = message.has("style") ? message.get("style").getAsString() : "kira";
                        String kind = message.has("kind") ? message.get("kind").getAsString() : "say";
                        MessageSink current = sink;
                        if (current != null && !text.isEmpty()) {
                            current.onMessage(text, style, kind);
                        }
                    }
                }
            } catch (Exception ex) {
                if (!running) {
                    return;
                }
                failures++;
                markDisconnected(ex);
                sleepQuietly(Math.min(30, failures) * 1000L);
            }
        }
    }

    // ------------------------------------------------------------------ HTTP
    private HttpURLConnection open(String path, int timeoutSec) throws IOException {
        URL url = new URL("http", config.host, config.port, path);
        HttpURLConnection connection = (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
        connection.setConnectTimeout(4000);
        connection.setReadTimeout(Math.max(5, timeoutSec) * 1000);
        connection.setUseCaches(false);
        connection.setRequestProperty("Accept", "application/json");
        if (config.token != null && !config.token.isEmpty()) {
            connection.setRequestProperty("X-Kira-Token", config.token);
        }
        return connection;
    }

    private JsonObject send(String method, String path, byte[] body, String contentType, int timeoutSec)
            throws IOException {
        HttpURLConnection connection = open(path, timeoutSec);
        try {
            connection.setRequestMethod(method);
            if (body != null) {
                connection.setDoOutput(true);
                if (contentType != null) {
                    connection.setRequestProperty("Content-Type", contentType);
                }
                connection.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = connection.getOutputStream()) {
                    out.write(body);
                }
            }
            int code = connection.getResponseCode();
            InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            String text = readAll(stream);
            if (code >= 400) {
                throw new IOException("HTTP " + code + (text.isEmpty() ? "" : (": " + trim(text))));
            }
            if (text.isEmpty()) {
                return new JsonObject();
            }
            JsonElement parsed = JsonParser.parseString(text);
            return parsed.isJsonObject() ? parsed.getAsJsonObject() : new JsonObject();
        } finally {
            connection.disconnect();
        }
    }

    private static String readAll(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        try (InputStream in = stream) {
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            int read;
            while ((read = in.read(chunk)) != -1) {
                buffer.write(chunk, 0, read);
            }
            return buffer.toString(StandardCharsets.UTF_8.name());
        }
    }

    private static String trim(String text) {
        String value = text.replace('\n', ' ').trim();
        return value.length() > 200 ? value.substring(0, 200) + "…" : value;
    }

    private static String encode(String value) {
        try {
            return URLEncoder.encode(value == null ? "" : value, "UTF-8");
        } catch (Exception ex) {
            return "";
        }
    }

    private void markConnected() {
        if (!connected) {
            connected = true;
            if (everConnected) {
                LOG.info("[kiramc] 已重新连上 KiraAI");
            } else {
                LOG.info("[kiramc] 已连上 KiraAI (" + config.host + ":" + config.port + ")");
            }
            everConnected = true;
        }
    }

    private void markDisconnected(Exception ex) {
        String message = ex == null ? "" : (ex.getClass().getSimpleName() + ": " + ex.getMessage());
        boolean changed = connected || !message.equals(lastError);
        connected = false;
        lastError = message;
        if (changed && config.debug) {
            LOG.info("[kiramc] 连接中断，自动重试中 ({})", message);
        }
    }

    private static void sleepQuietly(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    public String statusText() {
        return "connected=" + connected
                + ", cursor=" + cursor.get()
                + ", queue=" + outbox.size()
                + (lastError.isEmpty() ? "" : (", lastError=" + lastError));
    }
}
