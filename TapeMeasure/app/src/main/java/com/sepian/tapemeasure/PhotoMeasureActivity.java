package com.sepian.tapemeasure;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Matrix;
import android.graphics.Typeface;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Bundle;
import android.provider.MediaStore;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.util.Locale;

/**
 * Measure a thing in a photo.
 *
 * <p>Take a picture, then set the scale in one of two ways. Tap the two ends
 * of something of known length, such as a card, a coin or a sheet of paper,
 * or enter how far the phone was from the object and let the camera's own lens
 * data set the scale. Then tap the two ends of the object. The reference and
 * the object must lie in the same plane, and the camera must look straight at
 * that plane, or the result is only a rough guide.</p>
 */
public class PhotoMeasureActivity extends Activity
        implements PhotoMeasureView.Listener {

    private static final int REQUEST_PHOTO = 1;
    private static final String STATE_PHOTO = "photo";
    /** Full-frame diagonal in millimetres: the base of "35 mm equivalent". */
    private static final double FRAME_DIAGONAL_MM = 43.2666;

    private PhotoMeasureView view;
    private TextView status;
    private File photoFile;
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE);
        setContentView(buildUi());
        view.setListener(this);

        String path = state == null ? null : state.getString(STATE_PHOTO);
        if (path != null) {
            photoFile = new File(path);
        }
        if (photoFile != null && photoFile.exists()) {
            showPhoto();
        } else {
            capture();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        if (photoFile != null) {
            state.putString(STATE_PHOTO, photoFile.getAbsolutePath());
        }
    }

    private View buildUi() {
        final int pad = dp(16);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF121214);
        Ui.fitInsets(root);

        TextView title = new TextView(this);
        title.setText(R.string.photo_title);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(20);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setPadding(pad, dp(10), pad, dp(2));
        root.addView(title);

        view = new PhotoMeasureView(this);
        root.addView(view, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        status = new TextView(this);
        status.setText(R.string.photo_scale_hint);
        status.setTextColor(0xFFFFC400);
        status.setTextSize(15);
        status.setPadding(pad, dp(8), pad, dp(4));
        root.addView(status);

        LinearLayout scaleButtons = new LinearLayout(this);
        scaleButtons.setOrientation(LinearLayout.HORIZONTAL);
        scaleButtons.setGravity(Gravity.CENTER_VERTICAL);
        scaleButtons.setPadding(pad, 0, pad, 0);

        Button scale = new Button(this);
        scale.setText(R.string.set_scale);
        scale.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                view.setMode(PhotoMeasureView.MODE_SCALE);
                status.setText(R.string.photo_scale_hint);
            }
        });
        scaleButtons.addView(scale, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button distance = new Button(this);
        distance.setText(R.string.use_distance);
        distance.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                useDistance();
            }
        });
        scaleButtons.addView(distance, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        root.addView(scaleButtons);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER_VERTICAL);
        buttons.setPadding(pad, 0, pad, dp(10));

        Button again = new Button(this);
        again.setText(R.string.measure_again);
        again.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                view.setMode(PhotoMeasureView.MODE_MEASURE);
                status.setText(R.string.photo_measure_hint);
            }
        });
        buttons.addView(again, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button retake = new Button(this);
        retake.setText(R.string.retake);
        retake.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                capture();
            }
        });
        buttons.addView(retake, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        root.addView(buttons);
        return root;
    }

    private void capture() {
        Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        File dir = getExternalFilesDir(null);
        if (dir == null) {
            dir = getFilesDir();
        }
        photoFile = new File(dir, "measure.jpg");
        Uri uri = PhotoProvider.uriFor(this, photoFile);
        intent.putExtra(MediaStore.EXTRA_OUTPUT, uri);
        intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try {
            startActivityForResult(intent, REQUEST_PHOTO);
        } catch (ActivityNotFoundException error) {
            status.setText(R.string.no_camera);
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != REQUEST_PHOTO) {
            return;
        }
        if (result == RESULT_OK && photoFile != null && photoFile.exists()) {
            showPhoto();
        } else {
            finish();
        }
    }

    private void showPhoto() {
        Bitmap bitmap = decode(photoFile);
        if (bitmap == null) {
            status.setText(R.string.no_photo);
            return;
        }
        view.setBitmap(bitmap);
        status.setText(R.string.photo_scale_hint);
    }

    private Bitmap decode(File file) {
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(file.getAbsolutePath(), bounds);
        if (bounds.outWidth <= 0) {
            return null;
        }
        int sample = 1;
        while (bounds.outWidth / (sample * 2) >= 1600) {
            sample *= 2;
        }
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = sample;
        Bitmap bitmap = BitmapFactory.decodeFile(file.getAbsolutePath(), options);
        if (bitmap == null) {
            return null;
        }
        int rotation = rotationOf(file);
        if (rotation != 0) {
            Matrix turn = new Matrix();
            turn.postRotate(rotation);
            Bitmap turned = Bitmap.createBitmap(bitmap, 0, 0,
                    bitmap.getWidth(), bitmap.getHeight(), turn, true);
            if (turned != bitmap) {
                bitmap.recycle();
            }
            bitmap = turned;
        }
        return bitmap;
    }

    /** The camera often stores the picture on its side; read the tag. */
    private int rotationOf(File file) {
        try {
            ExifInterface exif = new ExifInterface(file.getAbsolutePath());
            int orientation = exif.getAttributeInt(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_NORMAL);
            if (orientation == ExifInterface.ORIENTATION_ROTATE_90) {
                return 90;
            }
            if (orientation == ExifInterface.ORIENTATION_ROTATE_180) {
                return 180;
            }
            if (orientation == ExifInterface.ORIENTATION_ROTATE_270) {
                return 270;
            }
            return 0;
        } catch (Exception error) {
            return 0;
        }
    }

    /**
     * The camera's "35 mm equivalent" focal length from the photo's EXIF data,
     * or 0 when the photo does not carry it.
     */
    private double focal35(File file) {
        try {
            ExifInterface exif = new ExifInterface(file.getAbsolutePath());
            int focal = exif.getAttributeInt(
                    ExifInterface.TAG_FOCAL_LENGTH_IN_35MM_FILM, 0);
            if (focal > 0) {
                return focal;
            }
            return exif.getAttributeDouble(
                    ExifInterface.TAG_FOCAL_LENGTH_IN_35MM_FILM, 0.0);
        } catch (Exception error) {
            return 0.0;
        }
    }

    /**
     * Set the scale without a reference object: the lens angle spans the
     * photo's diagonal, so a known distance gives the size of one pixel.
     */
    private void useDistance() {
        if (view.bitmapSpan() <= 0.0) {
            return;
        }
        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_NUMBER
                | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        float last = prefs.getFloat(MainActivity.DISTANCE_CM, 30f);
        input.setText(String.format(Locale.getDefault(), "%.0f", last));
        input.setSelection(input.getText().length());

        new AlertDialog.Builder(this)
                .setTitle(R.string.distance_title)
                .setMessage(R.string.distance_hint)
                .setView(input)
                .setPositiveButton(R.string.save,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                double cm = 0.0;
                                try {
                                    cm = Double.parseDouble(input.getText()
                                            .toString().trim()
                                            .replace(',', '.'));
                                } catch (NumberFormatException ignored) {
                                    cm = 0.0;
                                }
                                if (cm < 5.0 || cm > 500.0) {
                                    Toast.makeText(PhotoMeasureActivity.this,
                                            R.string.distance_range,
                                            Toast.LENGTH_LONG).show();
                                    return;
                                }
                                double f35 = focal35(photoFile);
                                double diagonal = view.bitmapDiagonalPx();
                                if (f35 <= 0.0 || diagonal <= 0.0) {
                                    status.setText(R.string.no_lens_data);
                                    Toast.makeText(PhotoMeasureActivity.this,
                                            R.string.no_lens_data,
                                            Toast.LENGTH_LONG).show();
                                    return;
                                }
                                double mmPerPx = (cm * 10.0)
                                        * (FRAME_DIAGONAL_MM / f35) / diagonal;
                                prefs.edit()
                                        .putFloat(MainActivity.DISTANCE_CM,
                                                (float) cm)
                                        .apply();
                                view.setMmPerPx(mmPerPx);
                                view.setMode(PhotoMeasureView.MODE_MEASURE);
                                status.setText(getString(
                                        R.string.photo_distance_set,
                                        String.format(Locale.getDefault(),
                                                "%.1f", cm)));
                            }
                        })
                .setNegativeButton(R.string.cancel, null)
                .show();
    }

    @Override
    public void onScalePoints(float[] first, float[] second) {
        // A reference of a few pixels makes every result ten times too big.
        // Ask for it again instead of printing a number that looks fine.
        if (view.referencePx() < view.bitmapSpan() * 0.02) {
            Toast.makeText(this, R.string.reference_too_short,
                    Toast.LENGTH_LONG).show();
            view.setMode(PhotoMeasureView.MODE_SCALE);
            status.setText(R.string.photo_scale_hint);
            return;
        }

        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_NUMBER
                | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        float lastRef = prefs.getFloat(MainActivity.REF_MM,
                (float) Units.CARD_LONG_MM);
        input.setText(String.format(Locale.getDefault(), "%.1f", lastRef));
        input.setSelection(input.getText().length());

        new AlertDialog.Builder(this)
                .setTitle(R.string.reference_length)
                .setMessage(R.string.reference_hint)
                .setView(input)
                .setPositiveButton(R.string.save,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                double mm = Units.CARD_LONG_MM;
                                try {
                                    // A keypad in a comma locale gives "8,5".
                                    mm = Double.parseDouble(input.getText()
                                            .toString().trim()
                                            .replace(',', '.'));
                                } catch (NumberFormatException ignored) {
                                    // Keep the default when the box is empty.
                                }
                                if (mm < 1.0 || mm > 5000.0) {
                                    mm = Units.CARD_LONG_MM;
                                }
                                prefs.edit()
                                        .putFloat(MainActivity.REF_MM, (float) mm)
                                        .apply();
                                view.setScaleMm(mm);
                                view.setMode(PhotoMeasureView.MODE_MEASURE);
                                status.setText(getString(R.string.photo_scaled,
                                        Units.shortFormat(mm)));
                            }
                        })
                .setNegativeButton(R.string.cancel, null)
                .show();
    }

    @Override
    public void onMeasurePoints(float[] first, float[] second) {
        if (!view.hasScale()) {
            // No scale yet: ask how to set it instead of printing nothing.
            status.setText(R.string.photo_scale_hint);
            return;
        }
        double mm = view.measuredMm();
        if (mm <= 0.0) {
            status.setText(R.string.photo_measure_hint);
            return;
        }
        status.setText(getString(R.string.photo_result, Units.format(mm)));
    }

    private int dp(int value) {
        return Ui.dp(this, value);
    }
}
