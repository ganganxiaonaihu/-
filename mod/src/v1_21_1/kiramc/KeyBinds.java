package kiramc;

import com.mojang.blaze3d.platform.InputConstants;
import net.minecraft.client.KeyMapping;

/** 键位：按住 V 说话（按一下 /kira voice 也可以开始/结束）。 */
public final class KeyBinds {

    /** 86 = GLFW_KEY_V，直接用数值避免额外引入 lwjgl。 */
    public static final KeyMapping TALK = new KeyMapping(
            "key.kiramc.talk",
            InputConstants.Type.KEYSYM,
            86,
            "key.categories.kiramc");

    private KeyBinds() {
    }
}
