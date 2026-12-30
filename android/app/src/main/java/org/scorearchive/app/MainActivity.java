package org.scorearchive.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Packaged UI with one automatically connected library and private local snapshots. */
public class MainActivity extends Activity {
    private static final String DEFAULT_SERVER = "http://127.0.0.1:5000";
    private static final String APP_ORIGIN = "https://offline.scorearchive.invalid";
    private static final int PICK_FILES = 1;
    private static final int CAPTURE = 2;
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final ExecutorService uploads = Executors.newSingleThreadExecutor();
    private final ExecutorService downloads = Executors.newSingleThreadExecutor();
    private final Handler timer = new Handler(Looper.getMainLooper());
    private volatile String server;
    private volatile JSONArray remote = new JSONArray();
    private volatile boolean online;
    private volatile boolean busy;
    private volatile String error = "";
    private volatile boolean destroyed;
    private boolean probing;
    private boolean syncing;
    private boolean foreground;
    private boolean reading;
    private OfflineStore store;
    private AppUpdater updater;
    private WebView web;
    private FrameLayout content;
    private View fullscreenView;
    private WebChromeClient.CustomViewCallback fullscreenCallback;
    private ValueCallback<Uri[]> fileCallback;
    private final Runnable retry = new Runnable() {
        @Override public void run() {
            if (!foreground || destroyed) return;
            refresh();
            sync();
            if (!reading) updater.check(false);
            timer.postDelayed(this, 10000);
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        server = getPreferences(MODE_PRIVATE).getString("server", DEFAULT_SERVER);
        store = OfflineStore.shared(this);
        updater = new AppUpdater(this, () -> foreground && !reading);
        content = new FrameLayout(this);
        content.setBackgroundColor(Color.rgb(248, 249, 246));
        web = new WebView(this);
        content.addView(web, new FrameLayout.LayoutParams(-1, -1));
        setContentView(content);
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        // The packaged HTTPS origin may talk to a user-configured private HTTP backend.
        // Interception restricts every network resource to that backend's API only.
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        web.addJavascriptInterface(new TabletBridge(), "ScoreTablet");
        web.setWebViewClient(new WebViewClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (!sameOrigin(uri, APP_ORIGIN)) {
                    if (sameOrigin(uri, server) && uri.getPath() != null
                        && uri.getPath().startsWith("/api/")) {
                        if ("GET".equals(request.getMethod())) return remoteGet(uri, request);
                        return null;
                    }
                    return response(403, "Forbidden");
                }
                String path = uri.getPath() == null ? "/" : uri.getPath();
                if (path.startsWith("/tablet/files/")) {
                    return store.intercept(server, "/api/files/" + path.substring("/tablet/files/".length()));
                }
                if (path.startsWith("/tablet/prepared-pages/")) {
                    return store.intercept(server, "/api/prepared-pages/" + path.substring("/tablet/prepared-pages/".length()));
                }
                if (path.startsWith("/tablet/musicxml/")) {
                    return store.intercept(server, "/api/musicxml/" + path.substring("/tablet/musicxml/".length()));
                }
                // Kept for older downloaded-reader links; new library state comes from the bridge.
                if (path.startsWith("/api/")) return store.intercept(server, path);
                try {
                    if (path.contains("..") || path.contains("\\")) return response(403, "Forbidden");
                    String asset = "frontend/" + ("/".equals(path) ? "index.html" : path.substring(1));
                    String mime = path.endsWith(".js") || path.endsWith(".mjs") ? "application/javascript"
                        : path.endsWith(".css") ? "text/css" : path.endsWith(".svg") ? "image/svg+xml"
                        : path.endsWith(".png") ? "image/png" : "text/html";
                    Map<String, String> headers = new LinkedHashMap<>();
                    headers.put("Cache-Control", "no-store");
                    String websocketOrigin = Uri.parse(server).buildUpon()
                            .scheme(server.startsWith("https:") ? "wss" : "ws")
                            .path("").query(null).fragment(null).build().toString();
                    headers.put("Content-Security-Policy", "default-src 'self'; script-src 'self'; "
                        + "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: " + server + "; "
                        + "connect-src 'self' " + server + " " + websocketOrigin + "; worker-src 'self' blob:; "
                        + "frame-src 'none'; object-src 'none'; base-uri 'none'");
                    return new WebResourceResponse(mime, "UTF-8", 200, "OK", headers, getAssets().open(asset));
                } catch (Exception exception) { return response(404, "Not Found"); }
            }

            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (sameOrigin(request.getUrl(), APP_ORIGIN)) return false;
                openExternal(request.getUrl());
                return true;
            }

            @Override public void onPageFinished(WebView view, String url) { publish(); }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"application/pdf", "image/*"});
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try { startActivityForResult(intent, PICK_FILES); }
                catch (ActivityNotFoundException exception) {
                    fileCallback.onReceiveValue(null);
                    fileCallback = null;
                    message("No file picker is available.");
                }
                return true;
            }

            @Override public void onShowCustomView(View view, CustomViewCallback callback) {
                if (fullscreenView != null) { callback.onCustomViewHidden(); return; }
                fullscreenView = view;
                fullscreenCallback = callback;
                content.addView(view, new FrameLayout.LayoutParams(-1, -1));
                web.setVisibility(View.GONE);
                setReading(true);
            }
            @Override public void onHideCustomView() { exitReading(); }
        });
        web.setDownloadListener((url, agent, disposition, type, length) -> openExternal(Uri.parse(url)));
        web.loadUrl(APP_ORIGIN + "/");
        io.execute(() -> {
            try { store.recoverTransfers(); }
            catch (Exception exception) { error = "Photo recovery needs attention: " + exception.getMessage(); }
            publish();
        });
        UploadService.schedule(this);
    }

    private static WebResourceResponse response(int code, String reason) {
        return new WebResourceResponse("text/plain", "UTF-8", code, reason, Collections.emptyMap(),
            new ByteArrayInputStream(reason.getBytes(StandardCharsets.UTF_8)));
    }

    private static boolean sameOrigin(Uri uri, String origin) {
        Uri base = Uri.parse(origin);
        return base.getScheme() != null && base.getHost() != null
            && base.getScheme().equalsIgnoreCase(uri.getScheme())
            && base.getHost().equalsIgnoreCase(uri.getHost()) && effectivePort(base) == effectivePort(uri);
    }

    private static int effectivePort(Uri uri) {
        return uri.getPort() == -1 ? ("https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80) : uri.getPort();
    }

    /** GET resources stream through native HTTP so redirects cannot escape the API allowlist. */
    private WebResourceResponse remoteGet(Uri uri, WebResourceRequest request) {
        java.net.HttpURLConnection connection = null;
        try {
            connection = (java.net.HttpURLConnection) new java.net.URL(uri.toString()).openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setConnectTimeout(15000);
            connection.setReadTimeout(60000);
            connection.setRequestProperty("Accept-Encoding", "identity");
            connection.setRequestProperty("Origin", APP_ORIGIN);
            for (Map.Entry<String, String> header : request.getRequestHeaders().entrySet()) {
                if ("Range".equalsIgnoreCase(header.getKey())) connection.setRequestProperty("Range", header.getValue());
            }
            int code = connection.getResponseCode();
            if (code >= 300 && code < 400) {
                connection.disconnect();
                return response(502, "API redirects are not supported");
            }
            Map<String, String> headers = new LinkedHashMap<>();
            for (Map.Entry<String, java.util.List<String>> header : connection.getHeaderFields().entrySet()) {
                if (header.getKey() != null && !"Transfer-Encoding".equalsIgnoreCase(header.getKey())
                    && !"Connection".equalsIgnoreCase(header.getKey())) {
                    headers.put(header.getKey(), String.join(", ", header.getValue()));
                }
            }
            String type = connection.getContentType();
            if (type == null) type = "application/octet-stream";
            String mime = type.split(";", 2)[0].trim();
            java.io.InputStream input = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            if (input == null) input = new ByteArrayInputStream(new byte[0]);
            final java.net.HttpURLConnection upstream = connection;
            java.io.InputStream stream = new java.io.FilterInputStream(input) {
                @Override public void close() throws java.io.IOException {
                    try { super.close(); } finally { upstream.disconnect(); }
                }
            };
            String reason = connection.getResponseMessage();
            return new WebResourceResponse(mime, mime.startsWith("text/") || mime.contains("json") ? "UTF-8" : null,
                code, reason == null || reason.isEmpty() ? "Response" : reason, headers, stream);
        } catch (Exception exception) {
            if (connection != null) connection.disconnect();
            return response(502, "Server unavailable");
        }
    }

    private final class TabletBridge {
        @JavascriptInterface public void postMessage(String raw) {
            if (raw == null || raw.length() > 8192 || destroyed) return;
            runOnUiThread(() -> {
                // Only packaged scripts run here: no remote HTML, frames, or remote scripts.
                if (destroyed || web.getUrl() == null || !sameOrigin(Uri.parse(web.getUrl()), APP_ORIGIN)) return;
                try {
                    JSONObject message = new JSONObject(raw);
                    String id = message.optString("id");
                    switch (message.getString("action")) {
                        case "refresh": error = ""; publish(); refresh(); break;
                        case "settings": showSettings(); break;
                        case "photos": openCamera(); break;
                        case "uploads": showUploads(); break;
                        case "download": download(id); break;
                        case "remove": confirmRemoval(id); break;
                        case "reading": setReading(true); break;
                        case "endReading": exitReading(); break;
                        default: break;
                    }
                } catch (Exception exception) { message("Cannot complete this action."); }
            });
        }
    }

    private void refresh() {
        if (probing || destroyed) return;
        probing = true;
        final String destination = server;
        network.execute(() -> {
            JSONArray documents = new JSONArray();
            boolean available = false;
            try {
                documents = store.remoteDocuments(destination);
                available = true;
            } catch (Exception ignored) { /* Connectivity is shown as state, not a blocking dialog. */ }
            final JSONArray result = documents;
            final boolean connected = available;
            runOnUiThread(() -> {
                probing = false;
                if (destroyed) return;
                if (destination.equals(server)) {
                    remote = result;
                    online = connected;
                    publish();
                } else refresh();
            });
        });
    }

    private void publish() {
        if (destroyed) return;
        runOnUiThread(() -> {
        if (destroyed) return;
        final String destination = server;
        final JSONArray serverDocuments = remote;
        final boolean connected = online;
        io.execute(() -> {
            try {
                JSONArray local = store.documents(destination);
                JSONArray queued = store.pending();
                int photos = 0;
                for (int i = 0; i < queued.length(); i++) photos += queued.getJSONObject(i).optInt("photo_count");
                LinkedHashMap<String, JSONObject> merged = new LinkedHashMap<>();
                if (connected) for (int i = 0; i < serverDocuments.length(); i++) {
                    JSONObject doc = new JSONObject(serverDocuments.getJSONObject(i).toString());
                    doc.put("local_available", false).put("remote_available", true);
                    merged.put(doc.getString("id"), doc);
                }
                for (int i = 0; i < local.length(); i++) {
                    JSONObject doc = new JSONObject(local.getJSONObject(i).toString());
                    JSONObject remoteDoc = merged.get(doc.getString("id"));
                    boolean remoteAvailable = remoteDoc != null;
                    if (remoteAvailable) for (String key : new String[]{
                        "title", "composer", "instrument", "tags", "notes", "created_at", "document_title", "omr_available"
                    }) if (remoteDoc.has(key)) doc.put(key, remoteDoc.get(key));
                    doc.put("local_available", true).put("remote_available", remoteAvailable);
                    merged.put(doc.getString("id"), doc);
                }
                JSONArray documents = new JSONArray();
                for (JSONObject doc : merged.values()) documents.put(doc);
                JSONObject state = new JSONObject().put("server", destination).put("online", connected)
                    .put("documents", documents).put("pendingPhotos", photos).put("busy", busy).put("error", error);
                runOnUiThread(() -> {
                    if (!destroyed && destination.equals(server)) web.evaluateJavascript(
                        "window.dispatchEvent(new CustomEvent('tablet-state',{detail:" + state + "}));", null);
                });
            } catch (Exception exception) {
                runOnUiThread(() -> message("Cannot read the local library: " + exception.getMessage()));
            }
        });
        });
    }

    private void sync() {
        if (syncing || destroyed) return;
        syncing = true;
        uploads.execute(() -> {
            try { store.sync(); }
            finally { runOnUiThread(() -> { syncing = false; if (!destroyed) publish(); }); }
        });
    }

    private void download(String id) {
        if (busy) return;
        if (!online) { message("Connect to your server before downloading a score."); return; }
        JSONObject selected = null;
        for (int i = 0; i < remote.length(); i++) {
            JSONObject doc = remote.optJSONObject(i);
            if (doc != null && id.equals(doc.optString("id"))) selected = doc;
        }
        if (selected == null) { message("This score is not available on the server."); return; }
        final JSONObject document = selected;
        final String destination = server;
        busy = true;
        error = "";
        publish();
        downloads.execute(() -> {
            try { store.download(destination, document); }
            catch (Exception exception) { error = "Download failed; previous local copies are unchanged. " + exception.getMessage(); }
            finally { busy = false; publish(); }
        });
    }

    private void confirmRemoval(String id) {
        if (busy) return;
        final String destination = server;
        new AlertDialog.Builder(this).setTitle("Remove local download?")
            .setMessage("Only the tablet copy will be removed. The server copy will remain available when connected.")
            .setNegativeButton("Cancel", null).setPositiveButton("Remove", (dialog, which) -> {
                io.execute(() -> {
                    try { store.remove(destination, id); }
                    catch (Exception exception) { error = "Cannot remove local copy: " + exception.getMessage(); }
                    publish();
                });
            }).show();
    }

    private void showSettings() {
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        input.setText(server);
        LinearLayout holder = new LinearLayout(this);
        int padding = Math.round(20 * getResources().getDisplayMetrics().density);
        holder.setPadding(padding, 0, padding, 0);
        holder.addView(input, new LinearLayout.LayoutParams(-1, -2));
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Settings")
            .setMessage("App version " + BuildConfig.VERSION_NAME + " (" + BuildConfig.VERSION_CODE + ")\n"
                + (online ? "Connected" : "Server unavailable — showing local scores")
                + "\nServer root URL. Use trusted HTTPS or a trusted private network. "
                + "Downloads stay separate for each server; queued photos keep their original destination.")
            .setView(holder).setNegativeButton("Cancel", null).setPositiveButton("Save connection", null)
            .setNeutralButton("Check for updates", (ignored, which) -> updater.check(true)).create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String value = input.getText().toString().trim();
            Uri uri = Uri.parse(value);
            try {
                if (new java.net.URI(value).getHost() == null) throw new java.net.URISyntaxException(value, "Missing host");
            } catch (java.net.URISyntaxException invalid) {
                input.setError("Enter a valid server root URL."); return;
            }
            if (!("http".equals(uri.getScheme()) || "https".equals(uri.getScheme()))
                || uri.getHost() == null || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null
                || (uri.getPort() != -1 && (uri.getPort() < 1 || uri.getPort() > 65535))
                || (uri.getPath() != null && !uri.getPath().isEmpty() && !"/".equals(uri.getPath()))) {
                input.setError("Use a server root URL such as https://scores.example.com");
                return;
            }
            server = value.endsWith("/") ? value.substring(0, value.length() - 1) : value;
            getPreferences(MODE_PRIVATE).edit().putString("server", server).apply();
            online = false;
            remote = new JSONArray();
            error = "";
            publish();
            refresh();
            web.loadUrl(APP_ORIGIN + "/");
            dialog.dismiss();
        }));
        dialog.show();
    }

    private void openCamera() {
        Intent intent = new Intent(this, CaptureActivity.class);
        intent.putExtra("server", server);
        startActivityForResult(intent, CAPTURE);
    }

    private void showUploads() {
        io.execute(() -> {
            JSONArray jobs = store.pending();
            runOnUiThread(() -> {
                if (destroyed) return;
                String[] labels = new String[jobs.length()];
                int total = 0;
                for (int i = 0; i < labels.length; i++) {
                    JSONObject job = jobs.optJSONObject(i);
                    total += job.optInt("photo_count");
                    labels[i] = job.optString("title") + " · " + job.optInt("photo_count") + " photos\n"
                        + job.optString("server") + (job.optString("error").isEmpty() ? "" : "\n" + job.optString("error"));
                }
                AlertDialog.Builder dialog = new AlertDialog.Builder(this).setTitle("Upload queue · " + total + " photos");
                if (labels.length == 0) dialog.setMessage("No photos are waiting for upload.");
                else dialog.setItems(labels, (ignored, index) -> {
                    JSONObject job = jobs.optJSONObject(index);
                    new AlertDialog.Builder(this).setTitle(job.optString("title"))
                        .setMessage("Destination: " + job.optString("server") + "\n" + job.optString("error")
                            + "\nPhotos stay on the tablet until the server confirms the upload.")
                        .setPositiveButton("Review photos", (d, w) -> io.execute(() -> {
                            try {
                                store.editDraft(job.optString("id"));
                                runOnUiThread(() -> { if (!destroyed) openCamera(); });
                            } catch (Exception exception) { runOnUiThread(() -> message(exception.getMessage())); }
                            publish();
                        }))
                        .setNegativeButton("Close", null)
                        .setNeutralButton("Delete…", (d, w) -> new AlertDialog.Builder(this)
                            .setMessage("Permanently delete these unuploaded photos?")
                            .setNegativeButton("Cancel", null).setPositiveButton("Delete", (c, a) -> io.execute(() -> {
                                try { store.deletePending(job.optString("id")); }
                                catch (Exception exception) { runOnUiThread(() -> message(exception.getMessage())); }
                                publish();
                            })).show()).show();
                });
                dialog.setPositiveButton("Sync now", (d, w) -> { sync(); refresh(); })
                    .setNegativeButton("Close", null).show();
            });
        });
    }

    private void openExternal(Uri uri) {
        if (!"https".equals(uri.getScheme()) && !"http".equals(uri.getScheme())) return;
        try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); }
        catch (ActivityNotFoundException exception) { message("No browser is available."); }
    }

    private void message(String text) {
        if (!destroyed) Toast.makeText(this, text == null ? "Operation failed." : text, Toast.LENGTH_LONG).show();
    }

    private void setReading(boolean enabled) {
        reading = enabled;
        if (enabled) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(!enabled);
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                if (enabled) {
                    controller.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                    controller.hide(WindowInsets.Type.systemBars());
                } else controller.show(WindowInsets.Type.systemBars());
            }
        } else getWindow().getDecorView().setSystemUiVisibility(enabled
            ? View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            : View.SYSTEM_UI_FLAG_VISIBLE);
    }

    private void exitReading() {
        if (fullscreenView != null) {
            content.removeView(fullscreenView);
            fullscreenView = null;
            web.setVisibility(View.VISIBLE);
            WebChromeClient.CustomViewCallback callback = fullscreenCallback;
            fullscreenCallback = null;
            if (callback != null) callback.onCustomViewHidden();
        }
        setReading(false);
        if (!destroyed) web.evaluateJavascript("window.dispatchEvent(new Event('tablet-reading-ended'));", null);
    }

    @Override public void onBackPressed() {
        if (reading) exitReading();
        else if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == PICK_FILES && fileCallback != null) {
            fileCallback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            fileCallback = null;
        }
        if (requestCode == CAPTURE) { publish(); refresh(); sync(); }
        if (requestCode == AppUpdater.INSTALL_PERMISSION) updater.permissionResult();
    }

    @Override protected void onPause() {
        foreground = false;
        updater.pause();
        timer.removeCallbacks(retry);
        web.onPause();
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        super.onPause();
    }

    @Override protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        if (reading) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        foreground = true;
        updater.resume();
        timer.removeCallbacks(retry);
        timer.post(retry);
    }

    @Override protected void onDestroy() {
        destroyed = true;
        updater.close();
        timer.removeCallbacks(retry);
        io.shutdownNow();
        network.shutdownNow();
        uploads.shutdownNow();
        downloads.shutdownNow();
        if (fileCallback != null) fileCallback.onReceiveValue(null);
        web.removeJavascriptInterface("ScoreTablet");
        content.removeAllViews();
        web.destroy();
        super.onDestroy();
    }
}
