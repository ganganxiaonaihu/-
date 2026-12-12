package kiramc;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.client.Minecraft;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.world.food.FoodData;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraftforge.client.event.RegisterKeyMappingsEvent;
import net.minecraftforge.common.MinecraftForge;
import net.minecraftforge.event.TickEvent;
import net.minecraftforge.eventbus.api.IEventBus;
import net.minecraftforge.eventbus.api.SubscribeEvent;
import net.minecraftforge.fml.common.Mod;
import net.minecraftforge.fml.javafmlmod.FMLJavaModLoadingContext;
import net.minecraftforge.fml.loading.FMLPaths;

import java.nio.file.Path;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

/**
 * Forge 1.20.1 客户端入口：装配 bridge、聊天钩子、语音与心跳。
 *
 * <p>与其它 MC 版本共享 {@code src/common/kiramc} 里的 BridgeClient / BridgeConfig / WavUtil，
 * 换版本时只需要照着本文件（以及 ChatHook/VoiceCapture/KeyBinds）改写 SRG 方法与事件类型。
 */
@Mod(KiraMCMod.MODID)
public final class KiraMCMod {

    public static final String MODID = "kiramc";
    private static final Logger LOG = LogManager.getLogger("kiramc");

    private final BridgeConfig config;
    private final BridgeClient bridge;
    private final ChatHook chat;
    private final VoiceCapture voice;
    private final WorldWatcher watcher;

    private boolean started;
    private int ticks;
    private boolean wasTalking;
    private boolean inWorld;
    private int worldGrace;

    public KiraMCMod() {
        Path configPath = FMLPaths.CONFIGDIR.get().resolve("kiramc.json");
        this.config = BridgeConfig.load(configPath);
        this.bridge = new BridgeClient(config);
        this.chat = new ChatHook(config, bridge);
        this.voice = new VoiceCapture(config, bridge, chat);
        this.chat.setVoice(this.voice);
        this.watcher = new WorldWatcher(config, bridge);

        IEventBus modBus = FMLJavaModLoadingContext.get().getModEventBus();
        modBus.addListener(this::onRegisterKeys);
        MinecraftForge.EVENT_BUS.register(this);
        MinecraftForge.EVENT_BUS.register(this.chat);
        MinecraftForge.EVENT_BUS.register(this.watcher);

        this.bridge.setMessageSink(this.chat::handleOutbound);
        LOG.info("[kiramc] loaded; target " + config.host + ":" + config.port);
    }

    private void onRegisterKeys(RegisterKeyMappingsEvent event) {
        event.register(KeyBinds.TALK);
    }

    @SubscribeEvent
    public void onClientTick(TickEvent.ClientTickEvent event) {
        if (event.phase != TickEvent.Phase.END) {
            return;
        }
        Minecraft minecraft = Minecraft.m_91087_();
        if (minecraft == null) {
            return;
        }
        LocalPlayer player = minecraft.f_91074_;
        if (player == null) {
            inWorld = false;
            return;
        }
        String name = ChatHook.nameOf(player);
        if (!name.isEmpty()) {
            bridge.setPlayerName(name);
        }
        if (!started) {
            started = true;
            bridge.start();
        }
        if (!inWorld) {
            inWorld = true;
            worldGrace = 40; // 进世界后等 2 秒再报连接状态，避免刷屏
        }
        if (worldGrace > 0 && --worldGrace == 0) {
            announce();
        }

        ticks++;
        if (ticks % Math.max(20, config.state_interval_ticks) == 0) {
            bridge.postState(buildState(minecraft, player));
        }
        this.watcher.tick(minecraft, player);

        boolean down = KeyBinds.TALK.m_90857_();
        if (down && !wasTalking) {
            voice.start();
        } else if (!down && wasTalking) {
            voice.stopAndSend();
        }
        wasTalking = down;
    }

    private void announce() {
        String trigger = config.trigger_prefix == null ? "#" : config.trigger_prefix;
        if (bridge.isConnected()) {
            chat.show("§d[Kira] 已连接 KiraAI（" + config.host + ":" + config.port + "）"
                    + "，聊天框打 " + trigger + " + 要说的话，或按住 V 说话");
        } else {
            chat.show("§7[Kira] 未连接 KiraAI，后台自动重试中（/kira reconnect 可手动重连）");
        }
    }

