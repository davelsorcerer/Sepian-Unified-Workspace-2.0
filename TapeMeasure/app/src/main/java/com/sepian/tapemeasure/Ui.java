package com.sepian.tapemeasure;

import android.content.Context;
import android.view.View;
import android.view.WindowInsets;

/** The window chores that every screen of this app repeats. */
final class Ui {

    private Ui() {
    }

    static int dp(Context context, int value) {
        return Math.round(value
                * context.getResources().getDisplayMetrics().density);
    }

    /**
     * Keep the content out from under the status bar and the navigation bar.
     * Android 15 draws every app edge to edge, so each screen pads its root.
     */
    static void fitInsets(View root) {
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View view, WindowInsets insets) {
                view.setPadding(insets.getSystemWindowInsetLeft(),
                        insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(),
                        insets.getSystemWindowInsetBottom());
                return insets;
            }
        });
    }
}
