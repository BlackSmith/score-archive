package org.scorearchive.app;

import android.Manifest;
import android.app.Dialog;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Rect;
import android.graphics.drawable.Drawable;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.Surface;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.ComponentActivity;
import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.camera.core.CameraSelector;
import androidx.camera.core.ImageCapture;
import androidx.camera.core.ImageCaptureException;
import androidx.camera.core.Preview;
import androidx.camera.lifecycle.ProcessCameraProvider;
import androidx.camera.view.PreviewView;
import androidx.core.content.ContextCompat;
import androidx.exifinterface.media.ExifInterface;

import com.google.common.util.concurrent.ListenableFuture;

import org.json.JSONArray;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Continuous, app-private capture. Originals are never resized or re-encoded. */
public final class CaptureActivity extends ComponentActivity {
    public static final String EXTRA_SERVER = "server";
    private static final long DRAFT_LIMIT = 250L * 1024 * 1024;
    private static final long FILE_LIMIT = 100L * 1024 * 1024;
    // Outlives activity recreation: capture callbacks must finish their durable save.
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static CompletableFuture<Void> activeCapture;
    private static volatile File captureDirectory;

    private SharedPreferences preferences;
    private OfflineStore store;
    private PreviewView preview;
    private ImageCapture camera;
    private ProcessCameraProvider provider;
    private LinearLayout thumbnails;
    private HorizontalScrollView strip;
    private TextView status;
    private Button shutter;
    private Button systemCamera;
    private Button next;
    private Button finish;
    private Button cancelRetake;
    private Button permissionButton;
    private final List<String> pages = new ArrayList<>();
    private final Map<String, Bitmap> thumbnailCache = new HashMap<>();
    private boolean busy = true;
    private boolean storageBlocked;
    private boolean destroyed;
    private boolean leaveAfterSave;
    private boolean systemCameraActive;
    private boolean systemCameraRequested;
    private int replacement = -1;
    private int thumbnailGeneration;
    private Dialog photoDialog;
    private String destination;
    private String draftTitle;

    private final ActivityResultLauncher<String> permission =
            registerForActivityResult(new ActivityResultContracts.RequestPermission(), granted -> {
                if (granted) {
                    if (systemCameraRequested && !busy && !storageBlocked) captureWithSystemCamera();
                    else startCamera();
                }
                else {
                    systemCameraRequested = false;
                    status.setText("Camera permission is needed to photograph pages.");
                    permissionButton.setVisibility(View.VISIBLE);
                }
            });

    static final class SystemCameraContract extends ActivityResultContracts.TakePicture {
        @Override public Intent createIntent(Context context, Uri uri) {
            Intent intent = super.createIntent(context, uri)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            intent.setClipData(ClipData.newRawUri("Camera output", uri));
            return intent;
        }
    }

