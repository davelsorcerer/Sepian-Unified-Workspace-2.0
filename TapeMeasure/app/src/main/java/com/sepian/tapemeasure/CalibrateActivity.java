package com.sepian.tapemeasure;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.SeekBar;

/**
 * Calibration: match a bar to the short edge of a real bank card.
 *
 * <p>The bar stands up the screen. The slider sets the number of pixels the
 * app believes are in a millimetre, and its top end is the largest scale that
 * still fits on this screen, so the bar can always be made long enough for a
 * card on a phone of any size.</p>
 */
public class CalibrateActivity extends Activity {

    private CardOutlineView card;
    private SeekBar slider;
    private float base;
    private float minPxPerMm = 4f;
    private float maxPxPerMm = 20f;
    private boolean ranged;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);

        SharedPreferences prefs = getSharedPreferences(MainActivity.PREFS,
                MODE_PRIVATE);
        base = prefs.getFloat(MainActivity.PX_PER_MM, 0f);
        if (base <= 0.1f) {
            DisplayMetrics metrics = getResources().getDisplayMetrics();
            float dpi = metrics.xdpi > 0f ? metrics.xdpi : metrics.densityDpi;
            base = dpi / 25.4f;
        }

        setContentView(buildUi());
        applyScale(slider.getMax() / 2);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && !ranged) {
            ranged = true;
            fitRange();
        }
    }

    private View buildUi() {
        final int pad = Ui.dp(this, 16);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF121214);
        Ui.fitInsets(root);

        card = new CardOutlineView(this);
        root.addView(card, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        slider = new SeekBar(this);
        slider.setMax(1000);
        slider.setPadding(pad, Ui.dp(this, 6), pad, Ui.dp(this, 6));
        slider.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                applyScale(progress);
            }

            @Override
            public void onStartTrackingTouch(SeekBar bar) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar bar) {
            }
        });
        root.addView(slider);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER_VERTICAL);
        buttons.setPadding(pad, 0, pad, Ui.dp(this, 10));

        Button cancel = new Button(this);
        cancel.setText(R.string.cancel);
        cancel.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                finish();
            }
        });
        buttons.addView(cancel, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button save = new Button(this);
        save.setText(R.string.save);
        save.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE)
                        .edit()
                        .putFloat(MainActivity.PX_PER_MM, card.getPxPerMm())
                        .apply();
                finish();
            }
        });
        buttons.addView(save, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        root.addView(buttons);
        return root;
    }

    /**
     * The top of the slider is the largest scale whose bar still fits the
     * screen. A smaller phone gets a smaller range, but the range always
     * reaches past the true scale, so the card can always be matched.
     */
    private void fitRange() {
        int height = card.getHeight() - Ui.dp(this, 56);
        if (height <= 0) {
            return;
        }
        maxPxPerMm = (float) (height / Units.CARD_SHORT_MM);
        minPxPerMm = maxPxPerMm * 0.45f;
        if (base < minPxPerMm) {
            // Open on the scale the app uses now, so that only a real drag
            // changes it.
            minPxPerMm = Math.max(1f, base * 0.8f);
        }
        float t = (base - minPxPerMm) / (maxPxPerMm - minPxPerMm);
        t = Math.max(0f, Math.min(1f, t));
        slider.setProgress(Math.round(t * slider.getMax()));
        applyScale(slider.getProgress());
    }

    private void applyScale(int progress) {
        float t = progress / (float) slider.getMax();
        card.setPxPerMm(minPxPerMm + (maxPxPerMm - minPxPerMm) * t);
    }
}
