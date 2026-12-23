package io.mirofish.studio;

import android.content.Intent;
import android.os.Build;
import androidx.core.app.NotificationManagerCompat;
import androidx.work.ExistingWorkPolicy;
import com.getcapacitor.*;
import com.getcapacitor.annotation.*;

@CapacitorPlugin(name="RunAlerts", permissions={
    @Permission(alias="notify", strings={"android.permission.POST_NOTIFICATIONS"})
})
public class RunAlerts extends Plugin {
    static final String EXTRA_PROJECT = "mirofish.project";
    private static final String ID = "[a-zA-Z0-9_-]{1,128}";

    // 冷启动时页面还没订阅，事件会留到订阅时再发
    @Override public void load() { open(getActivity().getIntent()); }

    @Override protected void handleOnNewIntent(Intent intent) { open(intent); }

    // 离开 App 时重新计时：刚用过，系统允许查得勤
    @Override protected void handleOnStop() { RunWorker.schedule(getContext(), ExistingWorkPolicy.REPLACE); }

    private void open(Intent intent) {
        String id = intent == null ? null : intent.getStringExtra(EXTRA_PROJECT);
        // 从最近任务里恢复时系统会重放旧 intent，不再跳转
        if (id == null || !id.matches(ID) || (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return;
        intent.removeExtra(EXTRA_PROJECT);
        notifyListeners("open", new JSObject().put("id", id), true);
    }

    private boolean granted() { return NotificationManagerCompat.from(getContext()).areNotificationsEnabled(); }

    @PluginMethod public void permission(PluginCall call) {
        call.resolve(new JSObject().put("granted", granted()));
    }

    @PluginMethod public void watch(PluginCall call) {
        // 没回答过才问，拒绝后不再打扰。系统偶尔会自己把窗口收走，那不算回答，下次接着问
        if (Build.VERSION.SDK_INT >= 33 && getPermissionState("notify") == PermissionState.PROMPT)
            requestPermissionForAlias("notify", call, "schedule");
        else schedule(call);
    }

    @PermissionCallback private void schedule(PluginCall call) {
        if (!granted()) {
            call.reject("没有通知权限");
            return;
        }
        String id = call.getString("id", "");
        if (!id.matches(ID)) {
            call.reject("无效的项目编号");
            return;
        }
        String server = getContext().getSharedPreferences("CapacitorStorage", 0).getString("server", "");
        try {
            RunWorker.watch(getContext(), server, id, call.getBoolean("autoReport", false));
            call.resolve();
        } catch (org.json.JSONException e) {
            call.reject(e.getMessage());
        }
    }

    @PluginMethod public void cancel(PluginCall call) {
        RunWorker.forget(getContext());
        call.resolve();
    }
}
