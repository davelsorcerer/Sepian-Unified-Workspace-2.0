package com.sepian.tapemeasure;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.os.Bundle;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The screen tape measure.
 *
 * <p>The screen is a ruler once the app knows how many pixels make a
 * millimetre. That number comes from the display's own report until the user
 * calibrates it against any object of known length, and the calibrated value
 * is kept in the app's preferences.</p>
 */
public class MainActivity extends Activity implements RulerView.Listener {

    static final String PREFS = "tape";
    static final String PX_PER_MM = "px_per_mm";
    static final String KNOWN_MM = "known_mm";
    static final String REF_MM = "ref_mm";
    static final String DISTANCE_CM = "distance_cm";

    private RulerView ruler;
    private TextView readout;
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        setContentView(buildUi());
        ruler.setListener(this);
        ruler.setPxPerMm(pxPerMm());
        onLength(ruler.lengthMm());
    }

    @Override
    protected void onResume() {
        super.onResume();
        // A calibration may have changed the scale while this screen slept.
        ruler.setPxPerMm(pxPerMm());
    }

    /** Pixels per millimetre: the calibrated value, or the display's guess. */
    private float pxPerMm() {
        float saved = prefs.getFloat(PX_PER_MM, 0f);
        if (saved > 0.1f) {
            return saved;
        }
        DisplayMetrics metrics = getResources().getDisplayMetrics();
        float dpi = metrics.xdpi > 0f ? metrics.xdpi : metrics.densityDpi;
        return dpi / 25.4f;
    }

    private View buildUi() {
        final int pad = dp(16);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF121214);
        Ui.fitInsets(root);

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(pad, dp(10), pad, dp(2));

        TextView title = new TextView(this);
        title.setText(R.string.app_name);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(20);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        header.addView(title, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button calibrate = new Button(this);
        calibrate.setText(R.string.calibrate);
        calibrate.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                startActivity(new Intent(MainActivity.this,
                        CalibrateActivity.class));
            }
        });
        header.addView(calibrate);
        root.addView(header);

        ruler = new RulerView(this);
        root.addView(ruler, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout footer = new LinearLayout(this);
        footer.setOrientation(LinearLayout.VERTICAL);
        footer.setPadding(pad, dp(6), pad, dp(12));

        readout = new TextView(this);
        readout.setTextColor(0xFFFFC400);
        readout.setTextSize(30);
        readout.setTypeface(Typeface.DEFAULT_BOLD);
        footer.addView(readout);

        TextView hint = new TextView(this);
        hint.setText(R.string.hint);
        hint.setTextColor(0xFF9E9E9E);
        hint.setTextSize(13);
        footer.addView(hint);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setPadding(0, dp(8), 0, 0);

        Button photo = new Button(this);
        photo.setText(R.string.photo_measure);
        photo.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                startActivity(new Intent(MainActivity.this,
                        PhotoMeasureActivity.class));
            }
        });
        buttons.addView(photo, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button reset = new Button(this);
        reset.setText(R.string.reset);
        reset.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                ruler.reset();
            }
        });
        buttons.addView(reset, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        footer.addView(buttons);
        root.addView(footer);
        return root;
    }

    private int dp(int value) {
        return Ui.dp(this, value);
    }

    @Override
    public void onLength(double mm) {
        readout.setText(Units.format(mm));
    }
}
