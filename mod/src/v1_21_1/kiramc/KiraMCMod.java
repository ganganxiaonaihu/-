package kiramc;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.client.Minecraft;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.food.FoodData;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.RegisterKeyMappingsEvent;
import net.neoforged.neoforge.common.NeoForge;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import java.nio.file.Path;

/**
 * NeoForge 1.21.1 客户端入口：装配 bridge、聊天钩子、语音与心跳。
 *
 * <p>与其它 MC 版本共享 {@code src/common/kiramc} 里的 BridgeClient / BridgeConfig / WavUtil，
 * 换版本时只需要照着本文件（以及 ChatHook/VoiceCapture/KeyBinds）改写方法名与事件类型。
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

    public KiraMCMod(IEventBus modBus) {
        Path configPath = FMLPaths.CONFIGDIR.get().resolve("kiramc.json");
        this.config = BridgeConfig.load(configPath);
        this.bridge = new BridgeClient(config);
        this.chat = new ChatHook(config, bridge);
        this.voice = new VoiceCapture(config, bridge, chat);
        this.chat.setVoice(this.voice);
        this.watcher = new WorldWatcher(config, bridge);

        modBus.addListener(this::onRegisterKeys);
        NeoForge.EVENT_BUS.register(this);
        NeoForge.EVENT_BUS.register(this.chat);
        NeoForge.EVENT_BUS.register(this.watcher);

        this.bridge.setMessageSink(this.chat::handleOutbound);
        LOG.info("[kiramc] loaded; target " + config.host + ":" + config.port);
    }

    private void onRegisterKeys(RegisterKeyMappingsEvent event) {
        event.register(KeyBinds.TALK);
    }

    @SubscribeEvent
    public void onClientTick(ClientTickEvent.Post event) {
        Minecraft minecraft = Minecraft.getInstance();
        if (minecraft == null) {
            return;
        }
        LocalPlayer player = minecraft.player;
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

        boolean down = KeyBinds.TALK.isDown();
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
            state.addProperty("hp", player.getHealth());
            state.addProperty("alive", player.isAlive());
            state.addProperty("x", player.getX());
            state.addProperty("y", player.getY());
            state.addProperty("z", player.getZ());
            FoodData food = player.getFoodData();
            if (food != null) {
                state.addProperty("food", food.getFoodLevel());
            }
            if (minecraft.level != null) {
                String dimension = minecraft.level.dimension().location().toString();
                state.addProperty("dim", dimension);
                state.addProperty("world", dimension);
                state.addProperty("game_time", minecraft.level.getDayTime());
                state.addProperty("weather", minecraft.level.isRaining() ? "rain" : "clear");
            }
            // ---- 玩家在做什么 ----
            ItemStack held = player.getMainHandItem();
            state.addProperty("held", held.isEmpty() ? "" : held.getHoverName().getString());
            try {
                Inventory inv = player.getInventory();
                JsonArray items = new JsonArray();
                int used = 0;
                for (int i = 0; i < inv.getContainerSize(); i++) {
                    ItemStack stack = inv.getItem(i);
                    if (stack == null || stack.isEmpty()) {
                        continue;
                    }
                    items.add(stack.getCount() + "x " + stack.getHoverName().getString());
                    used++;
                }
                state.add("inventory", items);
                state.addProperty("inventory_count", used);
            } catch (Throwable ignored) {
                // 取不到背包就不上报
            }
            try {
                JsonArray effects = new JsonArray();
                for (MobEffectInstance effect : player.getActiveEffects()) {
                    effects.add(effect.getEffect().value().getDisplayName().getString()
                            + " " + (effect.getAmplifier() + 1) + "级");
                }
                state.add("effects", effects);
            } catch (Throwable ignored) {
                // 取不到效果就不上报
            }
            try {
                AABB box = player.getBoundingBox().inflate(16.0D);
                state.addProperty("nearby_monsters", minecraft.level.getEntitiesOfClass(Monster.class, box).size());
                state.addProperty("nearby_entities", minecraft.level.getEntitiesOfClass(Mob.class, box).size());
            } catch (Throwable ignored) {
                // 取不到附近实体就不上报
            }
            state.addProperty("armor", player.getArmorValue());
            state.addProperty("xp", player.experienceLevel);
            state.addProperty("sprint", player.isSprinting());
            state.addProperty("sneak", player.isShiftKeyDown());
            state.addProperty("water", player.isInWater());
            state.addProperty("ground", player.onGround());
            state.addProperty("sleep", player.isSleeping());
            boolean using = player.isUsingItem();
            state.addProperty("using", using);
            ItemStack useItem = player.getUseItem();
            state.addProperty("using_item", using && !useItem.isEmpty() ? useItem.getHoverName().getString() : "");
            Entity vehicle = player.getVehicle();
            state.addProperty("ride", vehicle != null);
            state.addProperty("yaw", player.getYRot());
            state.addProperty("pitch", player.getXRot());
            if (minecraft.level != null) {
                try {
                    HitResult hit = player.pick(4.5D, 1.0F, false);
                    if (hit != null && hit.getType() == HitResult.Type.BLOCK) {
                        BlockPos pos = ((BlockHitResult) hit).getBlockPos();
                        BlockState target = minecraft.level.getBlockState(pos);
                        state.addProperty("look", target.getBlock().getName().getString());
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
