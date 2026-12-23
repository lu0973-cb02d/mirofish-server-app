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
import java.util.*;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * 把要盯的项目一起查一遍，然后排下一次：间隔固定，不用 WorkManager 的指数退避。
 * 系统按整个 App 限制后台次数，所以不管盯几个项目都只有一个任务。
 */
public class RunWorker extends Worker {
    private static final String NAME = "runs";

    public RunWorker(Context context, WorkerParameters params) { super(context, params); }

    /** 要盯的项目：项目编号对应一条 Watches 的记录。 */
    private static SharedPreferences store(Context context) { return context.getSharedPreferences("watches", Context.MODE_PRIVATE); }

    private static Map<String, String> watches(Context context) {
        Map<String, String> found = new TreeMap<>();
        for (Map.Entry<String, ?> entry : store(context).getAll().entrySet()) found.put(entry.getKey(), (String) entry.getValue());
        return found;
    }

    static synchronized void watch(Context context, String server, String id, boolean autoReport) throws JSONException {
        store(context).edit().putString(id, Watches.start(server, autoReport, System.currentTimeMillis())).commit();
        schedule(context, ExistingWorkPolicy.REPLACE);
    }

    static synchronized void forget(Context context) {
        WorkManager.getInstance(context).cancelUniqueWork(NAME);
        store(context).edit().clear().commit();
    }

    /** 期间用户可能又点了提醒或退出了登录，记录变了就不动它。 */
    private static synchronized void apply(Context context, String id, String before, Watches.Review review) {
        if (!before.equals(store(context).getString(id, null))) return;
        if (review.text != null) show(context, id, review.name, review.text);
        store(context).edit().putString(id, review.next).commit();
    }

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

    static void schedule(Context context, ExistingWorkPolicy policy) {
        for (Map.Entry<String, String> watch : watches(context).entrySet())
            if (Watches.over(watch.getValue(), System.currentTimeMillis())) apply(context, watch.getKey(), watch.getValue(), Watches.Review.DROP);
        if (watches(context).isEmpty()) return;
        WorkManager.getInstance(context).enqueueUniqueWork(NAME, policy, new OneTimeWorkRequest.Builder(RunWorker.class)
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setInitialDelay(minutes(bucket(context)), TimeUnit.MINUTES).build());
    }

    @NonNull @Override public Result doWork() {
        Context context = getApplicationContext();
        SharedPreferences prefs = context.getSharedPreferences("CapacitorStorage", 0);
        String server = prefs.getString("server", "");
        String token = prefs.getString("session", "");
        // 查询前先取好清单：查询期间新点的提醒不能拿这次的旧状态去判断，留给下一次
        Map<String, String> watches = watches(context);
        // 登录失效就停下。重新登录后，离开 App 时会接着排
        if (watches.isEmpty() || token.isEmpty() || !server.startsWith("https://")) return Result.success();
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
            if (code == 200) {
                StringBuilder text = new StringBuilder();
                try (BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"))) {
                    String line;
                    while ((line = r.readLine()) != null) text.append(line);
                }
                JSONArray projects = new JSONObject(text.toString()).getJSONObject("data").getJSONArray("projects");
                for (Map.Entry<String, String> watch : watches.entrySet())
                    apply(context, watch.getKey(), watch.getValue(),
                        Watches.review(watch.getKey(), watch.getValue(), server, projects, System.currentTimeMillis()));
            }
        } catch (IOException | JSONException e) {
            // 网络或服务器一时不通，下次再查
        } finally {
            if (conn != null) conn.disconnect();
        }
        // 期间被取消或重新排过时不再接力
        if (!isStopped()) schedule(context, ExistingWorkPolicy.APPEND_OR_REPLACE);
        return Result.success();
    }

    private static void show(Context context, String project, String name, String text) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (Build.VERSION.SDK_INT >= 26)
            manager.createNotificationChannel(new NotificationChannel("runs", "推演进度", NotificationManager.IMPORTANCE_DEFAULT));
        // data 不同，系统才会把各项目的点击动作分开存
        Intent intent = new Intent(context, MainActivity.class)
            .setData(Uri.parse("mirofish://project/" + project))
            .putExtra(RunAlerts.EXTRA_PROJECT, project)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent open = PendingIntent.getActivity(context, 0, intent,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        manager.notify(project, 1, new NotificationCompat.Builder(context, "runs")
            .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
            .setContentTitle(name.isEmpty() ? "MiroFish" : name)
            .setContentText(text)
            .setAutoCancel(true).setContentIntent(open).build());
    }
}
