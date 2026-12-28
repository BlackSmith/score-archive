package org.scorearchive.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import java.io.File;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.BooleanSupplier;

/** Foreground update offers; downloading and installation always require user consent. */
final class AppUpdater {
    static final int INSTALL_PERMISSION = 3;
    private static final long INTERVAL = 6 * 60 * 60 * 1000L;
    private final Activity activity;
    private final SharedPreferences preferences;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final UpdateClient client = new UpdateClient();
    private final BooleanSupplier mayOffer;
    private boolean busy;
    private boolean closed;
    private boolean foreground;
    private boolean installWhenResumed;
    private AlertDialog dialog;

    AppUpdater(Activity activity, BooleanSupplier mayOffer) {
        this.activity = activity;
        this.mayOffer = mayOffer;
        preferences = activity.getSharedPreferences("updates", Activity.MODE_PRIVATE);
    }

    void check(boolean manual) {
        if (closed || busy || (dialog != null && dialog.isShowing())) return;
        long now = System.currentTimeMillis();
        long last = preferences.getLong("lastAttempt", 0);
        if (!manual && now >= last && now - last < INTERVAL) return;
        busy = true;
        preferences.edit().putLong("lastAttempt", now).apply();
        if (manual) message("Checking GitHub Releases for updates…");
        worker.execute(() -> {
            try {
                UpdateClient.Release release = client.latest();
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (closed || activity.isFinishing()) return;
                    if (release == null || release.code <= BuildConfig.VERSION_CODE) {
                        if (manual) message("No newer published Android release is available.");
                        return;
                    }
                    if (!manual && (!mayOffer.getAsBoolean() || !activity.hasWindowFocus()
                            || preferences.getLong("lastOffered", 0) == release.code)) return;
                    preferences.edit().putLong("lastOffered", release.code).apply();
                    dialog = new AlertDialog.Builder(activity).setTitle("Application update available")
                            .setMessage("Version " + release.version + " is available (installed: "
                                    + BuildConfig.VERSION_NAME + ").\nDownload the APK from GitHub and open Android's installer? "
                                    + "Your scores, photo drafts and upload queue will be preserved.")
                            .setNegativeButton("Later", null)
                            .setPositiveButton("Download update", (ignored, which) -> download(release)).show();
                });
            } catch (Exception error) {
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (!closed && manual) message("Update check failed. " + error.getMessage());
                });
            }
        });
    }

    private void download(UpdateClient.Release release) {
        if (closed || busy) return;
        busy = true;
        message("Downloading update. Keep the application open…");
        worker.execute(() -> {
            try {
                client.download(activity.getApplicationContext(), release);
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (!closed && !activity.isFinishing()) installDownloaded();
                });
            } catch (Exception error) {
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (!closed) message("Update download failed. " + error.getMessage());
                });
            }
        });
    }

    void installDownloaded() {
        if (closed || busy) return;
        if (!foreground) {
            installWhenResumed = true;
            return;
        }
        if (!activity.getPackageManager().canRequestPackageInstalls()) {
            dialog = new AlertDialog.Builder(activity).setTitle("Allow application updates")
                    .setMessage("Allow Score Archive to install apps from this source, then return here. "
                            + "Android will still ask you to confirm each update. Do not uninstall the existing app.")
                    .setNegativeButton("Cancel", null)
                    .setPositiveButton("Open settings", (ignored, which) -> {
                        try {
                            activity.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:" + activity.getPackageName())), INSTALL_PERMISSION);
                        } catch (Exception error) { message("Cannot open installation settings. " + error.getMessage()); }
                    }).show();
            return;
        }
        busy = true;
        worker.execute(() -> {
            try {
                File apk = UpdateClient.cachedApk(activity);
                // Recheck the cached file immediately before handing it to the installer.
                UpdateClient.verifyApk(activity, apk, 0, null);
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (closed || activity.isFinishing()) return;
                    if (!foreground) {
                        installWhenResumed = true;
                        return;
                    }
                    Uri uri = FileProvider.getUriForFile(activity, activity.getPackageName() + ".updates", apk);
                    Intent install = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    install.setClipData(ClipData.newRawUri("Application update", uri));
                    try { activity.startActivity(install); }
                    catch (Exception error) { message("Cannot open Android's installer. " + error.getMessage()); }
                });
            } catch (Exception error) {
                activity.runOnUiThread(() -> {
                    busy = false;
                    if (!closed) message("Update cannot be installed. " + error.getMessage());
                });
            }
        });
    }

    void permissionResult() {
        if (activity.getPackageManager().canRequestPackageInstalls()) installDownloaded();
        else message("Installation was not allowed. Your application data is unchanged.");
    }

    void resume() {
        foreground = true;
        if (installWhenResumed) {
            installWhenResumed = false;
            installDownloaded();
        }
    }

    void pause() {
        foreground = false;
    }

    private void message(String text) {
        if (!closed) Toast.makeText(activity, text, Toast.LENGTH_LONG).show();
    }

    void close() {
        closed = true;
        if (dialog != null) dialog.dismiss();
        client.close();
        worker.shutdownNow();
    }
}
