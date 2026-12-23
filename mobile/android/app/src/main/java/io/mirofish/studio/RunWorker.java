package io.mirofish.studio;

import android.app.*;
import android.app.usage.UsageStatsManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import androidx.annotation.NonNull;
import androidx.core.app.NotificationCompat;
import androidx.work.*;
import java.net.URL;
import java.io.*;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** 每次只查一遍，然后排下一次：间隔固定，不用 WorkManager 的指数退避。 */
public class RunWorker extends Worker {
    static final long MAX_WATCH_MS = TimeUnit.HOURS.toMillis(48);

    public RunWorker(Context context, WorkerParameters params) { super(context, params); }

    /**
     * 一段时间没打开 App，系统就会限制它在后台能跑几次（安卓 16：4 小时 10 次，再久没打开是 12 小时 8 次、一天 3 次）。
     * 照着上限均匀排开，免得头二十分钟就用完，后面几小时都查不了。
     */
    static long minutes(int bucket) {
        if (bucket <= UsageStatsManager.STANDBY_BUCKET_ACTIVE) return 2;
        if (bucket <= UsageStatsManager.STANDBY_BUCKET_WORKING_SET) return 25;
        if (bucket <= UsageStatsManager.STANDBY_BUCKET_FREQUENT) return 95;
        return 490;
    }

    private static int bucket(Context context) {
        return Build.VERSION.SDK_INT < 28 ? 0 : context.getSystemService(UsageStatsManager.class).getAppStandbyBucket();
    }

    static void enqueue(Context context, Data data, ExistingWorkPolicy policy) {
        OneTimeWorkRequest job = new OneTimeWorkRequest.Builder(RunWorker.class)
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setInitialDelay(minutes(bucket(context)), TimeUnit.MINUTES)
            .setInputData(data).addTag("runs").build();
        WorkManager.getInstance(context).enqueueUniqueWork(data.getString("server") + "/" + data.getString("id"), policy, job);
    }

    @NonNull @Override public Result doWork() {
        Context ctx = getApplicationContext();
        SharedPreferences prefs = ctx.getSharedPreferences("CapacitorStorage", 0);
        String server = getInputData().getString("server");
        String id = getInputData().getString("id");
        String token = prefs.getString("session", "");
        // 退出登录、换了服务器、关掉提醒或盯得太久就停
        if (token.isEmpty() || server == null || !server.startsWith("https://")
            || !server.equals(prefs.getString("server", "")) || prefs.getString("alerts", "").equals("off")
            || System.currentTimeMillis() > getInputData().getLong("until", 0)) return Result.success();
        HttpsURLConnection conn = null;
        try {
            conn = (HttpsURLConnection) new URL(server + "/studio-api/records").openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(15000);
            conn.setRequestProperty("Authorization", "Bearer " + token);
            conn.setRequestProperty("X-MiroFish-Studio", "1");
            int code = conn.getResponseCode();
            if (code == 401 || code == 403 || code == 404) return Result.success();
            if (code != 200) return again(getInputData());
            StringBuilder text = new StringBuilder();
            try (BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"))) {
                String line;
                while ((line = r.readLine()) != null) text.append(line);
            }
            return check(new JSONObject(text.toString()).getJSONObject("data"), id);
        } catch (IOException | JSONException e) {
            return again(getInputData());
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private Result check(JSONObject records, String id) throws JSONException {
        JSONArray projects = records.getJSONArray("projects");
        JSONObject p = null;
        for (int i = 0; i < projects.length() && p == null; i++)
            if (projects.getJSONObject(i).optString("project_id").equals(id)) p = projects.getJSONObject(i);
        if (p == null) return Result.success();   // 项目已删除
        long now = System.currentTimeMillis();
        long since = getInputData().getLong("since", 0);
        RunState.Event event = RunState.of(text(p, "status"), !text(p, "simulation_id").isEmpty(),
            text(p, "simulation_status"), text(p, "simulation_run_status"),
            text(p, "report_id").isEmpty() ? "" : text(p, "report_status"),
            getInputData().getBoolean("autoReport", false), since == 0 ? 0 : now - since);
        Data.Builder next = new Data.Builder().putAll(getInputData())
            .putLong("since", event == RunState.Event.AWAIT_REPORT ? (since == 0 ? now : since) : 0);
        if (event.text != null && !event.name().equals(getInputData().getString("told"))) {
            if (isStopped()) return Result.success();
            show(id, p.optString("name"), event.text);
            next.putString("told", event.name());
        }
        return event.end ? Result.success() : again(next.build());
    }

    // JSON 的 null 用 optString 会变成 "null"
    private static String text(JSONObject o, String key) { return o.isNull(key) ? "" : o.optString(key); }

    private Result again(Data data) {
        // 期间被取消或被新的提醒替换时不再接力
        if (!isStopped()) enqueue(getApplicationContext(), data, ExistingWorkPolicy.APPEND_OR_REPLACE);
        return Result.success();
    }

    private void show(String id, String name, String message) {
        Context ctx = getApplicationContext();
        NotificationManager manager = ctx.getSystemService(NotificationManager.class);
        if (Build.VERSION.SDK_INT >= 26)
            manager.createNotificationChannel(new NotificationChannel("runs", "推演进度", NotificationManager.IMPORTANCE_DEFAULT));
        // data 不同，系统才会把各项目的点击动作分开存
        Intent intent = new Intent(ctx, MainActivity.class)
            .setData(Uri.parse("mirofish://project/" + id))
            .putExtra(RunAlerts.EXTRA_PROJECT, id)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent open = PendingIntent.getActivity(ctx, 0, intent,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        manager.notify(id, 1, new NotificationCompat.Builder(ctx, "runs")
            .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
            .setContentTitle(name.isEmpty() ? "MiroFish" : name)
            .setContentText(message)
            .setAutoCancel(true).setContentIntent(open).build());
    }
}
