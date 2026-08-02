package io.ccw100.sandbox.cockpit;

import android.app.Activity;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.TextView;

import net.schmizz.sshj.SSHClient;
import net.schmizz.sshj.DefaultConfig;
import net.schmizz.sshj.connection.channel.direct.Session;
import net.schmizz.sshj.connection.channel.direct.PTYMode;
import net.schmizz.sshj.transport.verification.PromiscuousVerifier;

import net.schmizz.sshj.transport.kex.ECDHNistP;

import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.Security;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.bouncycastle.jce.provider.BouncyCastleProvider;

public final class MainActivity extends Activity {
    private static final int INK = Color.rgb(229, 244, 237);
    private static final int MUTED = Color.rgb(126, 153, 143);
    private static final int MINT = Color.rgb(115, 242, 180);
    private static final int PANEL = Color.rgb(12, 27, 23);
    private final ExecutorService io = Executors.newCachedThreadPool();
    private TerminalSurface terminal;
    private TextView connectionState;
    private TextView endpoint;
    private LinearLayout setupPanel;
    private EditText hostField;
    private EditText portField;
    private EditText userField;
    private SSHClient client;
    private Session session;
    private OutputStream shellInput;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(7, 16, 14));
        getWindow().setNavigationBarColor(Color.rgb(7, 16, 14));
        setContentView(buildScreen());
        terminal.resetTerminal();
        appendStatus("\u001b[38;2;115;242;180mSANDBOX COCKPIT\u001b[0m\r\nSSH + Termux VT ready. Configure the local relay above.\r\n");
    }

    private View buildScreen() {
        LinearLayout root = column();
        root.setBackgroundColor(Color.rgb(7, 16, 14));
        root.setPadding(dp(14), dp(12), dp(14), dp(10));

        LinearLayout header = row();
        TextView mark = label("▰", 27, MINT, Typeface.BOLD);
        TextView title = label("  SANDBOX\n  COCKPIT", 16, INK, Typeface.BOLD);
        header.addView(mark);
        header.addView(title, new LinearLayout.LayoutParams(0, dp(58), 1));
        connectionState = pill("●  OFFLINE", Color.rgb(249, 115, 106));
        header.addView(connectionState);
        root.addView(header);

        endpoint = label("LOCAL RELAY  ·  127.0.0.1:8022", 12, MUTED, Typeface.BOLD);
        endpoint.setPadding(dp(2), dp(4), 0, dp(10));
        root.addView(endpoint);

        setupPanel = row();
        setupPanel.setPadding(dp(8), dp(7), dp(8), dp(7));
        setupPanel.setBackgroundColor(PANEL);
        hostField = field("127.0.0.1", InputType.TYPE_CLASS_TEXT, 120);
        portField = field("8022", InputType.TYPE_CLASS_NUMBER, 65);
        userField = field("sandbox", InputType.TYPE_CLASS_TEXT, 90);
        setupPanel.addView(hostField);
        setupPanel.addView(portField);
        setupPanel.addView(userField);
        Button connect = action("CONNECT", MINT, Color.rgb(4, 20, 14));
        connect.setContentDescription("Connect SSH");
        connect.setOnClickListener(ignored -> connect());
        setupPanel.addView(connect, new LinearLayout.LayoutParams(0, dp(44), 1));
        root.addView(setupPanel);

        terminal = new TerminalSurface(this, null);
        terminal.setOnClickListener(ignored -> {
            terminal.requestFocus();
            ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).showSoftInput(terminal, InputMethodManager.SHOW_IMPLICIT);
        });
        terminal.setOutbound(this::writeShell);
        LinearLayout.LayoutParams terminalParams = new LinearLayout.LayoutParams(-1, 0, 1);
        terminalParams.setMargins(0, dp(10), 0, dp(8));
        root.addView(terminal, terminalParams);

        HorizontalScrollView scroller = new HorizontalScrollView(this);
        scroller.setHorizontalScrollBarEnabled(false);
        LinearLayout keys = row();
        addKey(keys, "ESC", "\u001b");
        addKey(keys, "CTRL", null);
        addKey(keys, "TAB", "\t");
        addKey(keys, "↑", "\u001b[A");
        addKey(keys, "↓", "\u001b[B");
        addKey(keys, "←", "\u001b[D");
        addKey(keys, "→", "\u001b[C");
        addKey(keys, "$", "$");
        addKey(keys, "0", "0");
        addKey(keys, "^", "^");
        addKey(keys, "W", "w");
        addKey(keys, "B", "b");
        addKey(keys, "DD", "dd");
        addKey(keys, "CIW", "ciw");
        scroller.addView(keys);
        root.addView(scroller, new LinearLayout.LayoutParams(-1, dp(48)));

        LinearLayout footer = row();
        footer.setGravity(Gravity.CENTER_VERTICAL);
        TextView hint = label("TAP TERMINAL TO TYPE", 11, MUTED, Typeface.BOLD);
        footer.addView(hint, new LinearLayout.LayoutParams(0, dp(44), 1));
        Button paste = action("CLIPBOARD  ↧", PANEL, MINT);
        paste.setContentDescription("Paste clipboard");
        paste.setOnClickListener(ignored -> terminal.pasteClipboard());
        footer.addView(paste);
        root.addView(footer);
        return root;
    }

    private void connect() {
        if (client != null && client.isConnected()) { disconnect("DISCONNECTED"); return; }
        String host = hostField.getText().toString().trim();
        int port = Integer.parseInt(portField.getText().toString());
        String user = userField.getText().toString().trim();
        File identity = new File(getFilesDir(), "id_ed25519");
        if (!identity.isFile()) {
            setState("●  KEY NEEDED", Color.rgb(255, 191, 105));
            appendStatus("\r\n\u001b[38;2;255;191;105mNo identity installed.\u001b[0m\r\nFor local development: adb push a key to /data/local/tmp/id_ed25519, then adb shell run-as io.ccw100.sandbox.cockpit cp /data/local/tmp/id_ed25519 files/id_ed25519\r\n");
            return;
        }
        setState("●  CONNECTING", Color.rgb(255, 191, 105));
        endpoint.setText("LOCAL RELAY  ·  " + host + ":" + port);
        io.execute(() -> openSsh(host, port, user, identity));
    }

    private void openSsh(String host, int port, String user, File identity) {
        try {
            // Android ships a cut-down provider under the same "BC" name. SSHJ
            // explicitly selects BC, so install SSHJ's complete bundled version.
            Security.removeProvider(BouncyCastleProvider.PROVIDER_NAME);
            Security.insertProviderAt(new BouncyCastleProvider(), 1);
            DefaultConfig config = new DefaultConfig();
            // Android's legacy BC provider advertises X25519 without implementing it.
            // Prefer the NIST P-256 exchange implemented by Android and OpenSSH.
            config.setKeyExchangeFactories(java.util.Collections.singletonList(
                new ECDHNistP.Factory256()));
            client = new SSHClient(config);
            client.addHostKeyVerifier(new PromiscuousVerifier()); // Loopback-only dev bridge; production pins the host key.
            client.setConnectTimeout(8000);
            client.setTimeout(0);
            client.connect(host, port);
            client.authPublickey(user, identity.getAbsolutePath());
            session = client.startSession();
            session.allocatePTY("xterm-256color", terminal.getTerminalColumns(), terminal.getTerminalRows(), 0, 0,
                java.util.Collections.<PTYMode, Integer>emptyMap());
            Session.Shell shell = session.startShell();
            shellInput = shell.getOutputStream();
            runOnUiThread(() -> {
                setState("●  LIVE", MINT);
                setupPanel.setVisibility(View.GONE);
                terminal.resetTerminal();
            });
            InputStream output = shell.getInputStream();
            byte[] buffer = new byte[8192];
            int count;
            while ((count = output.read(buffer)) != -1) {
                byte[] copy = java.util.Arrays.copyOf(buffer, count);
                runOnUiThread(() -> terminal.append(copy, copy.length));
            }
            disconnect("SESSION ENDED");
        } catch (Exception error) {
            appendStatus("\r\n\u001b[31mSSH failed: " + error.getMessage() + "\u001b[0m\r\n");
            disconnect("RETRY");
        }
    }

    private void writeShell(byte[] bytes) {
        io.execute(() -> {
            try {
                if (shellInput != null) { shellInput.write(bytes); shellInput.flush(); }
            } catch (Exception error) { disconnect("WRITE LOST"); }
        });
    }

    private void disconnect(String reason) {
        try { if (session != null) session.close(); } catch (Exception ignored) {}
        try { if (client != null) client.disconnect(); } catch (Exception ignored) {}
        client = null; session = null; shellInput = null;
        runOnUiThread(() -> { setState("●  " + reason, Color.rgb(249, 115, 106)); setupPanel.setVisibility(View.VISIBLE); });
    }

    private void appendStatus(String text) {
        byte[] bytes = text.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        runOnUiThread(() -> terminal.append(bytes, bytes.length));
    }

    private void setState(String value, int color) { connectionState.setText(value); connectionState.setTextColor(color); }

    private void addKey(LinearLayout keys, String title, String sequence) {
        Button key = action(title, PANEL, INK);
        key.setContentDescription(title + " key");
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(dp(title.length() > 2 ? 61 : 48), dp(42));
        params.setMargins(0, 0, dp(7), 0);
        key.setOnClickListener(ignored -> { if (sequence == null) terminal.armCtrl(); else terminal.send(sequence); });
        keys.addView(key, params);
    }

    private EditText field(String text, int inputType, int width) {
        EditText field = new EditText(this);
        field.setText(text); field.setTextColor(INK); field.setTextSize(12); field.setSingleLine(true);
        field.setInputType(inputType); field.setSelectAllOnFocus(true); field.setGravity(Gravity.CENTER);
        field.setBackgroundTintList(ColorStateList.valueOf(Color.rgb(54, 77, 68)));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(dp(width), dp(44));
        params.setMargins(0, 0, dp(7), 0); field.setLayoutParams(params);
        return field;
    }

    private Button action(String text, int background, int foreground) {
        Button button = new Button(this); button.setText(text); button.setTextSize(11); button.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        button.setTextColor(foreground); button.setBackgroundTintList(ColorStateList.valueOf(background)); button.setAllCaps(false);
        button.setPadding(dp(10), 0, dp(10), 0); return button;
    }

    private TextView pill(String text, int color) {
        TextView view = label(text, 11, color, Typeface.BOLD); view.setGravity(Gravity.CENTER);
        view.setBackgroundColor(PANEL); view.setPadding(dp(12), 0, dp(12), 0);
        view.setLayoutParams(new LinearLayout.LayoutParams(-2, dp(34))); return view;
    }

    private TextView label(String text, int size, int color, int style) {
        TextView label = new TextView(this); label.setText(text); label.setTextSize(size); label.setTextColor(color);
        label.setTypeface(Typeface.create("sans", style)); label.setGravity(Gravity.CENTER_VERTICAL); return label;
    }

    private LinearLayout row() { LinearLayout layout = new LinearLayout(this); layout.setOrientation(LinearLayout.HORIZONTAL); layout.setGravity(Gravity.CENTER_VERTICAL); return layout; }
    private LinearLayout column() { LinearLayout layout = new LinearLayout(this); layout.setOrientation(LinearLayout.VERTICAL); return layout; }
    private int dp(int value) { return (int) (value * getResources().getDisplayMetrics().density + .5f); }

    @Override protected void onDestroy() { disconnect("CLOSED"); io.shutdownNow(); super.onDestroy(); }
}
