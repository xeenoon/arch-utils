package io.github.archutils.reconnect;

import android.app.Activity;
import android.database.ContentObserver;
import android.graphics.Insets;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.TextView;

public final class MainActivity extends Activity {
    private final ContentObserver observer = new ContentObserver(new Handler(Looper.getMainLooper())) {
        @Override public void onChange(boolean selfChange) {
            render();
        }
    };

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.main);
        findViewById(R.id.root).setOnApplyWindowInsetsListener((view, insets) -> {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return insets;
        });
        findViewById(R.id.toggle).setOnClickListener(view -> {
            ReconnectService.setEnabled(this, !ReconnectService.enabled(this));
            render();
        });
    }

    @Override protected void onResume() {
        super.onResume();
        getContentResolver().registerContentObserver(Settings.Global.getUriFor(
                ReconnectService.WIFI_DEBUG), false, observer);
        ReconnectService.startIfEnabled(this);
        render();
    }

    @Override protected void onPause() {
        getContentResolver().unregisterContentObserver(observer);
        super.onPause();
    }

    private void render() {
        boolean permitted = ReconnectService.granted(this);
        boolean active = ReconnectService.enabled(this);
        TextView state = findViewById(R.id.state);
        TextView debug = findViewById(R.id.debug);
        Button toggle = findViewById(R.id.toggle);
        state.setText(!permitted ? R.string.unavailable : active ? R.string.active : R.string.paused);
        if (!permitted) debug.setText(R.string.missing_grant);
        else if (!ReconnectService.developerOptions(this)) debug.setText(R.string.developer_off);
        else debug.setText(ReconnectService.wirelessEnabled(this) ? R.string.wifi_on : R.string.wifi_off);
        toggle.setEnabled(permitted);
        toggle.setText(active ? R.string.pause : R.string.resume);
    }
}