    private final ActivityResultLauncher<Uri> systemCapture =
            registerForActivityResult(new SystemCameraContract(), this::finishSystemCapture);

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        systemCameraActive = state != null && state.getBoolean("systemCameraActive");
        systemCameraRequested = state != null && state.getBoolean("systemCameraRequested");
        preferences = getSharedPreferences("MainActivity", MODE_PRIVATE);
        captureDirectory = new File(getFilesDir(), "captures");
        store = OfflineStore.shared(this);
        setResult(RESULT_OK); // MainActivity only refreshes its state, never handles output.
        buildUi();
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override public void handleOnBackPressed() {
                if (replacement >= 0 && !busy) {
                    replacement = -1;
                    updateControls();
                } else if (busy) {
                    leaveAfterSave = true;
                    status.setText("Saving on this tablet before leaving…");
                } else {
                    finish(); // Keeping a draft is deliberately not an enqueue operation.
                }
            }
        });
        if (!systemCameraActive) {
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                startCamera();
            } else if (state == null) permission.launch(Manifest.permission.CAMERA);
            else permissionButton.setVisibility(View.VISIBLE);
        }

        // A recreated activity must not mistake a still-writing JPEG for a finished one.
        CompletableFuture<Void> previous;
        synchronized (CaptureActivity.class) { previous = activeCapture; }
        if (previous == null) loadDraft();
        else previous.whenComplete((unused, failure) -> runOnUiThread(() -> {
            if (!destroyed) loadDraft();
        }));
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.rgb(20, 25, 23));
        root.setFitsSystemWindows(true);
        preview = new PreviewView(this);
        preview.setImplementationMode(PreviewView.ImplementationMode.COMPATIBLE);
        root.addView(preview, new LinearLayout.LayoutParams(-1, 0, 1));
        status = new TextView(this);
        status.setTextColor(Color.WHITE);
        status.setTextSize(13);
        status.setPadding(dp(12), dp(6), dp(12), dp(6));
        status.setText("Opening camera…");
        root.addView(status);
        permissionButton = button("Allow camera", android.R.drawable.ic_menu_camera,
                () -> permission.launch(Manifest.permission.CAMERA));
        permissionButton.setVisibility(View.GONE);
        root.addView(permissionButton);
        LinearLayout controls = new LinearLayout(this);
        controls.setGravity(Gravity.CENTER);
        next = button("Next score", android.R.drawable.ic_media_next, () -> queue(false));
        shutter = button("Capture page", android.R.drawable.ic_menu_camera, this::capture);
        systemCamera = button("System camera", android.R.drawable.ic_menu_camera, this::captureWithSystemCamera);
        finish = button("Finish", android.R.drawable.ic_menu_save, () -> queue(true));
        controls.addView(next, new LinearLayout.LayoutParams(0, dp(64), 1));
        controls.addView(shutter, new LinearLayout.LayoutParams(0, dp(64), 1));
        controls.addView(systemCamera, new LinearLayout.LayoutParams(0, dp(64), 1));
        controls.addView(finish, new LinearLayout.LayoutParams(0, dp(64), 1));
        root.addView(controls);
        cancelRetake = button("Cancel retake", android.R.drawable.ic_menu_close_clear_cancel, () -> {
            replacement = -1;
            updateControls();
        });
        cancelRetake.setVisibility(View.GONE);
        root.addView(cancelRetake);
        strip = new HorizontalScrollView(this);
        thumbnails = new LinearLayout(this);
        thumbnails.setPadding(dp(6), dp(4), dp(6), dp(4));
        strip.addView(thumbnails);
        root.addView(strip, new LinearLayout.LayoutParams(-1, dp(104)));
        setContentView(root);
        updateControls();
    }

    private Button button(String text, int icon, Runnable action) {
        Button result = new Button(this);
        result.setText(text);
        result.setAllCaps(false);
        result.setTextSize(13);
        result.setMinWidth(dp(48));
        result.setMinimumWidth(dp(48));
        result.setMinHeight(dp(48));
        result.setMinimumHeight(dp(48));
        result.setPadding(dp(6), dp(4), dp(6), dp(4));
        Drawable drawable = ContextCompat.getDrawable(this, icon).mutate();
        drawable.setTintList(result.getTextColors());
        drawable.setBounds(0, 0, dp(20), dp(20));
        result.setCompoundDrawables(null, drawable, null, null);
        result.setCompoundDrawablePadding(dp(2));
        result.setOnClickListener(v -> action.run());
        return result;
    }

    private void startCamera() {
        if (destroyed || systemCameraActive) return;
        permissionButton.setVisibility(View.GONE);
        ListenableFuture<ProcessCameraProvider> future = ProcessCameraProvider.getInstance(this);
        future.addListener(() -> {
            if (destroyed || systemCameraActive) return;
            try {
                provider = future.get();
                provider.unbindAll();
                Preview live = new Preview.Builder().build();
                live.setSurfaceProvider(preview.getSurfaceProvider());
                camera = new ImageCapture.Builder()
                        .setCaptureMode(ImageCapture.CAPTURE_MODE_MAXIMIZE_QUALITY).build();
                provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, live, camera);
                updateControls();
            } catch (Exception error) {
                camera = null;
                status.setText("Cannot open camera. " + error.getMessage());
                updateControls();
            }
        }, ContextCompat.getMainExecutor(this));
    }

    private void loadDraft() {
        busy = true;
        updateControls();
        final boolean awaitSystemCamera = systemCameraActive;
        IO.execute(() -> {
            try {
                synchronized (store.queueLock) {
                    store.recoverTransfers();
                    ensureDraft();
                    boolean waiting = awaitSystemCamera && preferences.getBoolean("cameraExternal", false);
                    if (!waiting && preferences.getBoolean("cameraExternal", false)) {
                        revokeSystemOutput(ownedCapture(preferences.getString("cameraPending", "")));
                    }
                    String rejected = waiting ? null : recoverCapture(preferences);
                    Draft draft = readDraft(preferences);
                    runOnUiThread(() -> {
                        if (destroyed) return;
                        applyDraft(draft);
                        if (waiting) {
                            status.setText("Waiting for the system camera…");
                            return; // Only the activity result may accept an external output.
                        }
                        systemCameraActive = false;
                        busy = false;
                        storageBlocked = false;
                        updateControls();
                        if (rejected != null) message(rejected);
                        if (leaveAfterSave) finish();
                        else if (systemCameraRequested
                                && checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                            captureWithSystemCamera();
                        } else if (camera == null
                                && checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                            startCamera();
                        }
                    });
                }
            } catch (Exception error) {
                failStorage(error);
            }
        });
    }

    private void ensureDraft() throws IOException {
        if (preferences.contains("draftTitle")) return;
        // Do not replace malformed or older user-owned draft metadata.
        if (preferences.contains("draftPages") || preferences.contains("draftServer")
                || preferences.contains("cameraPending")) {
            throw new IOException("Existing draft metadata needs recovery; it was not overwritten.");
        }
        String target = getIntent().getStringExtra(EXTRA_SERVER);
        if (target == null || target.isEmpty()) {
            target = preferences.getString("server", "http://127.0.0.1:5000");
        }
        String title = "Captured score " + new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
                .format(new Date()) + " " + UUID.randomUUID().toString().substring(0, 8);
        commit(preferences.edit().putString("draftTitle", title)
                .putString("draftServer", target).putString("draftPages", "[]"));
    }

    private static final class Draft {
        final List<String> pages = new ArrayList<>();
        String title;
        String server;
    }

    private static Draft readDraft(SharedPreferences prefs) throws Exception {
        Draft draft = new Draft();
        draft.title = prefs.getString("draftTitle", "");
        draft.server = prefs.getString("draftServer", "");
        if (draft.title.isEmpty() || draft.server.isEmpty()) {
            throw new IOException("Draft metadata is incomplete.");
        }
        JSONArray paths = new JSONArray(prefs.getString("draftPages", "[]"));
        for (int i = 0; i < paths.length(); i++) draft.pages.add(paths.getString(i));
        return draft;
    }

    private void applyDraft(Draft draft) {
        pages.clear();
        pages.addAll(draft.pages);
        draftTitle = draft.title;
        destination = draft.server;
        rebuildThumbnails();
    }

    private void capture() {
        if (busy || storageBlocked || camera == null) return;
        if (replacement < 0 && pages.size() >= 100) {
            message("Maximum 100 pages per score. Tap Next score to continue.");
            return;
        }
        busy = true;
        status.setText("Saving page…");
        updateControls();
        final int replace = replacement;
        final SharedPreferences prefs = preferences;
        final OfflineStore storage = store;
        final CompletableFuture<Void> operation = new CompletableFuture<>();
        synchronized (CaptureActivity.class) { activeCapture = operation; }
        final ImageCapture capture = camera;
        final int rotation = preview.getDisplay() == null
                ? Surface.ROTATION_0 : preview.getDisplay().getRotation();
        IO.execute(() -> {
            try {
                File output;
                synchronized (storage.queueLock) {
                    if (prefs.contains("cameraPending") || storage.hasPendingTransfer()) {
                        throw new IOException("A previous photo operation needs recovery.");
                    }
                    output = storage.cameraFile();
                    try {
                        commit(prefs.edit().putString("cameraPending", output.getAbsolutePath())
                                .putInt("cameraReplacement", replace));
                    } catch (Exception error) {
                        // Keep the file if commit failed: Android may retain the in-memory intent.
                        throw error;
                    }
                }
                runOnUiThread(() -> {
                    if (destroyed || !getLifecycle().getCurrentState()
                            .isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)) {
                        completeCapture(prefs, storage, output, operation,
                                new IOException("Camera stopped before capture."));
                        return;
                    }
                    capture.setTargetRotation(rotation);
                    try {
                        capture.takePicture(new ImageCapture.OutputFileOptions.Builder(output).build(),
                                IO, new ImageCapture.OnImageSavedCallback() {
                            @Override public void onImageSaved(ImageCapture.OutputFileResults result) {
                                completeCapture(prefs, storage, output, operation, null);
                            }
                            @Override public void onError(ImageCaptureException error) {
                                completeCapture(prefs, storage, output, operation, error);
                            }
                        });
                    } catch (Exception error) {
                        completeCapture(prefs, storage, output, operation, error);
                    }
                });
            } catch (Exception error) {
                endCapture(operation);
                failStorage(error);
            }
        });
    }

    private static Uri systemOutput(File output) {
        return new Uri.Builder().scheme("content").authority("org.scorearchive.app.captures")
                .appendPath(output.getName()).build();
    }

    private void revokeSystemOutput(File output) {
        revokeUriPermission(systemOutput(output),
                Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
    }

    private void captureWithSystemCamera() {
        if (busy || storageBlocked || systemCameraActive) return;
        if (replacement < 0 && pages.size() >= 100) {
            message("Maximum 100 pages per score. Tap Next score to continue.");
            return;
        }
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            systemCameraRequested = true;
            permission.launch(Manifest.permission.CAMERA);
            return;
        }
        systemCameraRequested = false;
        busy = true;
        status.setText("Opening system camera…");
        updateControls();
        final int replace = replacement;
        final CompletableFuture<Void> operation = new CompletableFuture<>();
        synchronized (CaptureActivity.class) { activeCapture = operation; }
        IO.execute(() -> {
            try {
                File output;
                synchronized (store.queueLock) {
                    if (preferences.contains("cameraPending") || store.hasPendingTransfer()) {
                        throw new IOException("A previous photo operation needs recovery.");
                    }
                    output = store.cameraFile();
                    commit(preferences.edit().putString("cameraPending", output.getAbsolutePath())
                            .putInt("cameraReplacement", replace).putBoolean("cameraExternal", true));
                }
                runOnUiThread(() -> {
                    try {
                        if (destroyed || !getLifecycle().getCurrentState()
                                .isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)) {
                            completeCapture(preferences, store, output, operation,
                                    new IOException("Camera stopped before capture."));
                            return;
                        }
                        // Release CameraX's camera before another application acquires it.
                        systemCameraActive = true;
                        camera = null;
                        if (provider != null) provider.unbindAll();
                        systemCapture.launch(systemOutput(output));
                        endCapture(operation); // Do not wait for an external activity during recreation.
                    } catch (Exception error) {
                        systemCameraActive = false;
                        revokeSystemOutput(output);
                        completeCapture(preferences, store, output, operation,
                                new IOException("The system camera could not be opened.", error));
                    }
                });
            } catch (Exception error) {
                endCapture(operation);
                failStorage(error);
            }
        });
    }

    private void finishSystemCapture(boolean accepted) {
        systemCameraActive = false;
        busy = true;
        status.setText("Saving system camera result…");
        updateControls();
        final CompletableFuture<Void> operation = new CompletableFuture<>();
        synchronized (CaptureActivity.class) { activeCapture = operation; }
        IO.execute(() -> {
            try {
                File output;
                synchronized (store.queueLock) {
                    if (!preferences.getBoolean("cameraExternal", false)) {
                        throw new IOException("The system camera result has no pending output.");
                    }
                    output = ownedCapture(preferences.getString("cameraPending", ""));
                    revokeSystemOutput(output);
                    // A valid external JPEG is not accepted unless the camera returned success.
                    if (accepted) commit(preferences.edit().remove("cameraExternal"));
                }
                completeCapture(preferences, store, output, operation,
                        accepted ? null : new IOException("System camera capture was cancelled."));
            } catch (Exception error) {
                endCapture(operation);
                failStorage(error);
            }
        });
    }

    private void completeCapture(SharedPreferences prefs, OfflineStore storage,
                                 File output, CompletableFuture<Void> operation, Exception failure) {
        // Some callers run on main; all disk work, including fsync, stays on IO.
        IO.execute(() -> {
            try {
                synchronized (storage.queueLock) {
                    String rejected = null;
                    if (failure != null) {
                        commit(prefs.edit().remove("cameraPending").remove("cameraReplacement")
                                .remove("cameraExternal"));
                        output.delete();
                    } else {
                        // The camera has closed its output. Flush original bytes before the pointer.
                        try (RandomAccessFile file = new RandomAccessFile(output, "rw")) {
                            file.getFD().sync();
                        }
                        rejected = recoverCapture(prefs);
                    }
                    Draft draft = readDraft(prefs);
                    final String rejectionMessage = rejected;
                    runOnUiThread(() -> {
                        if (destroyed) return;
                        applyDraft(draft);
                        replacement = -1;
                        busy = false;
                        updateControls();
                        if (failure != null) message("Photo not captured. The previous page is unchanged. "
                                + failure.getMessage());
                        else if (rejectionMessage != null) message(rejectionMessage);
                        else strip.post(() -> strip.fullScroll(View.FOCUS_RIGHT));
                        if (leaveAfterSave) finish();
                        else if (camera == null
                                && checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                            startCamera();
                        }
                    });
                }
            } catch (Exception error) {
                failStorage(error);
            } finally {
                endCapture(operation);
            }
        });
    }

    private static void endCapture(CompletableFuture<Void> operation) {
        synchronized (CaptureActivity.class) {
            if (activeCapture == operation) activeCapture = null;
        }
        operation.complete(null);
    }

    /** CameraX output can be recovered; external output requires an explicit success result. */
    private static String recoverCapture(SharedPreferences prefs) throws Exception {
        String path = prefs.getString("cameraPending", "");
        if (path.isEmpty()) return null;
        File photo = ownedCapture(path);
        if (prefs.getBoolean("cameraExternal", false)) {
            commit(prefs.edit().remove("cameraPending").remove("cameraReplacement").remove("cameraExternal"));
            photo.delete();
            return "An interrupted system camera capture was not added. Previously saved pages are unchanged.";
        }
        JSONArray paths = new JSONArray(prefs.getString("draftPages", "[]"));
        int replace = prefs.getInt("cameraReplacement", -1);
        if (!completeJpeg(photo)) {
            // An interrupted write is never allowed to replace a previously saved page.
            commit(prefs.edit().remove("cameraPending").remove("cameraReplacement"));
            photo.delete();
            return "An interrupted photo was not added. Previously saved pages are unchanged.";
        }
        String old = null;
        if (replace >= 0) {
            if (replace >= paths.length()) throw new IOException("Retake page no longer exists.");
            old = paths.getString(replace);
            paths.put(replace, path);
        } else {
            if (paths.length() >= 100) {
                return rejectCapture(prefs, photo, "Maximum 100 pages per score.");
            }
            paths.put(path);
        }
        long bytes = 0;
        for (int i = 0; i < paths.length(); i++) {
            File page = ownedCapture(paths.getString(i));
            if (page.length() <= 0) throw new IOException("A saved page is missing or empty.");
            if (page.length() > FILE_LIMIT) {
                if (!page.equals(photo)) throw new IOException("A saved page exceeds 100 MB.");
                return rejectCapture(prefs, photo, "The new photo exceeds 100 MB.");
            }
            bytes += page.length();
        }
        if (bytes > DRAFT_LIMIT) {
            return rejectCapture(prefs, photo, "The new photo would exceed 250 MB. Use Next score.");
        }
        commit(prefs.edit().putString("draftPages", paths.toString())
                .remove("cameraPending").remove("cameraReplacement"));
        // The replacement is durably referenced before the old original is deleted.
        if (old != null && !old.equals(path)) ownedCapture(old).delete();
        return null;
    }

    private static String rejectCapture(SharedPreferences prefs, File photo, String reason)
            throws IOException {
        // A size-limit rejection is not a storage failure. Existing pages stay untouched.
        // If this commit fails, both the pending output and previous page are retained.
        commit(prefs.edit().remove("cameraPending").remove("cameraReplacement"));
        photo.delete();
        return reason + " Previously saved pages are unchanged.";
    }

    private static File ownedCapture(String path) throws IOException {
        File file = new File(path).getCanonicalFile();
        // cameraFile() uses this exact private directory and UUID filename convention.
        File directory = captureDirectory;
        if (directory == null) throw new IOException("Camera storage is not initialized.");
        if (!file.getName().matches("[0-9a-f-]{36}\\.jpg")
                || !file.getParentFile().equals(directory.getCanonicalFile())) {
            throw new IOException("Invalid private camera photo.");
        }
        return file;
    }

    private static boolean completeJpeg(File file) throws IOException {
        if (!file.isFile() || file.length() < 4) return false;
        try (RandomAccessFile input = new RandomAccessFile(file, "r")) {
            if (input.readUnsignedShort() != 0xffd8) return false;
            input.seek(input.length() - 2);
            if (input.readUnsignedShort() != 0xffd9) return false;
        }
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(file.getPath(), bounds);
        return bounds.outWidth > 0 && bounds.outHeight > 0;
    }

    private void queue(boolean close) {
        if (busy || storageBlocked) return;
        if (pages.isEmpty()) {
            if (close) finish();
            else message("Capture at least one page first.");
            return;
        }
        busy = true;
        replacement = -1;
        status.setText("Saving score to the upload queue…");
        updateControls();
        final String target = destination;
        final String title = draftTitle;
        final List<File> photos = new ArrayList<>();
        for (String path : pages) photos.add(new File(path));
        IO.execute(() -> {
            try {
                synchronized (store.queueLock) {
                    store.queueDraft(target, title, photos);
                    UploadService.schedule(getApplicationContext());
                    if (!close) ensureDraft();
                    Draft draft = close ? null : readDraft(preferences);
                    runOnUiThread(() -> {
                        if (destroyed) return;
                        busy = false;
                        if (close || leaveAfterSave) finish();
                        else {
                            applyDraft(draft);
                            updateControls();
                            message("Score queued. Ready for the next score.");
                        }
                    });
                }
            } catch (Exception error) {
                failStorage(error);
            }
        });
    }

    private void removePage(String path) {
        if (busy || storageBlocked) return;
        busy = true;
        updateControls();
        IO.execute(() -> {
            try {
                synchronized (store.queueLock) {
                    JSONArray paths = new JSONArray(preferences.getString("draftPages", "[]"));
                    for (int i = 0; i < paths.length(); i++) {
                        if (path.equals(paths.getString(i))) {
                            paths.remove(i);
                            commit(preferences.edit().putString("draftPages", paths.toString()));
                            ownedCapture(path).delete();
                            break;
                        }
                    }
                    Draft draft = readDraft(preferences);
                    runOnUiThread(() -> {
                        if (destroyed) return;
                        applyDraft(draft);
                        busy = false;
                        updateControls();
                        if (leaveAfterSave) finish();
                    });
                }
            } catch (Exception error) { failStorage(error); }
        });
    }

    private void rebuildThumbnails() {
        int generation = ++thumbnailGeneration;
        thumbnails.removeAllViews();
        Set<String> current = new HashSet<>(pages);
        for (String old : new ArrayList<>(thumbnailCache.keySet())) {
            if (!current.contains(old)) thumbnailCache.remove(old).recycle();
        }
        for (int i = 0; i < pages.size(); i++) {
            final String path = pages.get(i);
            LinearLayout tile = new LinearLayout(this);
            tile.setOrientation(LinearLayout.VERTICAL);
            ImageView image = new ImageView(this);
            image.setScaleType(ImageView.ScaleType.CENTER_CROP);
            image.setContentDescription("Preview page " + (i + 1));
            tile.addView(image, new LinearLayout.LayoutParams(dp(72), dp(72)));
            TextView label = new TextView(this);
            label.setText("Page " + (i + 1));
            label.setTextColor(Color.WHITE);
            label.setGravity(Gravity.CENTER);
            label.setTextSize(11);
            tile.addView(label);
            tile.setPadding(dp(4), 0, dp(4), 0);
            tile.setOnClickListener(v -> showPhoto(path));
            thumbnails.addView(tile);
            Bitmap cached = thumbnailCache.get(path);
            if (cached != null) image.setImageBitmap(cached);
            else IO.execute(() -> {
                Bitmap bitmap = null;
                try { bitmap = decodePhoto(path, 160); } catch (Exception ignored) { }
                final Bitmap decoded = bitmap;
                runOnUiThread(() -> {
                    if (decoded == null) return;
                    if (destroyed || generation != thumbnailGeneration || !pages.contains(path)) {
                        decoded.recycle();
                        return;
                    }
                    Bitmap existing = thumbnailCache.get(path);
                    if (existing != null) {
                        decoded.recycle();
                        image.setImageBitmap(existing);
                    } else {
                        thumbnailCache.put(path, decoded);
                        image.setImageBitmap(decoded);
                    }
                });
            });
        }
    }

    private void showPhoto(String path) {
        if (busy || storageBlocked || photoDialog != null) return;
        int index = pages.indexOf(path);
        if (index < 0) return;
        Dialog dialog = new Dialog(this);
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(8), dp(8), dp(8), dp(4));
        TextView title = new TextView(this);
        title.setText("Page " + (index + 1));
        title.setTextSize(20);
        title.setPadding(dp(8), dp(4), dp(8), dp(8));
        androidx.core.view.ViewCompat.setAccessibilityHeading(title, true);
        content.addView(title, new LinearLayout.LayoutParams(-1, -2));
        ImageView image = new ImageView(this);
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        image.setContentDescription("Photo of page " + (index + 1));
        image.setMinimumHeight(0);
        // Allocate all space between title and actions to the image, not AlertDialog panels.
        content.addView(image, new LinearLayout.LayoutParams(-1, 0, 1));
        LinearLayout actions = new LinearLayout(this);
        actions.setGravity(Gravity.CENTER);
        actions.addView(button("Retake", android.R.drawable.ic_menu_camera, () -> {
            replacement = pages.indexOf(path);
            dialog.dismiss();
            updateControls();
        }), new LinearLayout.LayoutParams(0, dp(64), 1));
        actions.addView(button("Remove", android.R.drawable.ic_menu_delete, () -> {
            dialog.dismiss();
            removePage(path);
        }), new LinearLayout.LayoutParams(0, dp(64), 1));
        actions.addView(button("Close", android.R.drawable.ic_menu_close_clear_cancel,
                dialog::dismiss), new LinearLayout.LayoutParams(0, dp(64), 1));
        content.addView(actions, new LinearLayout.LayoutParams(-1, -2));
        dialog.setContentView(content);
        final Bitmap[] bitmap = new Bitmap[1];
        photoDialog = dialog;
        dialog.setOnDismissListener(d -> {
            photoDialog = null;
            image.setImageDrawable(null);
            if (bitmap[0] != null) { bitmap[0].recycle(); bitmap[0] = null; }
        });
        dialog.show();
        Rect viewport = new Rect();
        getWindow().getDecorView().getWindowVisibleDisplayFrame(viewport);
        int width = viewport.width() > 0 ? viewport.width()
                : getResources().getDisplayMetrics().widthPixels;
        int height = viewport.height() > 0 ? viewport.height()
                : getResources().getDisplayMetrics().heightPixels;
        dialog.getWindow().setLayout(Math.min(dp(1000), Math.max(1, width - dp(24))),
                Math.max(1, height - dp(24)));
        IO.execute(() -> {
            try {
                Bitmap decoded = decodePhoto(path, 1400);
                runOnUiThread(() -> {
                    if (destroyed || !dialog.isShowing()) decoded.recycle();
                    else { bitmap[0] = decoded; image.setImageBitmap(decoded); }
                });
            } catch (Exception error) { runOnUiThread(() -> message("Cannot preview this photo.")); }
        });
    }

    private static Bitmap decodePhoto(String path, int maximum) throws IOException {
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(path, options);
        options.inSampleSize = 1;
        while (Math.max(options.outWidth, options.outHeight) / options.inSampleSize > maximum) {
            options.inSampleSize *= 2;
        }
        options.inJustDecodeBounds = false;
        Bitmap bitmap = BitmapFactory.decodeFile(path, options);
        if (bitmap == null) throw new IOException("Photo cannot be decoded.");
        try {
            ExifInterface exif = new ExifInterface(path);
            Matrix matrix = new Matrix();
            switch (exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, 1)) {
                case 2: matrix.setScale(-1, 1); break;
                case 3: matrix.setRotate(180); break;
                case 4: matrix.setScale(1, -1); break;
                case 5: matrix.setRotate(90); matrix.postScale(-1, 1); break;
                case 6: matrix.setRotate(90); break;
                case 7: matrix.setRotate(270); matrix.postScale(-1, 1); break;
                case 8: matrix.setRotate(270); break;
                default: break;
            }
            Bitmap oriented = Bitmap.createBitmap(bitmap, 0, 0, bitmap.getWidth(),
                    bitmap.getHeight(), matrix, true);
            if (oriented != bitmap) bitmap.recycle();
            return oriented;
        } catch (IOException | RuntimeException error) {
            bitmap.recycle();
            throw error;
        }
    }

    private void updateControls() {
        boolean enabled = !busy && !storageBlocked;
        shutter.setEnabled(enabled && camera != null && (pages.size() < 100 || replacement >= 0));
        systemCamera.setEnabled(enabled && (pages.size() < 100 || replacement >= 0));
        systemCamera.setContentDescription(replacement >= 0
                ? "Retake page " + (replacement + 1) + " with system camera" : "Capture page with system camera");
        next.setEnabled(enabled && !pages.isEmpty() && replacement < 0);
        finish.setEnabled(enabled && replacement < 0);
        cancelRetake.setVisibility(replacement >= 0 ? View.VISIBLE : View.GONE);
        cancelRetake.setEnabled(enabled);
        shutter.setText(replacement >= 0 ? "Retake page " + (replacement + 1) : "Capture page");
        if (enabled) status.setText(replacement >= 0
                ? "Capture a replacement, or cancel to keep the original."
                : pages.size() + " pages • Tap a thumbnail to review • " + destination);
    }

    private void failStorage(Exception error) {
        runOnUiThread(() -> {
            if (destroyed) return;
            busy = false;
            storageBlocked = true;
            status.setText("Photos retained. Free storage and reopen the camera. " + error.getMessage());
            updateControls();
            if (leaveAfterSave) finish();
        });
    }

    private static void commit(SharedPreferences.Editor editor) throws IOException {
        if (!editor.commit()) throw new IOException("Could not save photo draft.");
    }

    private void message(String text) {
        if (!destroyed) Toast.makeText(this, text, Toast.LENGTH_LONG).show();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @Override protected void onResume() {
        super.onResume();
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        state.putBoolean("systemCameraActive", systemCameraActive);
        state.putBoolean("systemCameraRequested", systemCameraRequested);
        super.onSaveInstanceState(state);
    }

    @Override protected void onPause() {
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        super.onPause();
    }

    @Override protected void onDestroy() {
        destroyed = true;
        if (photoDialog != null) photoDialog.dismiss();
        if (provider != null) provider.unbindAll();
        thumbnails.removeAllViews();
        for (Bitmap bitmap : thumbnailCache.values()) bitmap.recycle();
        thumbnailCache.clear();
        super.onDestroy();
    }
}
