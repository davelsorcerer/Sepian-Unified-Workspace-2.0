package com.sepian.owner;

/** HoMo Vision on the phone: the Sepian audio, video and image player. */
public class VisionActivity extends HomoWebActivity {
    @Override
    protected String pageUrl() {
        return OWNER_BASE + "vision";
    }

    @Override
    protected int pageLabel() {
        return R.string.vision_name;
    }
}
