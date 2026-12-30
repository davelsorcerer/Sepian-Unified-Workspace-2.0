package com.sepian.tapemeasure;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

/**
 * Calibration: match a bar to the edge of any object whose length you know.
 *
 * <p>The bar stands up the screen. The slider sets the number of pixels the
 * app believes are in a millimetre, and its top end is the largest scale that
 * still fits on this screen, so the bar can always be made long enough for the
 * object on a phone of any size. A bank card (53.98 mm on its short edge) is
 * only the starting length; type any other length to use another object.</p>
 */
public class CalibrateActivity extends Activity {

    private CardOutlineView card;
    private SeekBar slider;
    private EditText length;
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
        float known = prefs.getFloat(MainActivity.KNOWN_MM,
                (float) Units.CARD_SHORT_MM);
        card.setKnownMm(known);
        length.setText(String.format(java.util.Locale.getDefault(), "%.2f",
                known));
        applyScale(slider.getMax() / 2);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && !ranged) {
            ranged = true;
            fitRange(base);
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

        LinearLayout lengthRow = new LinearLayout(this);
        lengthRow.setOrientation(LinearLayout.HORIZONTAL);
        lengthRow.setGravity(Gravity.CENTER_VERTICAL);
        lengthRow.setPadding(pad, Ui.dp(this, 4), pad, 0);

        TextView lengthLabel = new TextView(this);
        lengthLabel.setText(R.string.known_length);
        lengthLabel.setTextColor(0xFFB4B4B8);
        lengthLabel.setTextSize(15);
        lengthRow.addView(lengthLabel, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        length = new EditText(this);
        length.setInputType(InputType.TYPE_CLASS_NUMBER
                | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        length.setTextColor(0xFFFFFFFF);
        length.setSingleLine(true);
        length.addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count,
                                          int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before,
                                      int count) {
            }

            @Override
            public void afterTextChanged(Editable s) {
                float mm = parseMm(s.toString());
                if (mm > 0f && ranged) {
                    card.setKnownMm(mm);
                    fitRange(card.getPxPerMm());
                }
            }
        });
        lengthRow.addView(length, new LinearLayout.LayoutParams(
                Ui.dp(this, 110), ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(lengthRow);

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
                        .putFloat(MainActivity.KNOWN_MM, card.getKnownMm())
                        .apply();
                finish();
            }
        });
        buttons.addView(save, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        root.addView(buttons);
        return root;
    }

    /** A keypad in a comma locale gives "8,5". */
    private static float parseMm(String text) {
        try {
            float mm = Float.parseFloat(text.trim().replace(',', '.'));
            if (mm >= 2f && mm <= 500f) {
                return mm;
            }
        } catch (NumberFormatException ignored) {
            // Keep the last good length while the box is empty or half typed.
        }
        return 0f;
    }

    /**
     * The top of the slider is the largest scale whose bar still fits the
     * screen. A smaller phone gets a smaller range, but the range always
     * reaches past the true scale, so the object can always be matched.
     */
    private void fitRange(float anchor) {
        int height = card.getHeight() - Ui.dp(this, 56);
        if (height <= 0) {
            return;
        }
        maxPxPerMm = (float) (height / card.getKnownMm());
        minPxPerMm = maxPxPerMm * 0.45f;
        if (anchor < minPxPerMm) {
            // Open on the scale the app uses now, so that only a real drag
            // changes it.
            minPxPerMm = Math.max(1f, anchor * 0.8f);
        }
        float t = (anchor - minPxPerMm) / (maxPxPerMm - minPxPerMm);
        t = Math.max(0f, Math.min(1f, t));
        slider.setProgress(Math.round(t * slider.getMax()));
        applyScale(slider.getProgress());
    }

    private void applyScale(int progress) {
        float t = progress / (float) slider.getMax();
        card.setPxPerMm(minPxPerMm + (maxPxPerMm - minPxPerMm) * t);
    }
}
