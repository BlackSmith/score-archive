package org.scorearchive.app;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Future;

/** Network-constrained retries, including when the activity is not open. */
public class UploadService extends JobService {
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final ConcurrentHashMap<Integer, Run> runs = new ConcurrentHashMap<>();

    private static class Run {
        volatile boolean stopped;
        volatile Thread worker;
        volatile Future<?> future;
        void stop() {
            stopped = true;
            if (worker != null) {
                worker.interrupt();
                OfflineStore.cancelNetwork(worker);
            }
            if (future != null) future.cancel(true);
        }
    }

    public static void schedule(Context context) {
        JobScheduler scheduler = (JobScheduler) context.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        ComponentName service = new ComponentName(context, UploadService.class);
        scheduler.schedule(new JobInfo.Builder(100, service)
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setPersisted(true).setPeriodic(15 * 60 * 1000L).build());
        scheduler.schedule(new JobInfo.Builder(101, service)
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setMinimumLatency(1000).setPersisted(true).build());
    }

    @Override public boolean onStartJob(JobParameters parameters) {
        Run run = new Run();
        Run previous = runs.put(parameters.getJobId(), run);
        if (previous != null) previous.stop();
        run.future = executor.submit(() -> {
            run.worker = Thread.currentThread();
            if (run.stopped) return;
            boolean retry = false;
            try {
                OfflineStore store = OfflineStore.shared(this);
                store.sync();
                retry = store.pending().length() > 0;
            } catch (Exception error) { retry = true; }
            if (!run.stopped) jobFinished(parameters, parameters.getJobId() == 101 && retry);
            runs.remove(parameters.getJobId(), run);
        });
        return true;
    }

    @Override public boolean onStopJob(JobParameters parameters) {
        Run run = runs.remove(parameters.getJobId());
        if (run != null) run.stop();
        return true;
    }
    @Override public void onDestroy() {
        for (Run run : runs.values()) run.stop();
        runs.clear();
        executor.shutdownNow();
        super.onDestroy();
    }
}
