package io.github.thedarkroot.qbot;

import android.app.job.JobParameters;
import android.app.job.JobService;

/** Asks for new alerts four times an hour; the phone chooses the moment that costs the least battery. */
public final class PollJob extends JobService {
    @Override
    public boolean onStartJob(final JobParameters params) {
        if (new Conf(this).mode() == Conf.LIVE && !LiveService.running) News.apply(this);
        new Thread("qbot-poll") {
            @Override
            public void run() {
                try {
                    News.fetch(PollJob.this, 0);
                } catch (Server.Gone e) {
                    android.util.Log.i("qbot", "signed out");
                } catch (RuntimeException e) {   // never a crash message for something nobody was looking at
                    android.util.Log.w("qbot", "alerts could not be fetched", e);
                }
                jobFinished(params, false);
            }
        }.start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) { return false; }
}
