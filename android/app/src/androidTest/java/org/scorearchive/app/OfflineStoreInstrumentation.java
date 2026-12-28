package org.scorearchive.app;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.provider.MediaStore;
import android.util.Log;
import android.webkit.WebResourceResponse;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;

/** Dependency-free device tests; all storage and HTTP traffic are test-owned. */
public final class OfflineStoreInstrumentation extends Instrumentation {
    private static final byte[] ORIGINAL = {37, 80, 68, 70, 0, -1, 10};
    private static final byte[] PREPARED = {-119, 80, 78, 71, 0, 10};
    private static final byte[] MUSICXML = "<score-partwise version=\"4.0\"/>".getBytes(StandardCharsets.UTF_8);
    private static final byte[] PHOTO = {-1, -40, 0, 19, -1, -39};
    private File testRoot;
    private Context isolatedContext;
    private final Set<String> preferenceNames = new HashSet<>();
    private final StringBuilder progress = new StringBuilder();

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        int code = Activity.RESULT_OK;
        try {
            testRoot = new File(getTargetContext().getCacheDir(),
                    "offline-instrumentation-" + UUID.randomUUID());
            check(testRoot.mkdir(), "Create isolated storage");
            isolatedContext = new ContextWrapper(getTargetContext()) {
                @Override public File getFilesDir() {
                    return testRoot;
                }

                @Override public Context getApplicationContext() {
                    return this;
                }

                @Override public SharedPreferences getSharedPreferences(String name, int mode) {
                    String isolatedName = testRoot.getName() + "-" + name;
                    preferenceNames.add(isolatedName);
                    return super.getSharedPreferences(isolatedName, mode);
                }
            };
            try (Fixture server = new Fixture(); Fixture other = new Fixture()) {
                snapshots(server, other);
                progress.append("PASS snapshots, persistence, failed updates, server isolation, removal\n");
                uploads(server, other);
                progress.append("PASS durable queue, retry identity, response validation, editable drafts\n");
                draftTransfers(server, other);
                interruptedTransfers(server);
                cameraDraftRecovery();
                systemCameraIntent();
                applicationUpdates();
                captureDuringUpload(server);
                progress.append("PASS draft transfer, isolated preferences, independent editable photos\n");
                server.assertHealthy();
                other.assertHealthy();
            }
        } catch (Throwable failure) {
            code = Activity.RESULT_CANCELED;
            progress.append("FAIL\n").append(Log.getStackTraceString(failure));
        } finally {
            try {
                for (String name : preferenceNames) {
                    check(getTargetContext().deleteSharedPreferences(name),
                            "Remove isolated preferences " + name);
                }
                if (testRoot != null && testRoot.exists()) {
                    deleteOwned(testRoot);
                }
            } catch (Throwable failure) {
                code = Activity.RESULT_CANCELED;
                progress.append("\nCleanup failed\n").append(Log.getStackTraceString(failure));
            }
            result.putString("stream", progress.toString());
            finish(code, result);
        }
    }

    private void snapshots(Fixture server, Fixture other) throws Exception {
        OfflineStore store = new OfflineStore(isolatedContext);
        JSONObject document = store.remoteDocuments(server.origin()).getJSONObject(0);
        equal(0, store.documents(server.origin()).length(), "Initially empty");
        store.download(server.origin(), document);
        equal(1, store.documents(server.origin()).length(), "Complete snapshot listed");
        equal("Fixture score", store.documents(server.origin()).getJSONObject(0)
                .getString("title"), "Snapshot metadata");
        resource(store, server.origin(), "/api/files/original", "application/pdf", ORIGINAL);
        resource(store, server.origin(), "/api/prepared-pages/prepared", "image/png", PREPARED);
        resource(store, server.origin(), "/api/musicxml/musicxml", "application/vnd.recordare.musicxml+xml", MUSICXML);
        WebResourceResponse index = store.intercept(server.origin(), "/api/documents");
        equal("application/json", index.getMimeType(), "Offline index MIME");
        equal(1, new JSONArray(new String(readAll(index.getData()),
                StandardCharsets.UTF_8)).length(), "Offline index bytes");

        store = new OfflineStore(isolatedContext);
        equal(1, store.documents(server.origin()).length(), "Snapshot survives new instance");
        resource(store, server.origin(), "/api/files/original", "application/pdf", ORIGINAL);
        resource(store, server.origin(), "/api/prepared-pages/prepared", "image/png", PREPARED);
        resource(store, server.origin(), "/api/musicxml/musicxml", "application/vnd.recordare.musicxml+xml", MUSICXML);
        final OfflineStore restored = store;
        JSONObject replacement = new JSONObject(document.toString()).put("title", "Replacement");
        server.resourceStatus = 500;
        expectFailure(() -> restored.download(server.origin(), replacement), "HTTP failure");
        server.resourceStatus = 200;
        server.truncatePrepared = true;
        expectFailure(() -> restored.download(server.origin(), replacement), "Truncated prepared page");
        server.truncatePrepared = false;
        server.truncateMusicXML = true;
        expectFailure(() -> restored.download(server.origin(), replacement), "Truncated MusicXML score");
        server.truncateMusicXML = false;
        equal("Fixture score", new OfflineStore(isolatedContext).documents(server.origin())
                .getJSONObject(0).getString("title"), "Failed update preserves metadata");
        resource(store, server.origin(), "/api/files/original", "application/pdf", ORIGINAL);
        resource(store, server.origin(), "/api/prepared-pages/prepared", "image/png", PREPARED);
        resource(store, server.origin(), "/api/musicxml/musicxml", "application/vnd.recordare.musicxml+xml", MUSICXML);

        equal(0, store.documents(other.origin()).length(), "Other origin has no snapshot");
        missing(store, other.origin(), "/api/files/original");
        store.download(other.origin(), document);
        int requests = server.requestCount();
        store.remove(server.origin(), document.getString("id"));
        equal(requests, server.requestCount(), "Local removal never contacts server");
        equal(0, store.documents(server.origin()).length(), "Local document removed");
        missing(store, server.origin(), "/api/files/original");
        missing(store, server.origin(), "/api/prepared-pages/prepared");
        missing(store, server.origin(), "/api/musicxml/musicxml");
        equal(1, store.remoteDocuments(server.origin()).length(), "Remote document remains");
        equal(1, store.documents(other.origin()).length(), "Other origin remains cached");
        resource(store, other.origin(), "/api/files/original", "application/pdf", ORIGINAL);
        resource(store, other.origin(), "/api/prepared-pages/prepared", "image/png", PREPARED);
    }

    private void uploads(Fixture server, Fixture other) throws Exception {
        OfflineStore store = new OfflineStore(isolatedContext);
        File capture = store.cameraFile();
        writeFile(capture, PHOTO);
        String id = store.enqueue(server.origin(), "Camera score", Collections.singletonList(capture));
        // Recreate and overwrite the source path: the queued copy must be independent.
        writeFile(capture, new byte[] {1, 2, 3});
        store = new OfflineStore(isolatedContext);
        equal(1, store.pending().length(), "Queue survives new instance");
        JSONObject pending = store.pending().getJSONObject(0);
        equal(id, pending.getString("id"), "Persistent upload ID");
        equal(server.origin(), pending.getString("server"), "Persistent origin");
        equal("Camera score", pending.getString("title"), "Persistent title");
        equal(1, pending.getInt("photo_count"), "Persistent photo count");
        File queued = new File(testRoot, "offline-store/pending/" + id + "/0.jpg");
        bytes(PHOTO, readAll(new FileInputStream(queued)), "Enqueue copies photo bytes");

        int otherRequests = other.requestCount();
        server.uploadStatus = 500;
        store.sync();
        equal(1, store.pending().length(), "HTTP 500 retains queue");
        check(!store.pending().getJSONObject(0).getString("error").isEmpty(), "Retry error recorded");
        bytes(PHOTO, readAll(new FileInputStream(queued)), "HTTP 500 retains photo");
        server.uploadStatus = 201;
        server.uploadBody = "[]";
        store = new OfflineStore(isolatedContext);
        store.sync();
        equal(1, store.pending().length(), "Invalid 201 retains queue");
        bytes(PHOTO, readAll(new FileInputStream(queued)), "Invalid 201 retains photo");
        server.uploadBody = new JSONArray().put(document()).toString();
        store.sync();
        equal(0, store.pending().length(), "Valid 201 removes queue");
        check(!queued.exists(), "Successful upload removes queued photo");
        equal(0, new OfflineStore(isolatedContext).pending().length(), "Removal persists");
        equal(otherRequests, other.requestCount(), "Queue never switches origin");
        List<Request> uploads = server.uploads();
        equal(3, uploads.size(), "One POST per attempt");
        for (Request request : uploads) {
            check(request.contentType.startsWith("multipart/form-data; boundary="),
                    "Multipart request header");
            String body = new String(request.body, StandardCharsets.ISO_8859_1);
            check(body.contains("name=\"client_upload_id\"\r\n"
                    + "Content-Type: text/plain; charset=UTF-8\r\n\r\n" + id + "\r\n"),
                    "Multipart client_upload_id is unchanged across retries");
            check(body.contains("name=\"title\"") && body.contains("Camera score"),
                    "Multipart title");
            check(body.contains("filename=\"photo-1.jpg\"\r\nContent-Type: image/jpeg"),
                    "Multipart photo headers");
            check(body.contains(new String(PHOTO, StandardCharsets.ISO_8859_1)),
                    "Multipart contains copied photo bytes");
        }

        File draftCapture = store.cameraFile();
        writeFile(draftCapture, PHOTO);
        String oldId = store.enqueue(server.origin(), "Before editing",
                Collections.singletonList(draftCapture));
        JSONObject draft = store.pendingDraft(oldId);
        equal(1, store.pending().length(), "Reading draft leaves queue intact");
        equal(server.origin(), draft.getString("server"), "Draft preserves origin");
        equal("Before editing", draft.getString("title"), "Draft preserves title");
        File draftPhoto = new File(draft.getJSONArray("photos").getString(0));
        bytes(PHOTO, readAll(new FileInputStream(draftPhoto)), "Draft has independent photo copy");
        store.detachPending(oldId);
        equal(0, new OfflineStore(isolatedContext).pending().length(), "Detach hides old queue item");
        File retained = new File(testRoot, "offline-store/pending/" + oldId + "/0.jpg");
        bytes(PHOTO, readAll(new FileInputStream(retained)), "Detach retains original photo");
        byte[] edited = {7, 8, 9};
        writeFile(draftPhoto, edited);
        bytes(PHOTO, readAll(new FileInputStream(retained)), "Editing draft cannot mutate old photo");
        String newId = store.enqueue(draft.getString("server"), "After editing",
                Collections.singletonList(draftPhoto));
        check(!oldId.equals(newId), "Edited draft receives fresh upload ID");
        equal(newId, new OfflineStore(isolatedContext).pending().getJSONObject(0)
                .getString("id"), "Edited queue persists");
        bytes(edited, readAll(new FileInputStream(new File(testRoot,
                "offline-store/pending/" + newId + "/0.jpg"))), "Edited bytes queued");
        store.deletePending(newId);
        equal(0, store.pending().length(), "Explicit queue deletion");
    }

    private void draftTransfers(Fixture server, Fixture other) throws Exception {
        OfflineStore store = new OfflineStore(isolatedContext);
        SharedPreferences preferences = isolatedContext.getSharedPreferences(
                "MainActivity", Context.MODE_PRIVATE);
        File capture = store.cameraFile();
        writeFile(capture, PHOTO);
        check(preferences.edit().putString("server", other.origin()).putBoolean("offline", true)
                .putString("unrelated", "keep").putString("draftTitle", "Transfer draft")
                .putString("draftServer", server.origin())
                .putString("draftPages", new JSONArray().put(capture.getAbsolutePath()).toString())
                .putString("cameraPending", capture.getAbsolutePath())
                .putInt("cameraReplacement", 0).commit(), "Seed isolated draft preferences");
        int requests = server.requestCount();
        store.queueDraft(server.origin(), "Transfer draft", Collections.singletonList(capture));
        store = new OfflineStore(isolatedContext);
        equal(1, store.pending().length(), "queueDraft saves durable job");
        JSONObject job = store.pending().getJSONObject(0);
        String oldId = job.getString("id");
        equal(server.origin(), job.getString("server"), "queueDraft keeps draft origin");
        equal("Transfer draft", job.getString("title"), "queueDraft keeps title");
        File oldDirectory = new File(testRoot, "offline-store/pending/" + oldId);
        File queuedPhoto = new File(oldDirectory, "0.jpg");
        bytes(PHOTO, readAll(new FileInputStream(queuedPhoto)), "queueDraft copies photo");
        check(!capture.exists(), "queueDraft retires transferred capture");
        for (String key : new String[] {"draftTitle", "draftServer", "draftPages",
                "cameraPending", "cameraReplacement"}) {
            check(!preferences.contains(key), "queueDraft clears only transferred draft key " + key);
        }
        preservedPreferences(preferences, other.origin());
        store.recoverTransfers();
        store.recoverTransfers();
        equal(1, store.pending().length(), "Completed transfer recovery is idempotent");

        preferences.edit().putString("draftTitle", "Empty camera session")
            .putString("draftServer", other.origin()).putString("draftPages", "[]").commit();
        store.editDraft(oldId);
        equal(0, new OfflineStore(isolatedContext).pending().length(), "editDraft removes old queue job");
        check(!oldDirectory.exists(), "editDraft removes entire old job, not just its manifest");
        equal("Transfer draft", preferences.getString("draftTitle", ""), "editDraft restores title");
        equal(server.origin(), preferences.getString("draftServer", ""), "editDraft restores origin");
        JSONArray paths = new JSONArray(preferences.getString("draftPages", "[]"));
        equal(1, paths.length(), "editDraft restores photo list");
        File draftPhoto = new File(paths.getString(0));
        check(!draftPhoto.getCanonicalPath().equals(queuedPhoto.getCanonicalPath()),
                "editDraft uses independent capture path");
        bytes(PHOTO, readAll(new FileInputStream(draftPhoto)), "editDraft preserves copied bytes");
        check(!preferences.contains("cameraPending") && !preferences.contains("cameraReplacement"),
                "editDraft leaves no stale camera operation");
        preservedPreferences(preferences, other.origin());
        new OfflineStore(isolatedContext).recoverTransfers();
        equal(paths.toString(), preferences.getString("draftPages", ""),
                "Recovery does not duplicate completed editable captures");
        byte[] edited = {10, 11, 12};
        writeFile(draftPhoto, edited);
        store.queueDraft(server.origin(), "Edited transfer", Collections.singletonList(draftPhoto));
        JSONObject editedJob = new OfflineStore(isolatedContext).pending().getJSONObject(0);
        check(!oldId.equals(editedJob.getString("id")), "Requeued edited draft has fresh upload ID");
        bytes(edited, readAll(new FileInputStream(new File(testRoot,
                "offline-store/pending/" + editedJob.getString("id") + "/0.jpg"))),
                "Requeued draft contains edited bytes");
        preservedPreferences(preferences, other.origin());
        store.deletePending(editedJob.getString("id"));
        equal(requests, server.requestCount(), "Draft transfers never contact server");
    }

    private void interruptedTransfers(Fixture server) throws Exception {
        SharedPreferences preferences = isolatedContext.getSharedPreferences("MainActivity", Context.MODE_PRIVATE);
        File handoff = new File(testRoot, "offline-store/handoff.json");
        for (int stage = 0; stage < 3; stage++) {
            OfflineStore store = new OfflineStore(isolatedContext);
            File capture = store.cameraFile();
            writeFile(capture, PHOTO);
            String id = stage == 0 ? UUID.randomUUID().toString()
                : store.enqueue(server.origin(), "Interrupted", Collections.singletonList(capture));
            if (stage != 2) writeFile(capture, PHOTO);
            preferences.edit().putString("draftTitle", "Interrupted").putString("draftServer", server.origin())
                .putString("draftPages", new JSONArray().put(capture.getPath()).toString()).commit();
            if (stage == 2) preferences.edit().remove("draftTitle").remove("draftPages").remove("draftServer").commit();
            JSONObject transfer = new JSONObject().put("operation", "queue").put("id", id)
                .put("server", server.origin()).put("title", "Interrupted")
                .put("photos", new JSONArray().put(capture.getPath()));
            writeFile(handoff, transfer.toString().getBytes(StandardCharsets.UTF_8));
            store = new OfflineStore(isolatedContext);
            final OfflineStore recovering = store;
            expectFailure(() -> recovering.deletePending(id), "Active transfer cannot lose its queued photos");
            store.recoverTransfers();
            store.recoverTransfers();
            equal(1, store.pending().length(), "Crash recovery keeps exactly one queued job at stage " + stage);
            equal(id, store.pending().getJSONObject(0).getString("id"), "Crash recovery keeps upload UUID");
            bytes(PHOTO, readAll(new FileInputStream(new File(testRoot,
                "offline-store/pending/" + id + "/0.jpg"))), "Crash recovery preserves photo");
            check(!preferences.contains("draftTitle"), "Crash recovery clears transferred draft");
            check(!capture.exists() && !handoff.exists(), "Crash recovery finishes cleanup");
            store.deletePending(id);
        }
        OfflineStore store = new OfflineStore(isolatedContext);
        File photo = store.cameraFile();
        writeFile(photo, PHOTO);
        String id = store.enqueue(server.origin(), "Interrupted edit", Collections.singletonList(photo));
        JSONObject draft = store.pendingDraft(id);
        preferences.edit().putString("draftTitle", draft.getString("title"))
            .putString("draftServer", draft.getString("server"))
            .putString("draftPages", draft.getJSONArray("photos").toString()).commit();
        writeFile(handoff, new JSONObject().put("operation", "edit").put("id", id)
            .put("draft", draft).toString().getBytes(StandardCharsets.UTF_8));
        store = new OfflineStore(isolatedContext);
        int requests = server.requestCount();
        store.sync();
        equal(requests, server.requestCount(), "Sync recovers edit before sending original job");
        equal(0, store.pending().length(), "Interrupted edit retires original queue job");
        File restored = new File(new JSONArray(preferences.getString("draftPages", "[]")).getString(0));
        bytes(PHOTO, readAll(new FileInputStream(restored)), "Interrupted edit keeps independent draft photo");
        check(!new File(testRoot, "offline-store/pending/" + id).exists(), "Interrupted edit cleans original photos");
        preferences.edit().clear().commit();
        restored.delete();
        progress.append("PASS interrupted queue/edit transfers and retry identity\n");
    }

    private void cameraDraftRecovery() throws Exception {
        OfflineStore store = new OfflineStore(isolatedContext);
        SharedPreferences preferences = isolatedContext.getSharedPreferences("MainActivity", Context.MODE_PRIVATE);
        java.lang.reflect.Field directory = CaptureActivity.class.getDeclaredField("captureDirectory");
        directory.setAccessible(true);
        Object previous = directory.get(null);
        java.lang.reflect.Method recover = CaptureActivity.class.getDeclaredMethod("recoverCapture", SharedPreferences.class);
        recover.setAccessible(true);
        try {
            directory.set(null, new File(testRoot, "captures"));
            File original = store.cameraFile();
            cameraJpeg(original, android.graphics.Color.WHITE);
            byte[] originalBytes = readAll(new FileInputStream(original));
            preferences.edit().putString("draftTitle", "Camera fixture")
                .putString("draftServer", "https://fixed.example")
                .putString("draftPages", "[]").putString("cameraPending", original.getPath())
                .putInt("cameraReplacement", -1).commit();
            equal(null, recover.invoke(null, preferences), "Completed camera output recovered");
            equal(original.getPath(), new JSONArray(preferences.getString("draftPages", "[]")).getString(0),
                "Camera output referenced by durable draft");
            bytes(originalBytes, readAll(new FileInputStream(original)), "Camera original never re-encoded");

            File partial = store.cameraFile();
            writeFile(partial, new byte[]{(byte) 0xff, (byte) 0xd8, 0});
            preferences.edit().putString("cameraPending", partial.getPath()).putInt("cameraReplacement", 0).commit();
            check(recover.invoke(null, preferences) instanceof String, "Interrupted retake reports rejection");
            equal(original.getPath(), new JSONArray(preferences.getString("draftPages", "[]")).getString(0),
                "Interrupted retake preserves original reference");
            bytes(originalBytes, readAll(new FileInputStream(original)), "Interrupted retake preserves original bytes");
            check(!partial.exists(), "Interrupted output cleaned");

            File replacement = store.cameraFile();
            cameraJpeg(replacement, android.graphics.Color.BLUE);
            byte[] replacementBytes = readAll(new FileInputStream(replacement));
            preferences.edit().putString("cameraPending", replacement.getPath()).putInt("cameraReplacement", 0).commit();
            equal(null, recover.invoke(null, preferences), "Complete retake recovered");
            equal(replacement.getPath(), new JSONArray(preferences.getString("draftPages", "[]")).getString(0),
                "Complete retake replaces exactly one page");
            check(!original.exists(), "Retired original removed only after pointer commit");
            bytes(replacementBytes, readAll(new FileInputStream(replacement)), "Retake bytes never re-encoded");
            equal("https://fixed.example", preferences.getString("draftServer", ""), "Capture preserves destination");
            for (boolean complete : new boolean[]{true, false}) {
                File cancelled = store.cameraFile();
                if (complete) cameraJpeg(cancelled, android.graphics.Color.RED);
                else writeFile(cancelled, new byte[]{(byte) 0xff, (byte) 0xd8, 0});
                preferences.edit().putString("cameraPending", cancelled.getPath())
                    .putInt("cameraReplacement", 0).putBoolean("cameraExternal", true).commit();
                check(recover.invoke(null, preferences) instanceof String,
                    "Unconfirmed external output is rejected even when its JPEG is complete");
                equal(replacement.getPath(), new JSONArray(preferences.getString("draftPages", "[]")).getString(0),
                    "Cancelled system retake preserves the previous page");
                bytes(replacementBytes, readAll(new FileInputStream(replacement)),
                    "Cancelled system retake preserves original bytes");
                check(!cancelled.exists() && !preferences.contains("cameraExternal")
                    && !preferences.contains("cameraPending"), "Cancelled external output and marker cleaned");
            }
            File accepted = store.cameraFile();
            cameraJpeg(accepted, android.graphics.Color.GREEN);
            byte[] acceptedBytes = readAll(new FileInputStream(accepted));
            preferences.edit().putString("cameraPending", accepted.getPath())
                .putInt("cameraReplacement", 0).putBoolean("cameraExternal", true).commit();
            // The activity result durably removes this marker only after RESULT_OK.
            preferences.edit().remove("cameraExternal").commit();
            equal(null, recover.invoke(null, preferences), "Confirmed external retake uses normal JPEG validation");
            equal(accepted.getPath(), new JSONArray(preferences.getString("draftPages", "[]")).getString(0),
                "Confirmed system retake replaces exactly the selected page");
            bytes(acceptedBytes, readAll(new FileInputStream(accepted)), "System camera bytes never re-encoded");
            check(!replacement.exists(), "Confirmed replacement retires the previous page after commit");
            preferences.edit().clear().commit();
            accepted.delete();
            progress.append("PASS continuous-camera draft recovery and non-destructive retakes\n");
            progress.append("PASS confirmed system-camera output and cancelled/interrupted retake recovery\n");
        } finally { directory.set(null, previous); }
    }

    private void systemCameraIntent() {
        Uri output = Uri.parse("content://org.scorearchive.app.captures/" + UUID.randomUUID() + ".jpg");
        CaptureActivity.SystemCameraContract contract = new CaptureActivity.SystemCameraContract();
        Intent intent = contract.createIntent(getTargetContext(), output);
        equal(MediaStore.ACTION_IMAGE_CAPTURE, intent.getAction(), "Use the installed camera capture action");
        equal(output, intent.getParcelableExtra(MediaStore.EXTRA_OUTPUT), "Request full-resolution private output");
        equal(output, intent.getClipData().getItemAt(0).getUri(), "Grant only the requested output URI");
        int grants = Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION;
        equal(grants, intent.getFlags() & grants, "Grant camera read/write access to the output");
        check(!contract.parseResult(Activity.RESULT_CANCELED, new Intent()),
            "Cancelled camera results never accept the output");
        check(contract.parseResult(Activity.RESULT_OK, null),
            "Successful capture does not require thumbnail result data");
        progress.append("PASS system-camera full-resolution intent, URI grants and result contract\n");
    }

    private void applicationUpdates() throws Exception {
        String version = "0.4.1";
        long code = BuildConfig.VERSION_CODE + 1L;
        JSONObject metadata = new JSONObject().put("versionName", version).put("versionCode", code)
            .put("sha256", String.join("", Collections.nCopies(64, "a")));
        JSONObject apk = new JSONObject().put("name", UpdateClient.APK_NAME).put("size", 1234)
            .put("browser_download_url", UpdateClient.RELEASES + "v" + version + "/" + UpdateClient.APK_NAME);
        JSONObject release = new JSONObject().put("tag_name", "v" + version).put("draft", false)
            .put("prerelease", false).put("assets", new JSONArray().put(apk));
        UpdateClient.Release update = UpdateClient.parse(release, metadata);
        equal(code, update.code, "Read Android versionCode rather than comparing version strings");
        equal(version, update.version, "Read stable Android versionName");
        for (String field : new String[]{"draft", "prerelease"}) {
            JSONObject invalid = new JSONObject(release.toString()).put(field, true);
            expectFailure(() -> UpdateClient.parse(invalid, metadata), "Reject non-public stable release " + field);
        }
        JSONObject invalidMetadata = new JSONObject(metadata.toString()).put("sha256", "invalid");
        expectFailure(() -> UpdateClient.parse(release, invalidMetadata), "Require APK checksum");
        JSONObject invalidVersion = new JSONObject(metadata.toString()).put("versionName", "0.4.2");
        expectFailure(() -> UpdateClient.parse(release, invalidVersion), "Match APK versionName to release tag");
        JSONObject invalidSize = new JSONObject(release.toString());
        invalidSize.getJSONArray("assets").getJSONObject(0).put("size", UpdateClient.MAX_APK + 1);
        expectFailure(() -> UpdateClient.parse(invalidSize, metadata), "Bound APK download size");
        JSONObject invalidAsset = new JSONObject(release.toString());
        invalidAsset.getJSONArray("assets").getJSONObject(0).put("browser_download_url",
            "https://github.com/other/repository/releases/download/v0.4.1/" + UpdateClient.APK_NAME);
        expectFailure(() -> UpdateClient.parse(invalidAsset, metadata), "Reject APK from another repository");
        for (String url : new String[]{"http://github.com/file", "https://github.com.evil.example/file",
                "https://github.com@evil.example/file", "https://github.com:444/file", "file:///tmp/update.apk",
                "https://github.com/file#fragment"}) {
            expectFailure(() -> UpdateClient.validateUrl(new java.net.URL(url)), "Reject untrusted update URL");
        }
        UpdateClient.validateUrl(new java.net.URL("https://release-assets.githubusercontent.com/file?token=fixture"));
        UpdateClient.validateUrl(new java.net.URL("https://github.com/BlackSmith/score-archive"));

        android.content.pm.PackageManager manager = getTargetContext().getPackageManager();
        int flags = android.os.Build.VERSION.SDK_INT >= 28
            ? android.content.pm.PackageManager.GET_SIGNING_CERTIFICATES : android.content.pm.PackageManager.GET_SIGNATURES;
        android.content.pm.PackageInfo installed = manager.getPackageInfo(getTargetContext().getPackageName(), flags);
        android.content.pm.PackageInfo candidate = manager.getPackageArchiveInfo(
            getTargetContext().getApplicationInfo().sourceDir, flags);
        check(candidate != null, "Parse installed fixture APK");
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, version), "Reject non-newer APK");
        if (android.os.Build.VERSION.SDK_INT >= 28) candidate.setLongVersionCode(code);
        else candidate.versionCode = (int) code;
        candidate.versionName = version;
        UpdateClient.verifyPackage(installed, candidate, code, version);
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code + 1, version),
            "Match the manifest versionCode");
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, "0.4.2"),
            "Match the manifest versionName");
        int minimum = candidate.applicationInfo.minSdkVersion;
        candidate.applicationInfo.minSdkVersion = android.os.Build.VERSION.SDK_INT + 1;
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, version), "Reject incompatible Android version");
        candidate.applicationInfo.minSdkVersion = minimum;
        candidate.packageName = "org.other.app";
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, version), "Reject different application ID");
        candidate.packageName = installed.packageName;
        if (android.os.Build.VERSION.SDK_INT >= 28) {
            candidate.signingInfo = manager.getPackageInfo("android", flags).signingInfo;
        } else candidate.signatures = new android.content.pm.Signature[]{new android.content.pm.Signature(new byte[]{1, 2})};
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, version),
            "Reject different signing identity");
        if (android.os.Build.VERSION.SDK_INT >= 28) candidate.signingInfo = null;
        else candidate.signatures = null;
        expectFailure(() -> UpdateClient.verifyPackage(installed, candidate, code, version), "Reject missing signing identity");
        expectFailure(() -> UpdateClient.verifyPackage(installed, null, code, version), "Reject an invalid APK");
        Uri shared = androidx.core.content.FileProvider.getUriForFile(getTargetContext(),
            getTargetContext().getPackageName() + ".updates",
            new File(getTargetContext().getCacheDir(), "updates/update.apk"));
        equal("content", shared.getScheme(), "Share update through a content URI");
        expectFailure(() -> androidx.core.content.FileProvider.getUriForFile(getTargetContext(),
            getTargetContext().getPackageName() + ".updates",
            new File(getTargetContext().getFilesDir(), "captures/unshared.jpg")),
            "Update provider cannot expose photo drafts");
        progress.append("PASS update release metadata, HTTPS allowlist, package/version/signing identity and isolated provider\n");
    }

    private static void cameraJpeg(File file, int color) throws IOException {
        android.graphics.Bitmap bitmap = android.graphics.Bitmap.createBitmap(24, 40, android.graphics.Bitmap.Config.ARGB_8888);
        bitmap.eraseColor(color);
        try (FileOutputStream stream = new FileOutputStream(file)) {
            check(bitmap.compress(android.graphics.Bitmap.CompressFormat.JPEG, 95, stream), "Create camera fixture JPEG");
        } finally { bitmap.recycle(); }
    }

    private void captureDuringUpload(Fixture server) throws Exception {
        OfflineStore store = new OfflineStore(isolatedContext);
        File first = store.cameraFile();
        writeFile(first, PHOTO);
        String id = store.enqueue(server.origin(), "Uploading", Collections.singletonList(first));
        File next = store.cameraFile();
        writeFile(next, PHOTO);
        server.uploadStarted = new java.util.concurrent.CountDownLatch(1);
        server.releaseUpload = new java.util.concurrent.CountDownLatch(1);
        Thread uploader = new Thread(store::sync, "concurrent-upload-test");
        java.util.concurrent.ExecutorService capture = java.util.concurrent.Executors.newSingleThreadExecutor();
        try {
            uploader.start();
            check(server.uploadStarted.await(5, java.util.concurrent.TimeUnit.SECONDS), "Upload reached fixture");
            java.util.concurrent.Future<?> saved = capture.submit(() -> {
                try {
                    synchronized (store.queueLock) {
                        expectFailure(() -> store.deletePending(id), "Active upload cannot be deleted");
                        expectFailure(() -> store.editDraft(id), "Active upload cannot be edited");
                    }
                    store.queueDraft(server.origin(), "Captured without waiting", Collections.singletonList(next));
                } catch (Exception failure) { throw new RuntimeException(failure); }
            });
            saved.get(3, java.util.concurrent.TimeUnit.SECONDS);
        } finally {
            server.releaseUpload.countDown();
            uploader.join(10000);
            capture.shutdownNow();
            server.uploadStarted = null;
            server.releaseUpload = null;
        }
        check(!uploader.isAlive(), "Upload completes after fixture release");
        equal(1, store.pending().length(), "New capture is queued independently of active upload");
        store.deletePending(store.pending().getJSONObject(0).getString("id"));
        progress.append("PASS capture and draft queueing do not wait for upload network\n");
    }

    private static void preservedPreferences(SharedPreferences preferences, String server) {
        equal(server, preferences.getString("server", ""), "Configured server preference preserved");
        check(preferences.getBoolean("offline", false), "Offline preference preserved");
        equal("keep", preferences.getString("unrelated", ""), "Unrelated preference preserved");
    }

    private static JSONObject document() throws Exception {
        return new JSONObject().put("id", "document").put("title", "Fixture score")
                .put("files", new JSONArray().put(new JSONObject().put("id", "original")
                        .put("media_type", "application/pdf").put("size", ORIGINAL.length)))
                .put("prepared_pages", new JSONArray().put(new JSONObject().put("id", "prepared")))
                .put("musicxml_scores", new JSONArray().put(new JSONObject().put("id", "musicxml")));
    }

    private static void resource(OfflineStore store, String server, String path,
                                 String mime, byte[] expected) throws Exception {
        WebResourceResponse response = store.intercept(server, path);
        equal(200, response.getStatusCode(), "Resource status " + path);
        equal(mime, response.getMimeType(), "Resource MIME " + path);
        bytes(expected, readAll(response.getData()), "Resource bytes " + path);
    }

    private static void missing(OfflineStore store, String server, String path) throws Exception {
        WebResourceResponse response = store.intercept(server, path);
        equal(404, response.getStatusCode(), "Missing resource " + path);
        response.getData().close();
    }

    private interface CheckedAction {
        void run() throws Exception;
    }

    private static void expectFailure(CheckedAction action, String message) throws Exception {
        try {
            action.run();
        } catch (Exception expected) {
            return;
        }
        throw new AssertionError(message + " must fail");
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void equal(Object expected, Object actual, String message) {
        check(java.util.Objects.equals(expected, actual), message + ": expected " + expected + ", got " + actual);
    }

    private static void bytes(byte[] expected, byte[] actual, String message) {
        check(Arrays.equals(expected, actual), message);
    }

    private static byte[] readAll(InputStream input) throws IOException {
        try (InputStream stream = input; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[4096];
            int count;
            while ((count = stream.read(buffer)) != -1) output.write(buffer, 0, count);
            return output.toByteArray();
        }
    }

    private static void writeFile(File file, byte[] value) throws IOException {
        try (OutputStream output = new FileOutputStream(file)) {
            output.write(value);
        }
    }

    private void deleteOwned(File file) throws IOException {
        String rootPath = testRoot.getCanonicalPath();
        String path = file.getCanonicalPath();
        check(path.equals(rootPath) || path.startsWith(rootPath + File.separator),
                "Cleanup stays inside test storage");
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) deleteOwned(child);
        }
        if (!file.delete()) throw new IOException("Cannot delete test storage: " + file);
    }

    private static final class Request {
        final String method;
        final String contentType;
        final byte[] body;

        Request(String method, String contentType, byte[] body) {
            this.method = method;
            this.contentType = contentType;
            this.body = body;
        }
    }

    /** One request per connection; supports Android's chunked multipart upload. */
    private static final class Fixture implements AutoCloseable {
        final ServerSocket listener;
        final Thread worker;
        final List<Request> requests = Collections.synchronizedList(new ArrayList<>());
        volatile boolean closing;
        volatile Throwable failure;
        volatile int resourceStatus = 200;
        volatile boolean truncatePrepared;
        volatile boolean truncateMusicXML;
        volatile int uploadStatus = 201;
        volatile String uploadBody;
        volatile java.util.concurrent.CountDownLatch uploadStarted;
        volatile java.util.concurrent.CountDownLatch releaseUpload;

        Fixture() throws Exception {
            uploadBody = new JSONArray().put(document()).toString();
            listener = new ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"));
            worker = new Thread(() -> {
                try {
                    while (!closing) {
                        try (Socket socket = listener.accept()) {
                            socket.setSoTimeout(10000);
                            respond(socket);
                        }
                    }
                } catch (Throwable error) {
                    if (!closing) failure = error;
                }
            }, "offline-store-http-fixture");
            worker.start();
        }

        String origin() {
            return "http://127.0.0.1:" + listener.getLocalPort();
        }

        int requestCount() {
            return requests.size();
        }

        List<Request> uploads() {
            List<Request> result = new ArrayList<>();
            synchronized (requests) {
                for (Request request : requests) {
                    if ("POST".equals(request.method)) result.add(request);
                }
            }
            return result;
        }

        void assertHealthy() {
            if (failure != null) throw new AssertionError("HTTP fixture failed", failure);
        }

        private void respond(Socket socket) throws Exception {
            InputStream input = socket.getInputStream();
            String[] first = line(input).split(" ");
            check(first.length == 3, "HTTP request line");
            int length = 0;
            boolean chunked = false;
            String contentType = "";
            String header;
            while (!(header = line(input)).isEmpty()) {
                int colon = header.indexOf(':');
                check(colon > 0, "HTTP header");
                String name = header.substring(0, colon).toLowerCase(Locale.ROOT);
                String value = header.substring(colon + 1).trim();
                if ("content-length".equals(name)) length = Integer.parseInt(value);
                if ("transfer-encoding".equals(name)) chunked = value.contains("chunked");
                if ("content-type".equals(name)) contentType = value;
            }
            ByteArrayOutputStream body = new ByteArrayOutputStream();
            if (chunked) {
                while (true) {
                    int count = Integer.parseInt(line(input).split(";", 2)[0].trim(), 16);
                    if (count == 0) {
                        while (!line(input).isEmpty()) { /* Consume trailers. */ }
                        break;
                    }
                    copy(input, body, count);
                    equal("", line(input), "Chunk terminator");
                }
            } else {
                copy(input, body, length);
            }
            requests.add(new Request(first[0], contentType, body.toByteArray()));
            int status = 200;
            boolean truncated = false;
            String mime = "application/json";
            byte[] response;
            if ("POST".equals(first[0]) && "/api/documents".equals(first[1])) {
                if (uploadStarted != null) uploadStarted.countDown();
                if (releaseUpload != null && !releaseUpload.await(10, java.util.concurrent.TimeUnit.SECONDS))
                    throw new IOException("Upload fixture was not released");
                status = uploadStatus;
                response = uploadBody.getBytes(StandardCharsets.UTF_8);
            } else if ("GET".equals(first[0]) && "/api/documents".equals(first[1])) {
                response = new JSONArray().put(document()).toString().getBytes(StandardCharsets.UTF_8);
            } else if ("GET".equals(first[0]) && ("/api/files/original".equals(first[1])
                    || "/api/prepared-pages/prepared".equals(first[1]) || "/api/musicxml/musicxml".equals(first[1]))) {
                boolean prepared = first[1].startsWith("/api/prepared-pages/");
                boolean musicxml = first[1].startsWith("/api/musicxml/");
                status = resourceStatus;
                response = prepared ? PREPARED : musicxml ? MUSICXML : ORIGINAL;
                mime = prepared ? "image/png" : musicxml ? "application/vnd.recordare.musicxml+xml" : "application/pdf";
                truncated = prepared && truncatePrepared || musicxml && truncateMusicXML;
            } else {
                status = 404;
                response = "{}".getBytes(StandardCharsets.UTF_8);
            }
            OutputStream output = socket.getOutputStream();
            output.write(("HTTP/1.1 " + status + " Fixture\r\nConnection: close\r\nContent-Type: "
                    + mime + "\r\nContent-Length: " + response.length + "\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            output.write(response, 0, truncated ? response.length - 1 : response.length);
            output.flush();
        }

        private static String line(InputStream input) throws IOException {
            ByteArrayOutputStream value = new ByteArrayOutputStream();
            int next;
            while ((next = input.read()) != -1) {
                if (next == '\n') {
                    byte[] bytes = value.toByteArray();
                    int length = bytes.length;
                    if (length > 0 && bytes[length - 1] == '\r') length--;
                    return new String(bytes, 0, length, StandardCharsets.US_ASCII);
                }
                if (value.size() >= 16384) throw new IOException("HTTP line too long");
                value.write(next);
            }
            throw new IOException("Unexpected HTTP EOF");
        }

        private static void copy(InputStream input, OutputStream output, int length) throws IOException {
            if (length < 0 || length > 1024 * 1024) throw new IOException("Fixture body too large");
            byte[] buffer = new byte[4096];
            while (length > 0) {
                int count = input.read(buffer, 0, Math.min(buffer.length, length));
                if (count == -1) throw new IOException("Incomplete HTTP body");
                output.write(buffer, 0, count);
                length -= count;
            }
        }

        @Override public void close() throws Exception {
            closing = true;
            listener.close();
            worker.join(12000);
            check(!worker.isAlive(), "HTTP fixture stopped");
            assertHealthy();
        }
    }
}
