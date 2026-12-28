package org.scorearchive.app;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

/** Public GitHub Releases only. Never uses the archive server or embeds a GitHub token. */
final class UpdateClient {
    static final String APK_NAME = "score-archive-android.apk";
    static final String MANIFEST_NAME = "score-archive-android.json";
    static final String RELEASES = "https://github.com/BlackSmith/score-archive/releases/download/";
    static final long MAX_APK = 200L * 1024 * 1024;
    private static final String LATEST =
            "https://api.github.com/repos/BlackSmith/score-archive/releases/latest";
    private static final Set<String> HOSTS = new HashSet<>(Arrays.asList(
            "api.github.com", "github.com", "release-assets.githubusercontent.com",
            "objects.githubusercontent.com", "github-releases.githubusercontent.com"));
    private volatile HttpURLConnection connection;
    private volatile boolean closed;

    static final class Release {
        final long code;
        final String version;
        final String url;
        final String sha256;
        final long size;

        Release(long code, String version, String url, String sha256, long size) {
            this.code = code;
            this.version = version;
            this.url = url;
            this.sha256 = sha256;
            this.size = size;
        }
    }

    Release latest() throws Exception {
        JSONObject release;
        HttpURLConnection upstream = open(LATEST);
        try {
            if (upstream.getResponseCode() == 404) return null;
            requireSuccess(upstream);
            release = json(upstream.getInputStream(), 1024 * 1024);
        } finally { upstream.disconnect(); }
        if (release.optBoolean("draft") || release.optBoolean("prerelease")) return null;
        JSONObject manifest = asset(release, MANIFEST_NAME);
        if (manifest == null || asset(release, APK_NAME) == null) return null;
        upstream = open(assetUrl(release, manifest, MANIFEST_NAME));
        JSONObject metadata;
        try {
            requireSuccess(upstream);
            metadata = json(upstream.getInputStream(), 64 * 1024);
        } finally { upstream.disconnect(); }
        return parse(release, metadata);
    }

    static Release parse(JSONObject release, JSONObject metadata) throws Exception {
        if (release.optBoolean("draft") || release.optBoolean("prerelease")) {
            throw new IOException("Only published stable releases can be installed.");
        }
        JSONObject apk = asset(release, APK_NAME);
        if (apk == null) throw new IOException("The release has no Android APK.");
        String version = metadata.getString("versionName");
        long code = metadata.getLong("versionCode");
        String digest = metadata.getString("sha256");
        long size = apk.getLong("size");
        if (code < 1 || code > Integer.MAX_VALUE || !version.matches("[0-9]+\\.[0-9]+\\.[0-9]+")
                || !release.getString("tag_name").equals("v" + version)
                || !digest.matches("[0-9a-f]{64}") || size < 1 || size > MAX_APK) {
            throw new IOException("Invalid Android release metadata.");
        }
        return new Release(code, version, assetUrl(release, apk, APK_NAME), digest, size);
    }

    private static JSONObject asset(JSONObject release, String name) throws Exception {
        JSONArray assets = release.getJSONArray("assets");
        JSONObject found = null;
        for (int i = 0; i < assets.length(); i++) {
            JSONObject item = assets.getJSONObject(i);
            if (name.equals(item.optString("name"))) {
                if (found != null) throw new IOException("Duplicate release asset.");
                found = item;
            }
        }
        return found;
    }

    private static String assetUrl(JSONObject release, JSONObject asset, String name) throws Exception {
        String tag = release.getString("tag_name");
        String url = asset.getString("browser_download_url");
        if (!tag.matches("v[0-9]+\\.[0-9]+\\.[0-9]+") || !url.equals(RELEASES + tag + "/" + name)) {
            throw new IOException("The update asset is outside the configured repository.");
        }
        return url;
    }

