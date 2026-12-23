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

/** 页面铺满整块屏幕。状态栏和导航栏的图标跟着页面的深浅色走，它们占掉的高度由页面留出来。 */
@CapacitorPlugin(name="SystemBars")
public class SystemBars extends Plugin {
    private static final SystemBarStyle ON_DARK = SystemBarStyle.dark(Color.TRANSPARENT);
    /** 安卓 8 以前导航栏的图标只有白色，浅色页面上要垫一层深色才看得清。 */
    private static final SystemBarStyle ON_LIGHT = SystemBarStyle.light(Color.TRANSPARENT, Color.argb(128, 27, 27, 27));
    private View frame;
    private Insets covered = Insets.NONE;

    @Override public void load() {
        // 安卓 15 起系统一律铺满，旧版本也照做，页面只有一种排法。
        // 网页自己只知道刘海，不知道状态栏、导航栏和键盘。
        EdgeToEdge.enable(getActivity(), ON_LIGHT, ON_LIGHT);
        frame = (View) getBridge().getWebView().getParent();
        ViewCompat.setOnApplyWindowInsetsListener(frame, (view, insets) -> {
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
        SystemBarStyle style = Boolean.TRUE.equals(call.getBoolean("dark")) ? ON_DARK : ON_LIGHT;
        int background = Color.parseColor(call.getString("background"));
        getActivity().runOnUiThread(() -> {
            EdgeToEdge.enable(getActivity(), style, style);
            frame.setBackgroundColor(background);   // 横屏时导航栏和刘海旁边的空边、键盘弹出收起时露出的地方
            call.resolve(covered());
        });
    }
}
