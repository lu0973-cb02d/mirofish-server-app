package io.mirofish.studio;

import android.app.*;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import androidx.core.app.NotificationCompat;
import androidx.work.*;
import java.net.URL;
import java.io.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

public class RunWorker extends Worker {
    public RunWorker(Context context, WorkerParameters params) { super(context, params); }

    @Override public Result doWork() {
        Context ctx = getApplicationContext();
        SharedPreferences prefs = ctx.getSharedPreferences("CapacitorStorage", 0);
        String server = getInputData().getString("server");
        String id = getInputData().getString("id");
        String token = prefs.getString("session", "");
        if (token.isEmpty() || server == null || !server.startsWith("https://")
            || !server.equals(prefs.getString("server", ""))) return Result.failure();
        HttpsURLConnection conn = null;
        try {
            conn = (HttpsURLConnection) new URL(server + "/api/simulation/" + id + "/run-status").openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(15000);
            conn.setRequestProperty("Authorization", "Bearer " + token);
            conn.setRequestProperty("X-MiroFish-Studio", "1");
            int code = conn.getResponseCode();
            if (code == 401 || code == 403 || code == 404) return Result.failure();
            if (code != 200) return later();
            StringBuilder text = new StringBuilder();
            try (BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"))) {
                String line;
                while ((line = r.readLine()) != null) text.append(line);
            }
            String state = new JSONObject(text.toString()).getJSONObject("data").getString("runner_status");
            if (!state.matches("completed|stopped|failed")) return later();
            if (isStopped() || !token.equals(prefs.getString("session", ""))) return Result.failure();
            NotificationManager manager = ctx.getSystemService(NotificationManager.class);
            if (Build.VERSION.SDK_INT >= 26)
                manager.createNotificationChannel(new NotificationChannel("runs", "推演进度", NotificationManager.IMPORTANCE_DEFAULT));
            PendingIntent open = PendingIntent.getActivity(ctx, 0, new android.content.Intent(ctx, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            manager.notify(id, 1, new NotificationCompat.Builder(ctx, "runs")
                .setSmallIcon(android.R.drawable.stat_notify_sync_noanim).setContentTitle("MiroFish")
                .setContentText(state.equals("completed") ? "推演已完成" : state.equals("failed") ? "推演失败" : "推演已停止")
                .setAutoCancel(true).setContentIntent(open).build());
            return Result.success();
        } catch (IOException | org.json.JSONException e) {
            return later();
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private Result later() { return getRunAttemptCount() < 150 ? Result.retry() : Result.failure(); }
}
