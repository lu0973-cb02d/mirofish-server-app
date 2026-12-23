package io.mirofish.studio;

import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override public void onCreate(Bundle state) {
        registerPlugin(RunAlerts.class);
        registerPlugin(Exporter.class);
        registerPlugin(SystemBars.class);
        super.onCreate(state);
    }
}
