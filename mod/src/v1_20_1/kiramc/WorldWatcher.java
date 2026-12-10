package kiramc;

import net.minecraft.client.Minecraft;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.animal.Cat;
import net.minecraft.world.entity.animal.Wolf;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Creeper;
import net.minecraft.world.entity.monster.EnderMan;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.entity.npc.Villager;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraftforge.event.entity.living.LivingDeathEvent;
import net.minecraftforge.event.entity.living.LivingHurtEvent;
import net.minecraftforge.event.entity.player.EntityItemPickupEvent;
import net.minecraftforge.event.entity.player.ItemFishedEvent;
import net.minecraftforge.eventbus.api.SubscribeEvent;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * 环境观察：村庄 / 钻石 / 怪物 / 苦力怕 / 低血 / 天黑 / 日出 / 雷雨 / 维度变化 /
 * 稀有物拾取 / 钓鱼 / 挂机。事件交给插件决定要不要让她主动开口。
 */
public final class WorldWatcher {

    private final BridgeConfig config;
    private final BridgeClient bridge;
    private final Map<String, Long> lastSent = new HashMap<>();
    private final Map<Block, String> blockNames = new HashMap<>();

    private int scanTicks;
    private boolean wasNight;
    private boolean wasThunder;
    private boolean wasRain;
    private int lastLevel = -1;
    private float lastHp = -1.0f;
    private long prevDayTime = -1L;
    private String lastDim = "";
    private double lastX = Double.NaN;
    private double lastY = Double.NaN;
    private double lastZ = Double.NaN;
    private long lastMoveAt;

    public WorldWatcher(BridgeConfig config, BridgeClient bridge) {
        this.config = config;
        this.bridge = bridge;
    }

    private boolean ready(String type, long cooldownMs) {
        long now = System.currentTimeMillis();
        Long last = lastSent.get(type);
        if (last != null && now - last < cooldownMs) {
            return false;
        }
        lastSent.put(type, now);
        return true;
    }

    private void emit(String type, String text, String world) {
        bridge.postEvent(type, text, world);
    }

