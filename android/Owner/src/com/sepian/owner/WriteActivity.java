package com.sepian.owner;

/** HoMo Write on the phone: the Sepian document editor. */
public class WriteActivity extends HomoWebActivity {
    @Override
    protected String pageUrl() {
        return OWNER_BASE + "write/";
    }

    @Override
    protected int pageLabel() {
        return R.string.write_name;
    }
}