    File download(Context context, Release release) throws Exception {
        File directory = new File(context.getCacheDir(), "updates");
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Cannot create update cache.");
        File[] leftovers = directory.listFiles();
        if (leftovers != null) {
            for (File file : leftovers) {
                if (file.getName().startsWith("download-") && file.getName().endsWith(".apk")) file.delete();
            }
        }
        File partial = File.createTempFile("download-", ".apk", directory);
        HttpURLConnection upstream = null;
        try {
            upstream = open(release.url);
            requireSuccess(upstream);
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long total = 0;
            try (InputStream input = upstream.getInputStream(); FileOutputStream output = new FileOutputStream(partial)) {
                byte[] buffer = new byte[64 * 1024];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    if (closed || Thread.currentThread().isInterrupted()) throw new IOException("Download cancelled.");
                    total += count;
                    if (total > release.size || total > MAX_APK) throw new IOException("Update exceeds its declared size.");
                    digest.update(buffer, 0, count);
                    output.write(buffer, 0, count);
                }
                output.getFD().sync();
            }
            if (total != release.size || !hex(digest.digest()).equals(release.sha256)) {
                throw new IOException("The downloaded APK failed its size/checksum check.");
            }
            verifyApk(context, partial, release.code, release.version);
            File target = cachedApk(context);
            if (target.exists() && !target.delete()) throw new IOException("Cannot replace the cached update.");
            if (!partial.renameTo(target)) throw new IOException("Cannot save the verified update.");
            return target;
        } finally {
            if (upstream != null) upstream.disconnect();
            partial.delete();
        }
    }

    static File cachedApk(Context context) {
        return new File(context.getCacheDir(), "updates/update.apk");
    }

    static void verifyApk(Context context, File apk, long expectedCode, String expectedVersion) throws Exception {
        if (!apk.isFile() || apk.length() < 1 || apk.length() > MAX_APK) throw new IOException("The cached APK is missing or invalid.");
        PackageManager manager = context.getPackageManager();
        int flags = Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
        PackageInfo candidate = manager.getPackageArchiveInfo(apk.getAbsolutePath(), flags);
        PackageInfo installed = manager.getPackageInfo(context.getPackageName(), flags);
        verifyPackage(installed, candidate, expectedCode, expectedVersion);
    }

    static void verifyPackage(PackageInfo installed, PackageInfo candidate, long expectedCode,
                              String expectedVersion) throws IOException {
        if (candidate == null || !installed.packageName.equals(candidate.packageName)
                || versionCode(candidate) <= versionCode(installed)
                || (expectedCode > 0 && versionCode(candidate) != expectedCode)
                || (expectedVersion != null && !expectedVersion.equals(candidate.versionName))
                || candidate.applicationInfo == null || candidate.applicationInfo.minSdkVersion > Build.VERSION.SDK_INT) {
            throw new IOException("This APK is not a newer compatible version of this application.");
        }
        Signature[] current = signatures(installed);
        Signature[] next = signatures(candidate);
        if (current == null || next == null || current.length == 0 || next.length == 0
                || !new HashSet<>(Arrays.asList(current)).equals(new HashSet<>(Arrays.asList(next)))) {
            throw new IOException("The APK signing key does not match the installed app. Do not uninstall the app.");
        }
    }

    private static Signature[] signatures(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28
                ? (info.signingInfo == null ? null : info.signingInfo.getApkContentsSigners()) : info.signatures;
    }

    static long versionCode(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    static void validateUrl(URL url) throws IOException {
        if (!"https".equals(url.getProtocol()) || !HOSTS.contains(url.getHost().toLowerCase(Locale.ROOT))
                || url.getUserInfo() != null || (url.getPort() != -1 && url.getPort() != 443)
                || url.getRef() != null) throw new IOException("Untrusted update URL.");
    }

    private HttpURLConnection open(String address) throws Exception {
        URL url = new URL(address);
        for (int redirects = 0; redirects <= 5; redirects++) {
            if (closed || Thread.currentThread().isInterrupted()) throw new IOException("Update check cancelled.");
            validateUrl(url);
            HttpURLConnection upstream = (HttpURLConnection) url.openConnection();
            connection = upstream;
            upstream.setInstanceFollowRedirects(false);
            upstream.setConnectTimeout(15000);
            upstream.setReadTimeout(30000);
            upstream.setRequestProperty("User-Agent", "ScoreArchive-Android/" + BuildConfig.VERSION_NAME);
            upstream.setRequestProperty("Accept", "api.github.com".equals(url.getHost())
                    ? "application/vnd.github+json" : "application/octet-stream");
            upstream.setRequestProperty("Accept-Encoding", "identity");
            try {
                int status = upstream.getResponseCode();
                if (status != 301 && status != 302 && status != 303 && status != 307 && status != 308) return upstream;
                String location = upstream.getHeaderField("Location");
                if (location == null) throw new IOException("Update redirect has no destination.");
                url = new URL(url, location);
            } catch (Exception error) {
                upstream.disconnect();
                throw error;
            }
            upstream.disconnect();
        }
        throw new IOException("Too many update redirects.");
    }

    private static void requireSuccess(HttpURLConnection upstream) throws IOException {
        if (upstream.getResponseCode() != 200) throw new IOException("GitHub returned HTTP " + upstream.getResponseCode() + ".");
    }

    private JSONObject json(InputStream stream, int limit) throws Exception {
        try (InputStream input = stream; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = input.read(buffer)) != -1) {
                if (closed || Thread.currentThread().isInterrupted()) throw new IOException("Update check cancelled.");
                if (output.size() + count > limit) throw new IOException("Update metadata is too large.");
                output.write(buffer, 0, count);
            }
            return new JSONObject(output.toString(StandardCharsets.UTF_8.name()));
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder();
        for (byte value : bytes) text.append(String.format(Locale.ROOT, "%02x", value & 255));
        return text.toString();
    }

    void close() {
        closed = true;
        HttpURLConnection upstream = connection;
        if (upstream != null) upstream.disconnect();
    }
}
