package org.scorearchive.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.AtomicFile;
import android.webkit.WebResourceResponse;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/** App-private snapshots and a durable, server-bound camera upload outbox. */
public final class OfflineStore {
    private static OfflineStore sharedInstance;
    private static final ConcurrentHashMap<Thread, HttpURLConnection> activeConnections =
            new ConcurrentHashMap<>();
    private static final long SNAPSHOT_LIMIT = 500L * 1024 * 1024;
    private static final long FILE_LIMIT = 100L * 1024 * 1024;
    private static final long JOB_LIMIT = 250L * 1024 * 1024;
    private static final int JSON_LIMIT = 16 * 1024 * 1024;
    private final File root;
    private final File servers;
    private final File captures;
    private final File jobs;
    private final Context context;
    /** Protects queue files and draft handoffs, never held during network uploads. */
    public final Object queueLock = new Object();
    private final Object syncLock = new Object();
    /** Guarded by queueLock. */
    private String activeUploadId;

    /** Use one instance across activities and services to share the storage monitor. */
    public static synchronized OfflineStore shared(Context context) {
        if (sharedInstance == null) {
            sharedInstance = new OfflineStore(context.getApplicationContext());
        }
        return sharedInstance;
    }

    /** Disconnects the current native request owned by a cancelled worker. */
    public static void cancelNetwork(Thread worker) {
        if (worker != null) {
            HttpURLConnection connection = activeConnections.get(worker);
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    public OfflineStore(Context context) {
        Context application = context.getApplicationContext();
        this.context = application == null ? context : application;
        root = new File(context.getFilesDir(), "offline-store");
        servers = new File(root, "servers");
        captures = new File(context.getFilesDir(), "captures");
        jobs = new File(root, "pending");
        try {
            mkdir(servers);
            mkdir(captures);
            mkdir(jobs);
        } catch (IOException e) {
            throw new IllegalStateException("Cannot create offline storage.", e);
        }
    }

    public JSONArray remoteDocuments(String server) throws Exception {
        HttpURLConnection connection = connect(server, "/api/documents");
        try {
            requireStatus(connection, 200);
            return new JSONArray(readText(connection.getInputStream(), JSON_LIMIT));
        } finally {
            disconnect(connection);
        }
    }

    public void download(String server, JSONObject document) throws Exception {
        validateServer(server);
        // Copy caller-owned JSON before performing network operations.
        JSONObject copy = new JSONObject(document.toString());
        String id = safeId(copy.getString("id"));
        JSONArray files = copy.getJSONArray("files");
        JSONArray pages = copy.optJSONArray("prepared_pages");
        if (files.length() == 0) {
            throw new IOException("Document has no original files.");
        }
        File area = serverDirectory(server);
        mkdir(area);
        File snapshots = new File(area, "snapshots");
        mkdir(snapshots);
        String snapshotId = UUID.randomUUID().toString();
        File snapshot = new File(snapshots, snapshotId);
        mkdir(snapshot);
        boolean committed = false;
        try {
            long total = 0;
            for (int i = 0; i < files.length(); i++) {
                JSONObject file = files.getJSONObject(i);
                String fileId = safeId(file.getString("id"));
                safeMime(file.getString("media_type"));
                File destination = new File(snapshot, "file-" + fileId);
                if (destination.exists()) {
                    throw new IOException("Duplicate original file ID.");
                }
                long size = fetch(server, "/api/files/" + fileId, destination,
                        SNAPSHOT_LIMIT - total);
                if (file.has("size") && file.getLong("size") != size) {
                    throw new IOException("Original file size does not match metadata.");
                }
                total += size;
            }
            if (pages != null) {
                for (int i = 0; i < pages.length(); i++) {
                    String pageId = safeId(pages.getJSONObject(i).getString("id"));
                    File destination = new File(snapshot, "page-" + pageId);
                    if (destination.exists()) {
                        throw new IOException("Duplicate prepared page ID.");
                    }
                    total += fetch(server, "/api/prepared-pages/" + pageId, destination,
                            SNAPSHOT_LIMIT - total);
                }
            }
            JSONArray scores = copy.optJSONArray("musicxml_scores");
            if (scores != null) {
                for (int i = 0; i < scores.length(); i++) {
                    String scoreId = safeId(scores.getJSONObject(i).getString("id"));
                    File destination = new File(snapshot, "musicxml-" + scoreId);
                    if (destination.exists()) throw new IOException("Duplicate MusicXML score ID.");
                    total += fetch(server, "/api/musicxml/" + scoreId, destination, SNAPSHOT_LIMIT - total);
                }
            }
            synchronized (this) {
                JSONObject manifest = manifest(server);
                JSONObject entries = manifest.getJSONObject("documents");
                JSONObject previous = entries.optJSONObject(id);
                entries.put(id, new JSONObject().put("snapshot", snapshotId).put("document", copy));
                // Only this pointer changes: an interrupted update preserves the old snapshot.
                writeJson(new File(area, "manifest.json"), manifest);
                committed = true;
                if (previous != null) {
                    try {
                        deleteTree(new File(snapshots, uuid(previous.getString("snapshot"))));
                    } catch (Exception ignored) {
                        // A stale, unreachable snapshot is preferable to a failed committed update.
                    }
                }
            }
        } finally {
            if (!committed) {
                deleteTree(snapshot);
            }
        }
    }

    public synchronized JSONArray documents(String server) {
        JSONArray result = new JSONArray();
        try {
            JSONObject entries = manifest(server).getJSONObject("documents");
            JSONArray names = entries.names();
            if (names != null) {
                for (int i = 0; i < names.length(); i++) {
                    JSONObject entry = entries.getJSONObject(names.getString(i));
                    if (complete(server, entry)) {
                        result.put(entry.getJSONObject("document"));
                    }
                }
            }
        } catch (Exception ignored) {
            // Never expose partial metadata when the local index cannot be read.
        }
        return result;
    }

    public synchronized WebResourceResponse intercept(String server, String path) {
        try {
            if ("/api/documents".equals(path)) {
                return jsonResponse(200, documents(server).toString());
            }
            boolean original = path != null && path.startsWith("/api/files/");
            boolean prepared = path != null && path.startsWith("/api/prepared-pages/");
            boolean musicxml = path != null && path.startsWith("/api/musicxml/");
            if (!original && !prepared && !musicxml) {
                return notFound();
            }
            String id = safeId(path.substring(original
                    ? "/api/files/".length() : musicxml ? "/api/musicxml/".length() : "/api/prepared-pages/".length()));
            JSONObject entries = manifest(server).getJSONObject("documents");
            JSONArray names = entries.names();
            if (names != null) {
                for (int i = 0; i < names.length(); i++) {
                    JSONObject entry = entries.getJSONObject(names.getString(i));
                    JSONObject document = entry.getJSONObject("document");
                    JSONArray resources = document.optJSONArray(original ? "files" : musicxml ? "musicxml_scores" : "prepared_pages");
                    if (resources == null) {
                        continue;
                    }
                    for (int j = 0; j < resources.length(); j++) {
                        JSONObject resource = resources.getJSONObject(j);
                        if (id.equals(resource.getString("id"))) {
                            File snapshot = snapshotDirectory(server, entry);
                            File file = new File(snapshot, (original ? "file-" : musicxml ? "musicxml-" : "page-") + id);
                            if (!file.isFile()) {
                                return notFound();
                            }
                            String mime = original
                                    ? safeMime(resource.getString("media_type")) : musicxml
                                    ? "application/vnd.recordare.musicxml+xml" : "image/png";
                            return new WebResourceResponse(mime, null, 200, "OK",
                                    Collections.singletonMap("Cache-Control", "no-store"),
                                    new FileInputStream(file));
                        }
                    }
                }
            }
        } catch (Exception ignored) {
            // Invalid IDs, corrupt metadata and absent files are all local misses.
        }
        return notFound();
    }

    public synchronized void remove(String server, String id) {
        try {
            safeId(id);
            JSONObject manifest = manifest(server);
            JSONObject entries = manifest.getJSONObject("documents");
            JSONObject previous = entries.optJSONObject(id);
            if (previous == null) {
                return;
            }
            entries.remove(id);
            writeJson(new File(serverDirectory(server), "manifest.json"), manifest);
            deleteTree(snapshotDirectory(server, previous));
        } catch (Exception e) {
            throw new IllegalStateException("Cannot remove offline document.", e);
        }
    }

    public File cameraFile() throws IOException {
        mkdir(captures);
        File file = new File(captures, UUID.randomUUID() + ".jpg");
        if (!file.createNewFile()) {
            throw new IOException("Cannot create camera capture.");
        }
        return file;
    }

    public synchronized String enqueue(String server, String title, List<File> photos) throws Exception {
        return enqueue(server, title, photos, UUID.randomUUID().toString(), true);
    }

    private String enqueue(String server, String title, List<File> photos, String id,
                           boolean cleanupCaptures) throws Exception {
        validateServer(server);
        uuid(id);
        if (title == null || title.length() > 300) {
            throw new IOException("Title must contain at most 300 characters.");
        }
        if (photos == null || photos.isEmpty() || photos.size() > 100) {
            throw new IOException("Upload between 1 and 100 photos.");
        }
        File directory = new File(jobs, id);
        File metadata = new File(directory, "job.json");
        if (metadata.exists() || new File(metadata.getPath() + ".bak").exists()) {
            JSONObject existing = readJson(metadata);
            if (!id.equals(existing.getString("id")) || !server.equals(existing.getString("server"))
                    || !title.equals(existing.getString("title"))
                    || existing.getJSONArray("photos").length() != photos.size()) {
                throw new IOException("Pending transfer identity mismatch.");
            }
            // A complete same-ID job is the commit record, even if capture cleanup began.
            if (completeJob(directory, existing)) {
                return id;
            }
        }
        // An interrupted same-ID copy is safe to rebuild: captures have not been deleted.
        for (File photo : photos) {
            ownedCapture(photo);
        }
        deleteTreeChecked(directory);
        mkdir(directory);
        boolean committed = false;
        try {
            JSONArray names = new JSONArray();
            long total = 0;
            for (int i = 0; i < photos.size(); i++) {
                File source = ownedCapture(photos.get(i));
                String name = i + ".jpg";
                long count;
                try (InputStream input = new FileInputStream(source);
                     FileOutputStream output = new FileOutputStream(new File(directory, name))) {
                    count = transfer(input, output, Math.min(FILE_LIMIT, JOB_LIMIT - total));
                    output.getFD().sync();
                }
                if (count == 0) {
                    throw new IOException("Camera photo is empty.");
                }
                total += count;
                names.put(name);
            }
            JSONObject job = new JSONObject().put("id", id).put("server", server)
                    .put("title", title).put("photos", names).put("error", "");
            // The job becomes visible only after all of its private photo copies are durable.
            writeJson(new File(directory, "job.json"), job);
            committed = true;
            for (File photo : cleanupCaptures ? photos : Collections.<File>emptyList()) {
                // Cleanup cannot turn a successfully committed enqueue into a reported failure.
                // The caller may have supplied the same capture more than once.
                try {
                    ownedCapture(photo).delete();
                } catch (IOException ignored) {
                    // The durable job owns its independent photo copies.
                }
            }
            return id;
        } finally {
            if (!committed) {
                deleteTree(directory);
            }
        }
    }

    /**
     * Crash-safe draft-to-queue transfer. Owns draft preference cleanup and capture
     * deletion; the caller must not clear either manually. Invoke off the UI thread.
     */
    public void queueDraft(String server, String title, List<File> photos) throws Exception {
        synchronized (queueLock) {
            recoverTransfers();
            validateServer(server);
            if (title == null || title.length() > 300 || photos == null
                    || photos.isEmpty() || photos.size() > 100) {
                throw new IOException("Invalid draft title or photo count.");
            }
            JSONArray paths = new JSONArray();
            long total = 0;
            for (File photo : photos) {
                if (photo.length() == 0 || photo.length() > FILE_LIMIT) {
                    throw new IOException("Each photo must be between 1 byte and 100 MB.");
                }
                total += photo.length();
                if (total > JOB_LIMIT) throw new IOException("Photo draft exceeds 250 MB.");
                paths.put(ownedCapture(photo).getAbsolutePath());
            }
            JSONObject transfer = new JSONObject().put("operation", "queue")
                    .put("id", UUID.randomUUID().toString()).put("server", server)
                    .put("title", title).put("photos", paths);
            writeJson(new File(root, "handoff.json"), transfer);
            recoverTransfers();
        }
    }

    /**
     * Crash-safe queue-to-draft transfer. Persists independent capture copies in
     * MainActivity preferences before removing the original queued job and photos.
     */
    public void editDraft(String id) throws Exception {
        synchronized (queueLock) {
            if (id != null && id.equals(activeUploadId)) {
                throw new IOException("Upload in progress; try again after it completes");
            }
            recoverTransfers();
            uuid(id);
            if (draftPreferences().contains("draftTitle")) {
                if (draftPreferences().contains("cameraPending")
                        || new JSONArray(draftPreferences().getString("draftPages", "[]")).length() != 0) {
                    throw new IOException("Finish the current photo draft before editing a pending upload.");
                }
                if (!draftPreferences().edit().remove("draftTitle").remove("draftServer")
                        .remove("draftPages").remove("cameraReplacement").commit()) {
                    throw new IOException("Cannot retire the empty photo draft.");
                }
            }
            // Fail before recording an intent for a job already uploaded or removed.
            JSONObject job = readJson(new File(new File(jobs, id), "job.json"));
            if (!id.equals(job.getString("id"))) {
                throw new IOException("Pending upload ID mismatch.");
            }
            writeJson(new File(root, "handoff.json"),
                    new JSONObject().put("operation", "edit").put("id", id));
            recoverTransfers();
        }
    }

    /**
     * Completes any durable transfer before uploads can run. Does not access shared
     * preferences unless this store has a handoff. Failures retain intent and throw.
     */
    public void recoverTransfers() throws Exception {
        File handoff = new File(root, "handoff.json");
        if (!handoff.exists() && !new File(handoff.getPath() + ".bak").exists()) {
            return;
        }
        synchronized (queueLock) {
            if (!handoff.exists() && !new File(handoff.getPath() + ".bak").exists()) {
                return;
            }
            JSONObject transfer = readJson(handoff);
            try {
                String id = uuid(transfer.getString("id"));
                String operation = transfer.getString("operation");
                if ("queue".equals(operation)) {
                    JSONArray paths = transfer.getJSONArray("photos");
                    List<File> photos = new ArrayList<>();
                    for (int i = 0; i < paths.length(); i++) {
                        photos.add(new File(paths.getString(i)));
                    }
                    synchronized (this) {
                        enqueue(transfer.getString("server"), transfer.getString("title"),
                                photos, id, false);
                    }
                    if (!draftPreferences().edit().remove("draftTitle").remove("draftServer")
                            .remove("draftPages").remove("cameraPending")
                            .remove("cameraReplacement").commit()) {
                        throw new IOException("Cannot clear the transferred photo draft.");
                    }
                    for (File photo : photos) {
                        deleteCaptureIfPresent(photo);
                    }
                } else if ("edit".equals(operation)) {
                    JSONObject draft = transfer.optJSONObject("draft");
                    if (draft == null) {
                        draft = pendingDraft(id);
                        transfer.put("draft", draft);
                        writeJson(handoff, transfer);
                    }
                    // If the previous preference commit succeeded before a crash, reuse
                    // exactly the same copies rather than creating a second photo draft.
                    JSONArray paths = draft.getJSONArray("photos");
                    for (int i = 0; i < paths.length(); i++) {
                        ownedCapture(new File(paths.getString(i)));
                    }
                    if (!draftPreferences().edit().putString("draftTitle", draft.getString("title"))
                            .putString("draftServer", draft.getString("server"))
                            .putString("draftPages", paths.toString())
                            .remove("cameraPending").remove("cameraReplacement").commit()) {
                        throw new IOException("Cannot save the transferred photo draft.");
                    }
                    File original = new File(jobs, id);
                    File retired = new File(root, "handoff-retired-" + id);
                    if (original.exists() && !original.renameTo(retired)) {
                        throw new IOException("Cannot retire the edited pending upload.");
                    }
                    // The handoff remains until deletion completes, including after restart.
                    deleteTreeChecked(retired);
                } else {
                    throw new IOException("Unknown pending transfer operation.");
                }
                new AtomicFile(handoff).delete();
                if (handoff.exists() || new File(handoff.getPath() + ".bak").exists()
                        || new File(handoff.getPath() + ".new").exists()) {
                    throw new IOException("Cannot finish pending transfer.");
                }
            } catch (Exception e) {
                try {
                    String message = e.getMessage();
                    transfer.put("error", message == null ? "Pending transfer failed."
                            : message.substring(0, Math.min(message.length(), 2000)));
                    writeJson(handoff, transfer);
                } catch (Exception ignored) {
                    // Never replace the original error or discard the durable intent.
                }
                throw e;
            }
        }
    }

    public boolean hasPendingTransfer() {
        File handoff = new File(root, "handoff.json");
        return handoff.exists() || new File(handoff.getPath() + ".bak").exists();
    }

    private SharedPreferences draftPreferences() {
        return context.getSharedPreferences("MainActivity", Context.MODE_PRIVATE);
    }

    private void deleteCaptureIfPresent(File photo) throws IOException {
        if (!photo.getCanonicalFile().getParentFile().equals(captures.getCanonicalFile())
                || !photo.getName().matches("[0-9a-f-]{36}\\.jpg")) {
            throw new IOException("Invalid transferred capture path.");
        }
        if (photo.exists() && !photo.delete()) {
            throw new IOException("Cannot remove a transferred capture.");
        }
    }

    private static boolean completeJob(File directory, JSONObject job) throws Exception {
        JSONArray names = job.getJSONArray("photos");
        long total = 0;
        if (names.length() == 0 || names.length() > 100) {
            return false;
        }
        for (int i = 0; i < names.length(); i++) {
            String name = names.getString(i);
            if (!name.equals(i + ".jpg")) {
                return false;
            }
            File photo = new File(directory, name);
            if (!photo.isFile() || photo.length() == 0 || photo.length() > FILE_LIMIT
                    || !photo.getCanonicalFile().getParentFile().equals(directory.getCanonicalFile())) {
                return false;
            }
            total += photo.length();
        }
        return total <= JOB_LIMIT;
    }

    public synchronized JSONArray pending() {
        JSONArray result = new JSONArray();
        for (File directory : jobDirectories()) {
            try {
                JSONObject job = readJson(new File(directory, "job.json"));
                result.put(new JSONObject().put("id", uuid(directory.getName()))
                        .put("title", job.getString("title")).put("server", job.getString("server"))
                        .put("error", job.optString("error", ""))
                        .put("photos", job.getJSONArray("photos").length())
                        .put("photo_count", job.getJSONArray("photos").length()));
            } catch (Exception e) {
                // Keep damaged jobs and their photos; they are never silently discarded.
                try {
                    result.put(new JSONObject().put("id", directory.getName())
                            .put("title", "Unreadable pending upload").put("server", "")
                            .put("error", "Pending upload metadata cannot be read.")
                            .put("photos", countPhotos(directory))
                            .put("photo_count", countPhotos(directory)));
                } catch (Exception ignored) {
                    // JSON construction with these scalar values cannot normally fail.
                }
            }
        }
        return result;
    }

    public void deletePending(String id) {
        synchronized (queueLock) {
        if (id != null && id.equals(activeUploadId)) {
            throw new IllegalStateException("Upload in progress; try again after it completes");
        }
        try {
            if (hasPendingTransfer()) {
                JSONObject handoff = readJson(new File(root, "handoff.json"));
                if (id.equals(handoff.getString("id"))) {
                    throw new IOException("This upload has an unfinished photo transfer. Free storage and reopen the app before deleting it.");
                }
            }
            discardJob(new File(jobs, uuid(id)));
        } catch (Exception e) {
            throw new IllegalStateException("Cannot delete pending upload.", e);
        }
        }
    }

    /**
     * Returns {server, title, photos: [absolute paths]} without changing the queue.
     * Photos are independent durable captures, suitable for enqueue() after editing.
     * Persist the returned draft before calling detachPending() on the same IO executor.
     */
    public JSONObject pendingDraft(String id) throws Exception {
        File directory = new File(jobs, uuid(id));
        JSONObject job = readJson(new File(directory, "job.json"));
        if (!id.equals(job.getString("id"))) {
            throw new IOException("Pending upload ID mismatch.");
        }
        validateServer(job.getString("server"));
        JSONArray sources = job.getJSONArray("photos");
        if (sources.length() == 0 || sources.length() > 100) {
            throw new IOException("Invalid pending photo count.");
        }
        JSONArray paths = new JSONArray();
        List<File> copies = new ArrayList<>();
        boolean complete = false;
        try {
            long total = 0;
            for (int i = 0; i < sources.length(); i++) {
                String name = sources.getString(i);
                if (!name.matches("[0-9]+\\.jpg")) {
                    throw new IOException("Invalid queued photo name.");
                }
                File source = new File(directory, name);
                if (!source.isFile() || !source.getCanonicalFile().getParentFile()
                        .equals(directory.getCanonicalFile())) {
                    throw new IOException("Queued photo is missing.");
                }
                File copy = cameraFile();
                copies.add(copy);
                try (InputStream input = new FileInputStream(source);
                     FileOutputStream output = new FileOutputStream(copy)) {
                    long count = transfer(input, output, Math.min(FILE_LIMIT, JOB_LIMIT - total));
                    if (count == 0) {
                        throw new IOException("Queued photo is empty.");
                    }
                    total += count;
                    output.getFD().sync();
                }
                paths.put(copy.getAbsolutePath());
            }
            JSONObject draft = new JSONObject().put("server", job.getString("server"))
                    .put("title", job.getString("title")).put("photos", paths);
            complete = true;
            return draft;
        } finally {
            if (!complete) {
                for (File copy : copies) {
                    copy.delete();
                }
            }
        }
    }

    /**
     * Removes only queue visibility, retaining all original job photos and metadata.
     * Call only after pendingDraft() has been persisted by the UI. A later enqueue()
     * creates a new upload ID, never reusing an old idempotency receipt.
     */
    public void detachPending(String id) throws Exception {
        File directory = new File(jobs, uuid(id));
        File manifest = new File(directory, "job.json");
        // Recover an interrupted AtomicFile write before renaming its committed base.
        readJson(manifest);
        if (!manifest.renameTo(new File(directory, "detached.json"))) {
            throw new IOException("Cannot detach pending upload.");
        }
    }

    public void sync() {
        synchronized (syncLock) {
            if (Thread.currentThread().isInterrupted()) {
                return;
            }
            try {
                recoverTransfers();
            } catch (Exception e) {
                // Fail closed: an edit intent must prevent its original job from uploading.
                return;
            }
            List<File> directories;
            synchronized (queueLock) {
                directories = jobDirectories();
            }
            for (File directory : directories) {
                JSONObject job = null;
                synchronized (queueLock) {
                    if (Thread.currentThread().isInterrupted()) {
                        return;
                    }
                    try {
                        // A handoff may have started while another job was uploading.
                        recoverTransfers();
                    } catch (Exception e) {
                        return;
                    }
                    File metadata = new File(directory, "job.json");
                    if (!metadata.exists() && !new File(metadata.getPath() + ".bak").exists()) {
                        continue;
                    }
                    try {
                        job = readJson(metadata);
                        if (!uuid(directory.getName()).equals(uuid(job.getString("id")))) {
                            throw new IOException("Pending upload ID mismatch.");
                        }
                        validateServer(job.getString("server"));
                        job.getString("title");
                        job.getJSONArray("photos");
                        activeUploadId = directory.getName();
                    } catch (Exception e) {
                        recordUploadError(directory, job, e);
                        continue;
                    }
                }
                try {
                    upload(directory, job);
                    synchronized (queueLock) {
                        if (Thread.currentThread().isInterrupted()) {
                            throw new IOException("Upload cancelled; confirmation will be retried.");
                        }
                        // Only a validated successful response reaches this deletion.
                        discardJob(directory);
                    }
                } catch (Exception e) {
                    synchronized (queueLock) {
                        recordUploadError(directory, job, e);
                    }
                } finally {
                    synchronized (queueLock) {
                        activeUploadId = null;
                    }
                }
                if (Thread.currentThread().isInterrupted()) {
                    return;
                }
            }
        }
    }

    /** Caller holds queueLock, including for metadata validation failures. */
    private void recordUploadError(File directory, JSONObject job, Exception e) {
        if (job != null && directory.exists()) {
            try {
                String error = e.getMessage();
                job.put("error", error == null ? "Upload failed." : error.substring(0,
                        Math.min(error.length(), 2000)));
                writeJson(new File(directory, "job.json"), job);
            } catch (Exception ignored) {
                // The original durable job remains available after a disk write failure.
            }
        }
    }

    private void upload(File directory, JSONObject job) throws Exception {
        JSONArray names = job.getJSONArray("photos");
        if (names.length() < 1 || names.length() > 100) {
            throw new IOException("Upload between 1 and 100 photos.");
        }
        List<File> photos = new ArrayList<>();
        long total = 0;
        for (int i = 0; i < names.length(); i++) {
            String name = names.getString(i);
            if (!name.matches("[0-9]+\\.jpg")) {
                throw new IOException("Invalid queued photo name.");
            }
            File file = new File(directory, name);
            if (!file.isFile() || !file.getCanonicalFile().getParentFile().equals(directory.getCanonicalFile())
                    || file.length() == 0 || file.length() > FILE_LIMIT) {
                throw new IOException("Queued photo is missing, empty, or exceeds 100 MB.");
            }
            total += file.length();
            if (total > JOB_LIMIT) {
                throw new IOException("Queued upload exceeds 250 MB.");
            }
            photos.add(file);
        }
        HttpURLConnection connection = connect(job.getString("server"), "/api/documents");
        String boundary = "ScoreArchive" + UUID.randomUUID().toString().replace("-", "");
        try {
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setChunkedStreamingMode(64 * 1024);
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
            try (OutputStream output = connection.getOutputStream()) {
                field(output, boundary, "group", "true");
                field(output, boundary, "title", job.getString("title"));
                field(output, boundary, "client_upload_id", uuid(job.getString("id")));
                long uploaded = 0;
                for (int i = 0; i < photos.size(); i++) {
                    write(output, "--" + boundary + "\r\nContent-Disposition: form-data; "
                            + "name=\"files\"; filename=\"photo-" + (i + 1) + ".jpg\"\r\n"
                            + "Content-Type: image/jpeg\r\n\r\n");
                    long count;
                    try (InputStream input = new FileInputStream(photos.get(i))) {
                        count = transfer(input, output, Math.min(FILE_LIMIT, JOB_LIMIT - uploaded));
                    }
                    if (count == 0) {
                        throw new IOException("Queued photo is empty.");
                    }
                    uploaded += count;
                    write(output, "\r\n");
                }
                write(output, "--" + boundary + "--\r\n");
            }
            int status = connection.getResponseCode();
            if (status != 200 && status != 201) {
                throw httpError(connection, status);
            }
            JSONArray response = new JSONArray(readText(connection.getInputStream(), JSON_LIMIT));
            if (response.length() == 0) {
                throw new IOException("Upload response contains no documents.");
            }
            for (int i = 0; i < response.length(); i++) {
                JSONObject document = response.getJSONObject(i);
                safeId(document.getString("id"));
                document.getString("title");
                JSONArray files = document.getJSONArray("files");
                if (files.length() == 0) {
                    throw new IOException("Upload response contains no files.");
                }
                for (int j = 0; j < files.length(); j++) {
                    safeId(files.getJSONObject(j).getString("id"));
                }
            }
        } finally {
            disconnect(connection);
        }
    }

    private long fetch(String server, String path, File destination, long limit) throws Exception {
        HttpURLConnection connection = connect(server, path);
        try {
            requireStatus(connection, 200);
            long declared = connection.getContentLengthLong();
            if (declared > limit) {
                throw new IOException("Offline snapshot exceeds 500 MB.");
            }
            try (InputStream input = connection.getInputStream();
                 FileOutputStream output = new FileOutputStream(destination)) {
                long count = transfer(input, output, limit);
                if (count == 0 || (declared >= 0 && count != declared)) {
                    throw new IOException("Downloaded file is empty or incomplete.");
                }
                output.getFD().sync();
                return count;
            }
        } finally {
            disconnect(connection);
        }
    }

    private static HttpURLConnection connect(String server, String path) throws Exception {
        if (Thread.currentThread().isInterrupted()) {
            throw new IOException("Network request cancelled.");
        }
        validateServer(server);
        String base = server.endsWith("/") ? server.substring(0, server.length() - 1) : server;
        HttpURLConnection connection = (HttpURLConnection) new URL(base + path).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(60000);
        connection.setUseCaches(false);
        connection.setRequestProperty("Accept-Encoding", "identity");
        connection.setRequestProperty("Accept", "application/json, */*");
        activeConnections.put(Thread.currentThread(), connection);
        if (Thread.currentThread().isInterrupted()) {
            disconnect(connection);
            throw new IOException("Network request cancelled.");
        }
        return connection;
    }

    private static void disconnect(HttpURLConnection connection) {
        try {
            connection.disconnect();
        } finally {
            activeConnections.remove(Thread.currentThread(), connection);
        }
    }

    private static void validateServer(String server) throws Exception {
        URI uri = new URI(server);
        if (!("http".equals(uri.getScheme()) || "https".equals(uri.getScheme()))
                || uri.getHost() == null || uri.getRawUserInfo() != null
                || uri.getRawQuery() != null || uri.getRawFragment() != null
                || (uri.getPort() != -1 && (uri.getPort() < 1 || uri.getPort() > 65535))
                || (uri.getRawPath() != null && !uri.getRawPath().isEmpty()
                    && !"/".equals(uri.getRawPath()))) {
            throw new IOException("Server must be an HTTP or HTTPS origin without credentials.");
        }
    }

    private File serverDirectory(String server) throws Exception {
        validateServer(server);
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(server.getBytes(StandardCharsets.UTF_8));
        StringBuilder key = new StringBuilder();
        for (byte value : digest) {
            key.append(String.format(java.util.Locale.ROOT, "%02x", value & 255));
        }
        return new File(servers, key.toString());
    }

    private JSONObject manifest(String server) throws Exception {
        File file = new File(serverDirectory(server), "manifest.json");
        AtomicFile atomic = new AtomicFile(file);
        if (!file.exists() && !new File(file.getPath() + ".bak").exists()) {
            return new JSONObject().put("server", server).put("documents", new JSONObject());
        }
        JSONObject value;
        try (InputStream input = atomic.openRead()) {
            value = new JSONObject(readText(input, JSON_LIMIT));
        }
        if (!server.equals(value.getString("server"))) {
            throw new IOException("Offline server identity mismatch.");
        }
        value.getJSONObject("documents");
        return value;
    }

    private File snapshotDirectory(String server, JSONObject entry) throws Exception {
        return new File(new File(serverDirectory(server), "snapshots"), uuid(entry.getString("snapshot")));
    }

    private boolean complete(String server, JSONObject entry) throws Exception {
        File directory = snapshotDirectory(server, entry);
        JSONObject document = entry.getJSONObject("document");
        JSONArray files = document.getJSONArray("files");
        if (files.length() == 0) {
            return false;
        }
        for (int i = 0; i < files.length(); i++) {
            JSONObject resource = files.getJSONObject(i);
            File file = new File(directory, "file-" + safeId(resource.getString("id")));
            if (!file.isFile() || file.length() == 0
                    || (resource.has("size") && file.length() != resource.getLong("size"))) {
                return false;
            }
        }
        JSONArray pages = document.optJSONArray("prepared_pages");
        if (pages != null) {
            for (int i = 0; i < pages.length(); i++) {
                File file = new File(directory, "page-" + safeId(pages.getJSONObject(i).getString("id")));
                if (!file.isFile() || file.length() == 0) {
                    return false;
                }
            }
        }
        JSONArray scores = document.optJSONArray("musicxml_scores");
        if (scores != null) {
            for (int i = 0; i < scores.length(); i++) {
                File file = new File(directory, "musicxml-" + safeId(scores.getJSONObject(i).getString("id")));
                if (!file.isFile() || file.length() == 0) return false;
            }
        }
        return true;
    }

    private File ownedCapture(File file) throws IOException {
        if (file == null || !file.isFile()
                || !file.getCanonicalFile().getParentFile().equals(captures.getCanonicalFile())
                || !file.getName().matches("[0-9a-f-]{36}\\.jpg")) {
            throw new IOException("Photo must be an app-private camera capture.");
        }
        return file;
    }

    private List<File> jobDirectories() {
        List<File> result = new ArrayList<>();
        File[] entries = jobs.listFiles();
        if (entries != null) {
            for (File entry : entries) {
                if (entry.isDirectory() && entry.getName().matches("[0-9a-f-]{36}")
                        && (new File(entry, "job.json").exists()
                        || new File(entry, "job.json.bak").exists())) {
                    result.add(entry);
                }
            }
        }
        Collections.sort(result, (a, b) -> a.getName().compareTo(b.getName()));
        return result;
    }

    private static int countPhotos(File directory) {
        File[] files = directory.listFiles((dir, name) -> name.matches("[0-9]+\\.jpg"));
        return files == null ? 0 : files.length;
    }

    private void discardJob(File directory) throws IOException {
        if (!directory.exists()) {
            return;
        }
        // Hide the whole job atomically, never remove photos from a visible job.
        File trash = new File(root, "discarded-" + UUID.randomUUID());
        if (!directory.renameTo(trash)) {
            throw new IOException("Cannot retire pending upload.");
        }
        deleteTree(trash);
    }

    private static JSONObject readJson(File file) throws Exception {
        try (InputStream input = new AtomicFile(file).openRead()) {
            return new JSONObject(readText(input, JSON_LIMIT));
        }
    }

    private static void writeJson(File file, JSONObject value) throws Exception {
        mkdir(file.getParentFile());
        byte[] bytes = value.toString().getBytes(StandardCharsets.UTF_8);
        if (bytes.length > JSON_LIMIT) {
            throw new IOException("Local metadata exceeds its size limit.");
        }
        AtomicFile atomic = new AtomicFile(file);
        FileOutputStream output = null;
        try {
            output = atomic.startWrite();
            output.write(bytes);
            output.getFD().sync();
            atomic.finishWrite(output);
        } catch (Exception e) {
            if (output != null) {
                atomic.failWrite(output);
            }
            throw e;
        }
    }

    private static long transfer(InputStream input, OutputStream output, long limit) throws IOException {
        byte[] buffer = new byte[64 * 1024];
        long total = 0;
        int count;
        while (true) {
            if (Thread.currentThread().isInterrupted()) {
                throw new IOException("File transfer cancelled.");
            }
            count = input.read(buffer);
            if (count == -1) {
                break;
            }
            if (count > limit - total) {
                throw new IOException("File or storage size limit exceeded.");
            }
            output.write(buffer, 0, count);
            total += count;
        }
        if (Thread.currentThread().isInterrupted()) {
            throw new IOException("File transfer cancelled.");
        }
        return total;
    }

    private static String readText(InputStream input, int limit) throws IOException {
        try (InputStream stream = input; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            transfer(stream, output, limit);
            return new String(output.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    private static void field(OutputStream output, String boundary, String name, String value)
            throws IOException {
        write(output, "--" + boundary + "\r\nContent-Disposition: form-data; name=\""
                + name + "\"\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n" + value + "\r\n");
    }

    private static void write(OutputStream output, String text) throws IOException {
        output.write(text.getBytes(StandardCharsets.UTF_8));
    }

    private static void requireStatus(HttpURLConnection connection, int expected) throws IOException {
        int status = connection.getResponseCode();
        if (status != expected) {
            throw httpError(connection, status);
        }
    }

    private static IOException httpError(HttpURLConnection connection, int status) {
        // Do not store an untrusted HTML response or follow a redirected destination.
        return new IOException("Server returned HTTP " + status + ". Uploads remain queued until confirmed.");
    }

    private static String safeId(String id) throws IOException {
        if (id == null || !id.matches("[A-Za-z0-9_-]{1,128}")) {
            throw new IOException("Invalid resource ID.");
        }
        return id;
    }

    private static String uuid(String id) throws IOException {
        try {
            if (!UUID.fromString(id).toString().equals(id)) {
                throw new IllegalArgumentException();
            }
            return id;
        } catch (RuntimeException e) {
            throw new IOException("Invalid local storage ID.", e);
        }
    }

    private static String safeMime(String mime) throws IOException {
        if (!("application/pdf".equals(mime) || "image/jpeg".equals(mime)
                || "image/png".equals(mime) || "image/webp".equals(mime))) {
            throw new IOException("Unsupported offline file type.");
        }
        return mime;
    }

    private static WebResourceResponse jsonResponse(int status, String text) {
        return new WebResourceResponse("application/json", "UTF-8", status,
                status == 200 ? "OK" : "Not Found",
                Collections.singletonMap("Cache-Control", "no-store"),
                new ByteArrayInputStream(text.getBytes(StandardCharsets.UTF_8)));
    }

    private static WebResourceResponse notFound() {
        return jsonResponse(404, "{\"detail\":\"Not available offline.\"}");
    }

    private static void mkdir(File directory) throws IOException {
        if (!directory.isDirectory() && !directory.mkdirs()) {
            throw new IOException("Cannot create private storage directory.");
        }
    }

    private static void deleteTree(File directory) {
        File[] children = directory.listFiles();
        if (children != null) {
            for (File child : children) {
                deleteTree(child);
            }
        }
        directory.delete();
    }

    private static void deleteTreeChecked(File directory) throws IOException {
        if (!directory.exists()) {
            return;
        }
        File[] children = directory.listFiles();
        if (directory.isDirectory() && children == null) {
            throw new IOException("Cannot list private transfer storage.");
        }
        if (children != null) {
            for (File child : children) {
                deleteTreeChecked(child);
            }
        }
        if (!directory.delete()) {
            throw new IOException("Cannot remove private transfer storage.");
        }
    }
}
