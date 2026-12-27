package io.github.archutils.reconnect;

import android.Manifest;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;

public final class ReconnectService extends Service {
    static final String WIFI_DEBUG = "adb_wifi_enabled";
    private static final String CHANNEL = "reconnect";
    private static final String TAG = "DesktopReconnect";
    private static final long SETTLE_MS = 3000;

    static boolean granted(Context context) {
        return context.checkSelfPermission(Manifest.permission.WRITE_SECURE_SETTINGS)
                == PackageManager.PERMISSION_GRANTED;
    }

    static boolean developerOptions(Context context) {
        return Settings.Global.getInt(context.getContentResolver(),
                Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) == 1;
    }

    static boolean wirelessEnabled(Context context) {
        return Settings.Global.getInt(context.getContentResolver(), WIFI_DEBUG, 0) == 1;
    }

    private static SharedPreferences preferences(Context context) {
        return context.getSharedPreferences("reconnect", MODE_PRIVATE);
    }

    static boolean enabled(Context context) {
        return preferences(context).getBoolean("enabled", true);
    }

    static void setEnabled(Context context, boolean enable) {
        preferences(context).edit().putBoolean("enabled", enable).apply();
        if (enable) startIfEnabled(context);
        else context.stopService(new Intent(context, ReconnectService.class));
    }

    static void startIfEnabled(Context context) {
        if (enabled(context) && granted(context)) {
            context.startForegroundService(new Intent(context, ReconnectService.class));
        }
    }

    private final ConnectionGate<Network> gate = new ConnectionGate<>();
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable check = this::requestIfNeeded;
    private final ConnectivityManager.NetworkCallback wifi = new ConnectivityManager.NetworkCallback() {
        @Override public void onAvailable(Network network) {
            if (gate.arrived(network)) {
                // Let Android finish the old connection and update its own debug state.
                main.removeCallbacks(check);
                main.postDelayed(check, SETTLE_MS);
            }
        }

        @Override public void onLost(Network network) {
            gate.lost(network);
        }
    };

    private final BroadcastReceiver unlocked = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (!main.hasCallbacks(check)) requestIfNeeded();
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel(CHANNEL,
                getString(R.string.channel), NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        startForeground(1, new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_link)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(getString(R.string.monitoring))
                .setContentIntent(open)
                .setOngoing(true)
                .build());
        registerReceiver(unlocked, new IntentFilter(Intent.ACTION_USER_PRESENT), RECEIVER_NOT_EXPORTED);
        NetworkRequest request = new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build();
        getSystemService(ConnectivityManager.class).registerNetworkCallback(request, wifi, main);
    }

    private void requestIfNeeded() {
        boolean locked = getSystemService(KeyguardManager.class).isDeviceLocked();
        boolean permitted = enabled(this) && granted(this) && developerOptions(this);
        if (!gate.shouldRequest(locked, permitted, wirelessEnabled(this))) return;
        // The system checks trust and displays its own approval dialog on new networks.
        try {
            if (!Settings.Global.putInt(getContentResolver(), WIFI_DEBUG, 1)) {
                Log.w(TAG, "Wireless debugging request declined by Android");
            }
        } catch (SecurityException denied) {
            Log.w(TAG, "Android blocked the wireless debugging request");
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (!enabled(this) || !granted(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        return START_STICKY;
    }

    @Override public void onDestroy() {
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(wifi);
        unregisterReceiver(unlocked);
        main.removeCallbacksAndMessages(null);
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
