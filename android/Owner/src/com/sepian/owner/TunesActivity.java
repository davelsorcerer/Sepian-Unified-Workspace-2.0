package com.sepian.owner;

/** HoMo Tunes on the phone: song search and playback from the Sepian server. */
public class TunesActivity extends HomoWebActivity {
    @Override
    protected String pageUrl() {
        return OWNER_BASE + "tunes";
    }

    @Override
    protected int pageLabel() {
        return R.string.tunes_name;
    }
}
