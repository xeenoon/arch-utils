package io.ccw100.sandbox.cockpit;

import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Typeface;
import android.text.InputType;
import android.util.AttributeSet;
import android.view.KeyEvent;
import android.view.inputmethod.BaseInputConnection;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;

import com.termux.terminal.TerminalEmulator;
import com.termux.terminal.TerminalOutput;
import com.termux.view.TerminalRenderer;

import java.nio.charset.StandardCharsets;
import java.util.function.Consumer;

/** A stream-backed Termux VT surface. Unlike TerminalSession, it does not spawn a local process. */
public final class TerminalSurface extends android.view.View {
    private final TerminalRenderer renderer;
    private final TerminalOutput terminalOutput;
    private TerminalEmulator emulator;
    private Consumer<byte[]> outbound = ignored -> {};
    private boolean ctrlPending;
    private int columns = 80;
    private int rows = 24;

    public TerminalSurface(Context context, AttributeSet attributes) {
        super(context, attributes);
        setFocusable(true);
        setFocusableInTouchMode(true);
        setBackgroundColor(Color.rgb(4, 10, 9));
        setContentDescription("SSH terminal");
        renderer = new TerminalRenderer(dp(14), Typeface.create("monospace", Typeface.NORMAL));
        terminalOutput = new TerminalOutput() {
            @Override public void write(byte[] data, int offset, int count) {
                byte[] copy = new byte[count];
                System.arraycopy(data, offset, copy, 0, count);
                outbound.accept(copy);
            }
            @Override public void titleChanged(String oldTitle, String newTitle) {}
            @Override public void onCopyTextToClipboard(String text) {
                ClipboardManager manager = (ClipboardManager) getContext().getSystemService(Context.CLIPBOARD_SERVICE);
                manager.setPrimaryClip(ClipData.newPlainText("terminal", text));
            }
            @Override public void onPasteTextFromClipboard() { pasteClipboard(); }
            @Override public void onBell() { performHapticFeedback(3); }
            @Override public void onColorsChanged() { postInvalidateOnAnimation(); }
        };
    }

    public void setOutbound(Consumer<byte[]> outbound) { this.outbound = outbound; }
    public int getTerminalColumns() { return columns; }
    public int getTerminalRows() { return rows; }

    public void resetTerminal() {
        emulator = new TerminalEmulator(terminalOutput, columns, rows, 4000, new NoopTerminalClient());
        invalidate();
    }

    public void append(byte[] bytes, int length) {
        if (emulator == null) resetTerminal();
        emulator.append(bytes, length);
        postInvalidateOnAnimation();
    }

    public void send(String text) {
        if (ctrlPending && text.length() == 1) {
            char value = Character.toUpperCase(text.charAt(0));
            outbound.accept(new byte[] {(byte) (value & 0x1f)});
            ctrlPending = false;
        } else {
            outbound.accept(text.getBytes(StandardCharsets.UTF_8));
        }
    }

    public void armCtrl() { ctrlPending = true; }

    public void pasteClipboard() {
        ClipboardManager manager = (ClipboardManager) getContext().getSystemService(Context.CLIPBOARD_SERVICE);
        if (!manager.hasPrimaryClip()) return;
        CharSequence text = manager.getPrimaryClip().getItemAt(0).coerceToText(getContext());
        if (emulator != null) emulator.paste(text.toString());
    }

    @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
        columns = Math.max(20, (int) (width / renderer.getFontWidth()));
        rows = Math.max(4, (int) (height / renderer.getFontLineSpacing()));
        if (emulator == null) resetTerminal(); else emulator.resize(columns, rows);
    }

    @Override protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        if (emulator != null) renderer.render(emulator, canvas, 0, -1, -1, -1, -1);
    }

    @Override public boolean onCheckIsTextEditor() { return true; }

    @Override public InputConnection onCreateInputConnection(EditorInfo info) {
        info.inputType = InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS;
        info.imeOptions = EditorInfo.IME_FLAG_NO_EXTRACT_UI | EditorInfo.IME_ACTION_NONE;
        return new BaseInputConnection(this, false) {
            @Override public boolean commitText(CharSequence text, int newCursorPosition) {
                send(text.toString());
                return true;
            }
            @Override public boolean deleteSurroundingText(int beforeLength, int afterLength) {
                send("\u007f");
                return true;
            }
            @Override public boolean sendKeyEvent(KeyEvent event) {
                if (event.getAction() == KeyEvent.ACTION_DOWN) return handleKey(event.getKeyCode());
                return true;
            }
        };
    }

    @Override public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (handleKey(keyCode)) return true;
        if (keyCode == KeyEvent.KEYCODE_DPAD_UP) send("\u001b[A");
        else if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN) send("\u001b[B");
        else if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) send("\u001b[D");
        else if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT) send("\u001b[C");
        else {
            int codePoint = event.getUnicodeChar();
            if (codePoint == 0) return super.onKeyDown(keyCode, event);
            send(new String(Character.toChars(codePoint)));
        }
        return true;
    }

    @Override public boolean onKeyUp(int keyCode, KeyEvent event) { return true; }

    private boolean handleKey(int keyCode) {
        if (keyCode == KeyEvent.KEYCODE_ENTER) send("\r");
        else if (keyCode == KeyEvent.KEYCODE_DEL) send("\u007f");
        else return false;
        return true;
    }

    private int dp(int value) { return (int) (value * getResources().getDisplayMetrics().density + .5f); }
}
