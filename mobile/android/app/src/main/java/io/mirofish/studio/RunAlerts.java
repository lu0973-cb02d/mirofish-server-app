package io.mirofish.studio;

import android.os.Build;
import androidx.work.*;
import com.getcapacitor.*;
import com.getcapacitor.annotation.*;

@CapacitorPlugin(name="RunAlerts", permissions={
    @Permission(alias="notify", strings={"android.permission.POST_NOTIFICATIONS"})
})
public class RunAlerts extends Plugin {
    @PluginMethod public void watch(PluginCall call) {
        if (Build.VERSION.SDK_INT >= 33 && getPermissionState("notify") != PermissionState.GRANTED) {
            requestPermissionForAlias("notify", call, "schedule");
        } else schedule(call);
    }

    @PermissionCallback private void schedule(PluginCall call) {
        if (Build.VERSION.SDK_INT >= 33 && getPermissionState("notify") != PermissionState.GRANTED) {
            call.reject("请允许通知");
            return;
        }
        String id = call.getString("id", "");
        if (!id.matches("[a-zA-Z0-9_-]{1,128}")) {
            call.reject("无效的推演编号");
            return;
        }
        String server = getContext().getSharedPreferences("CapacitorStorage", 0).getString("server", "");
        Data data = new Data.Builder().putString("id", id).putString("server", server).build();
        OneTimeWorkRequest job = new OneTimeWorkRequest.Builder(RunWorker.class)
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setInputData(data).addTag("runs").build();
        WorkManager.getInstance(getContext()).enqueueUniqueWork(server + "/" + id, ExistingWorkPolicy.REPLACE, job);
        call.resolve();
    }

    @PluginMethod public void cancel(PluginCall call) {
        WorkManager.getInstance(getContext()).cancelAllWorkByTag("runs");
        call.resolve();
    }
}