    public void tick(Minecraft minecraft, LocalPlayer player) {
        if (minecraft == null || player == null || minecraft.f_91073_ == null) {
            return;
        }
        if (++scanTicks % 40 != 0) { // 每 2 秒看一次
            return;
        }
        try {
            String world = worldId(minecraft);
            long time = minecraft.f_91073_.m_46468_() % 24000L;

            // 昼夜 / 日出
            boolean night = time >= 13000L && time < 23000L;
            if (night && !wasNight && ready("night", 1_200_000L)) {
                emit("night", "天黑了，夜晚来了", world);
            }
            if (prevDayTime >= 23000L && time < 1000L && ready("sunrise", 1_800_000L)) {
                emit("sunrise", "太阳出来了，天亮了", world);
            }
            prevDayTime = time;
            wasNight = night;

            // 雷雨
            boolean thunder = minecraft.f_91073_.m_46471_();
            if (thunder && !wasThunder && ready("thunder", 900_000L)) {
                emit("thunder", "打雷下雨了", world);
            }
            wasThunder = thunder;

            // 下雨
            boolean rain = minecraft.f_91073_.m_46470_();
            if (rain && !wasRain && ready("rain", 900_000L)) {
                emit("rain", "下雨了", world);
            }
            wasRain = rain;

            // 维度变化
            if (!lastDim.isEmpty() && !lastDim.equals(world)) {
                if (world.contains("the_nether")) {
                    emit("nether", "主人进入了下界", world);
                } else if (world.contains("the_end")) {
                    emit("end", "主人进入了末地", world);
                } else if (ready("dimension", 120_000L)) {
                    emit("dimension", "主人到了新的维度：" + world, world);
                }
            }
            lastDim = world;

            // 低血
            float hp = player.m_21223_();
            if (hp > 0 && hp <= 6.0f && lastHp > 6.0f && ready("low_hp", 300_000L)) {
                emit("low_hp", "生命值只剩 " + (int) Math.ceil(hp) + " 了", world);
            }
            lastHp = hp;

            // 经验升级
            int level = player.f_36078_;
            if (lastLevel >= 0 && level > lastLevel && ready("levelup", 300_000L)) {
                emit("levelup", "升到 " + level + " 级了", world);
            }
            lastLevel = level;

            // 饥饿
            if (player.m_36324_() != null && player.m_36324_().m_38702_() <= 6 && ready("hunger", 600_000L)) {
                emit("hunger", "你饿了，饱食度只剩 " + player.m_36324_().m_38702_(), world);
            }

            // 工具快坏
            ItemStack tool = player.m_21205_();
            if (!tool.m_41619_() && tool.m_41763_() && tool.m_41776_() > 0) {
                int max = tool.m_41776_();
                int left = max - tool.m_41773_();
                if (left > 0 && left <= Math.max(8, max / 10) && ready("tool_low", 600_000L)) {
                    emit("tool_low", "手里的 " + tool.m_41786_().getString()
                            + " 快坏了（剩 " + left + " 耐久）", world);
                }
            }

            double x = player.m_20185_();
            double y = player.m_20186_();
            double z = player.m_20189_();

            // 挂机
            if (Double.isNaN(lastX)) {
                lastX = x; lastY = y; lastZ = z; lastMoveAt = System.currentTimeMillis();
            } else {
                double moved = Math.sqrt((x - lastX) * (x - lastX) + (y - lastY) * (y - lastY) + (z - lastZ) * (z - lastZ));
                if (moved > 1.0) {
                    lastX = x; lastY = y; lastZ = z; lastMoveAt = System.currentTimeMillis();
                } else if (System.currentTimeMillis() - lastMoveAt > 300_000L && ready("afk", 600_000L)) {
                    emit("afk", "主人已经站在原地发呆 5 分钟了", world);
                }
            }

            AABB near = new AABB(x - 48, y - 32, z - 48, x + 48, y + 32, z + 48);
            List<Villager> villagers = minecraft.f_91073_.m_45976_(Villager.class, near);
            if (villagers.size() >= 2 && ready("village", 900_000L)) {
                emit("village", "附近有村庄，周围有 " + villagers.size() + " 个村民", world);
            }

            AABB danger = new AABB(x - 12, y - 8, z - 12, x + 12, y + 8, z + 12);
            List<Monster> monsters = minecraft.f_91073_.m_45976_(Monster.class, danger);
            if (monsters.size() >= 3 && ready("monsters", 180_000L)) {
                emit("monsters", "周围有 " + monsters.size() + " 只敌对生物", world);
            }

            AABB close = new AABB(x - 4.5, y - 3, z - 4.5, x + 4.5, y + 3, z + 4.5);
            List<Creeper> creepers = minecraft.f_91073_.m_45976_(Creeper.class, close);
            if (!creepers.isEmpty() && ready("creeper", 120_000L)) {
                emit("creeper", "有苦力怕贴到脸上了", world);
            }

            AABB itemBox = new AABB(x - 8, y - 4, z - 8, x + 8, y + 4, z + 8);
            List<ItemEntity> drops = minecraft.f_91073_.m_45976_(ItemEntity.class, itemBox);
            if (drops.size() >= 3 && ready("items_near", 300_000L)) {
                emit("items_near", "地上有好几件掉落物没捡", world);
            }

            AABB petBox = new AABB(x - 12, y - 6, z - 12, x + 12, y + 6, z + 12);
            List<Wolf> wolves = minecraft.f_91073_.m_45976_(Wolf.class, petBox);
            List<Cat> cats = minecraft.f_91073_.m_45976_(Cat.class, petBox);
            if ((!wolves.isEmpty() || !cats.isEmpty()) && ready("pet_near", 600_000L)) {
                emit("pet_near", "你的小宠物就在旁边", world);
            }

            AABB enderBox = new AABB(x - 16, y - 10, z - 16, x + 16, y + 10, z + 16);
            List<EnderMan> enders = minecraft.f_91073_.m_45976_(EnderMan.class, enderBox);
            if (!enders.isEmpty() && ready("enderman", 300_000L)) {
                emit("enderman", "旁边有末影人", world);
            }

            scanOres(minecraft, player, world);
        } catch (Throwable ignored) {
            // 观察失败不影响游戏
        }
    }

    private boolean isRare(String name) {
        String lower = name.toLowerCase();
        return lower.contains("diamond") || lower.contains("emerald") || lower.contains("ancient debris")
                || lower.contains("netherite") || name.contains("钻石") || name.contains("绿宝石")
                || name.contains("远古残骸") || name.contains("下界合金");
    }

