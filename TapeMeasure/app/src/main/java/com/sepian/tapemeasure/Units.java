package com.sepian.tapemeasure;

import java.util.Locale;

/**
 * Length conversions, and the one place that turns a length into text.
 *
 * <p>Everything inside the app is kept in millimetres. The screen knows how
 * many pixels make one millimetre, and a photo knows how many millimetres one
 * of its pixels covers, so both surfaces only ever hand a length to this
 * class.</p>
 */
public final class Units {

    /** ISO/IEC 7810 ID-1 card, the bank card in every wallet. */
    public static final double CARD_LONG_MM = 85.60;
    public static final double CARD_SHORT_MM = 53.98;
    /** The corner radius of the same card. */
    public static final double CARD_RADIUS_MM = 3.18;

    public static final double MM_PER_INCH = 25.4;

    private Units() {
    }

    /** A distance on the screen, in millimetres. */
    public static double mmFromPixels(double pixels, double pixelsPerMm) {
        if (pixelsPerMm <= 0.0) {
            return 0.0;
        }
        return pixels / pixelsPerMm;
    }

    public static double mmToInch(double mm) {
        return mm / MM_PER_INCH;
    }

    /**
     * A length as the user reads it: millimetres under one centimetre,
     * centimetres and inches above it.
     */
    public static String format(double mm) {
        if (mm < 0.0) {
            mm = 0.0;
        }
        if (mm < 10.0) {
            return String.format(Locale.getDefault(), "%.1f mm", mm);
        }
        return String.format(Locale.getDefault(), "%.1f cm  \u00b7  %.2f in",
                mm / 10.0, mmToInch(mm));
    }

    /** A short length for a label on a photo, where space is tight. */
    public static String shortFormat(double mm) {
        if (mm < 10.0) {
            return String.format(Locale.getDefault(), "%.1f mm", mm);
        }
        return String.format(Locale.getDefault(), "%.1f cm", mm / 10.0);
    }
}