    private JsonObject buildState(Minecraft minecraft, LocalPlayer player) {
        JsonObject state = new JsonObject();
        try {
            String name = ChatHook.nameOf(player);
            if (!name.isEmpty()) {
                state.addProperty("player", name);
            }
            state.addProperty("hp", player.m_21223_());
            state.addProperty("alive", player.m_6084_());
            state.addProperty("x", player.m_20185_());
            state.addProperty("y", player.m_20186_());
            state.addProperty("z", player.m_20189_());
            FoodData food = player.m_36324_();
            if (food != null) {
                state.addProperty("food", food.m_38702_());
            }
            if (minecraft.f_91073_ != null) {
                String dimension = minecraft.f_91073_.m_46472_().m_135782_().toString();
                state.addProperty("dim", dimension);
                state.addProperty("world", dimension);
                state.addProperty("game_time", minecraft.f_91073_.m_46468_());
                state.addProperty("weather", minecraft.f_91073_.m_46470_() ? "rain" : "clear");
            }
            // ---- 玩家在做什么 ----
            ItemStack held = player.m_21205_();
            state.addProperty("held", held.m_41619_() ? "" : held.m_41786_().getString());
            // 背包/快捷栏/护甲/副手：只上报非空物品，插件据此知道她手里和包里有什么
            try {
                Inventory inv = player.m_150109_();
                JsonArray items = new JsonArray();
                int used = 0;
                for (int i = 0; i < inv.m_6643_(); i++) {
                    ItemStack stack = inv.m_8020_(i);
                    if (stack == null || stack.m_41619_()) {
                        continue;
                    }
                    items.add(stack.m_41613_() + "x " + stack.m_41786_().getString());
                    used++;
                }
                state.add("inventory", items);
                state.addProperty("inventory_count", used);
            } catch (Throwable ignored) {
                // 取不到背包就不上报
            }
            try {
                JsonArray effects = new JsonArray();
                for (MobEffectInstance effect : player.m_21220_()) {
                    effects.add(effect.m_19544_().m_19481_() + " " + (effect.m_19564_() + 1) + "级");
                }
                state.add("effects", effects);
            } catch (Throwable ignored) {
                // 取不到效果就不上报
            }
            try {
                AABB box = player.m_20191_().m_82400_(16.0D);
                state.addProperty("nearby_monsters", minecraft.f_91073_.m_45976_(Monster.class, box).size());
                state.addProperty("nearby_entities", minecraft.f_91073_.m_45976_(Mob.class, box).size());
            } catch (Throwable ignored) {
                // 取不到附近实体就不上报
            }
            state.addProperty("armor", player.m_21230_());
            state.addProperty("xp", player.f_36078_);
            state.addProperty("sprint", player.m_20142_());
            state.addProperty("sneak", player.m_6144_());
            state.addProperty("water", player.m_20069_());
            state.addProperty("ground", player.m_20096_());
            state.addProperty("sleep", player.m_5803_());
            boolean using = player.m_6117_();
            state.addProperty("using", using);
            ItemStack useItem = player.m_21211_();
            state.addProperty("using_item", using && !useItem.m_41619_() ? useItem.m_41786_().getString() : "");
            Entity vehicle = player.m_20202_();
            state.addProperty("ride", vehicle != null);
            state.addProperty("yaw", player.m_146908_());
            state.addProperty("pitch", player.m_146909_());
            if (minecraft.f_91073_ != null) {
                try {
                    HitResult hit = player.m_19907_(4.5D, 1.0F, false);
                    if (hit != null && hit.m_6662_() == HitResult.Type.BLOCK) {
                        BlockPos pos = ((BlockHitResult) hit).m_82425_();
                        BlockState target = minecraft.f_91073_.m_8055_(pos);
                        Block block = target.m_60734_();
                        state.addProperty("look", block.m_49954_().getString());
                    }
                } catch (Throwable ignored) {
                    // 看点失败不影响状态上报
                }
            }
        } catch (Throwable ignored) {
            // 取不到的字段就不上报
        }
        return state;
    }
}
