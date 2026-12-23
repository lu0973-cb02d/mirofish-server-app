package io.mirofish.studio;

import android.graphics.Color;
import android.view.View;
import androidx.activity.EdgeToEdge;
import androidx.activity.SystemBarStyle;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsCompat.Type;
import com.getcapacitor.*;
import com.getcapacitor.annotation.*;

/** 页面铺满整块屏幕。状态栏和导航栏的图标跟着 App 的深浅色走，它们占掉的高度由页面留出来。 */
@CapacitorPlugin(name="SystemBars")
public class SystemBars extends Plugin {
    /** 安卓 8 以前导航栏的图标只有白色，浅色页面上要垫一层深色才看得清。 */
    private static final int BEHIND_WHITE_ICONS = Color.argb(128, 27, 27, 27);
    private Insets covered = Insets.NONE;

    @Override public void load() {
        // 安卓 15 起系统一律铺满，旧版本也照做，页面只有一种排法。
        // 网页自己只知道刘海，不知道状态栏、导航栏和键盘。
        EdgeToEdge.enable(getActivity());
        ViewCompat.setOnApplyWindowInsetsListener((View) getBridge().getWebView().getParent(), (frame, insets) -> {
            Insets bars = insets.getInsets(Type.systemBars() | Type.displayCutout());
            int keyboard = insets.getInsets(Type.ime()).bottom;
            frame.setPadding(bars.left, 0, bars.right, keyboard);
            covered = Insets.of(0, bars.top, 0, keyboard > 0 ? 0 : bars.bottom);
            notifyListeners("change", covered());
            return WindowInsetsCompat.CONSUMED;
        });
    }

    private JSObject covered() {
        float density = getContext().getResources().getDisplayMetrics().density;
        return new JSObject().put("top", Math.ceil(covered.top / density)).put("bottom", Math.ceil(covered.bottom / density));
    }

    @PluginMethod public void paint(PluginCall call) {
        SystemBarStyle style = Boolean.TRUE.equals(call.getBoolean("dark"))
            ? SystemBarStyle.dark(Color.TRANSPARENT) : SystemBarStyle.light(Color.TRANSPARENT, BEHIND_WHITE_ICONS);
        getActivity().runOnUiThread(() -> {
            EdgeToEdge.enable(getActivity(), style, style);
            call.resolve(covered());
        });
    }
}