    /** 6 格内找稀有矿（按方块本地化名字判断，兼容中英文客户端）。 */
    private void scanOres(Minecraft minecraft, LocalPlayer player, String world) {
        int radius = 6;
        int px = (int) Math.floor(player.m_20185_());
        int py = (int) Math.floor(player.m_20186_());
        int pz = (int) Math.floor(player.m_20189_());
        for (int dx = -radius; dx <= radius; dx++) {
            for (int dy = -radius; dy <= radius; dy++) {
                for (int dz = -radius; dz <= radius; dz++) {
                    BlockPos pos = new BlockPos(px + dx, py + dy, pz + dz);
                    BlockState state = minecraft.f_91073_.m_8055_(pos);
                    Block block = state.m_60734_();
                    String name = blockNames.computeIfAbsent(block, b -> b.m_49954_().getString());
                    String lower = name.toLowerCase();
                    if ((lower.contains("lava") || name.contains("岩浆"))
                            && ready("lava_near", 180_000L)) {
                        emit("lava_near", "附近有岩浆，小心别踩进去", world);
                    }
                    if ((lower.contains("chest") || name.contains("箱子"))
                            && ready("chest_near", 900_000L)) {
                        emit("chest_near", "旁边有个箱子", world);
                    }
                    if ((lower.contains("spawner") || name.contains("刷怪笼"))
                            && ready("spawner", 1_800_000L)) {
                        emit("spawner", "附近有刷怪笼", world);
                    }
                    if (isRare(name) && ready("ore_near", 300_000L)) {
                        emit("ore_near", "附近发现了稀有矿石（" + name + "）", world);
                        return;
                    }
                }
            }
        }
    }

    private String worldId(Minecraft minecraft) {
        try {
            return minecraft.f_91073_.m_46472_().m_135782_().toString();
        } catch (Throwable ignored) {
            return "";
        }
    }

    @SubscribeEvent
    public void onPickup(EntityItemPickupEvent event) {
        try {
            ItemEntity entity = event.getItem();
            if (entity == null) {
                return;
            }
            ItemStack stack = entity.m_32055_();
            if (stack == null || stack.m_41619_()) {
                return;
            }
            String name = stack.m_41786_().getString();
            if (isRare(name) && ready("rare_item", 300_000L)) {
                Minecraft minecraft = Minecraft.m_91087_();
                emit("rare_item", "刚捡到了 " + name + "！", minecraft == null ? "" : worldId(minecraft));
            }
        } catch (Throwable ignored) {
        }
    }

    @SubscribeEvent
    public void onFish(ItemFishedEvent event) {
        try {
            if (event.getDrops() == null || event.getDrops().isEmpty()) {
                return;
            }
            if (ready("fish", 300_000L)) {
                Minecraft minecraft = Minecraft.m_91087_();
                String name = event.getDrops().get(0).m_41786_().getString();
                emit("fish", "钓到了 " + name, minecraft == null ? "" : worldId(minecraft));
            }
        } catch (Throwable ignored) {
        }
    }

    @SubscribeEvent
    public void onHurt(LivingHurtEvent event) {
        try {
            Minecraft minecraft = Minecraft.m_91087_();
            LocalPlayer player = minecraft == null ? null : minecraft.f_91074_;
            if (player == null || event.getEntity() != player) {
                return;
            }
            if (ready("hurt", 120_000L)) {
                emit("hurt", "主人受到伤害，掉了 " + (int) Math.ceil(event.getAmount()) + " 点血",
                        minecraft.f_91073_ == null ? "" : worldId(minecraft));
            }
        } catch (Throwable ignored) {
        }
    }

    @SubscribeEvent
    public void onDeath(LivingDeathEvent event) {
        try {
            Minecraft minecraft = Minecraft.m_91087_();
            LocalPlayer player = minecraft == null ? null : minecraft.f_91074_;
            if (player == null || event.getEntity() != player) {
                return;
            }
            if (ready("death", 180_000L)) {
                emit("death", "主人死了，倒在了 " + player.m_20185_() + "," + player.m_20186_() + ","
                        + player.m_20189_(), "");
            }
        } catch (Throwable ignored) {
        }
    }
}
