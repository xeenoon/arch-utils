/* wlkeyboard: inject key combos through zwp_virtual_keyboard_manager_v1.
 *
 * The keyboard counterpart to wlpointer. wtype generates a minimal one-key
 * keymap per invocation, which sway does not reliably apply for
 * non-character keysyms (BackSpace, Tab, arrows, Return all get dropped).
 * wlkeyboard instead uploads one full XKB keymap (default us layout, like
 * wayvnc does) and presses real evdev keycodes, with proper modifier state,
 * so every key a physical keyboard could produce works — and a whole
 * sequence of combos shares one virtual keyboard, so focused widgets keep
 * their selection state between keystrokes.
 *
 * usage: wlkeyboard [-d DELAY_MS] [-H HOLD_MS] [--text STRING | COMBO]...
 *   COMBO    e.g. Return, BackSpace, ctrl+a, ctrl+shift+t, alt+F4, super+1
 *   --text   type an ASCII string key-by-key (use wtype for non-ASCII)
 * arguments are processed in order, so `ctrl+a --text new` replaces a
 * selection without the keyboard disappearing in between.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <sys/mman.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include "virtual-keyboard-unstable-v1-client-protocol.h"

static struct wl_seat *seat;
static struct zwp_virtual_keyboard_manager_v1 *manager;

static struct wl_display *display;
static struct zwp_virtual_keyboard_v1 *kbd;
static struct xkb_keymap *keymap;
static xkb_mod_mask_t mask_shift, mask_ctrl, mask_alt, mask_logo;
static int delay_ms = 15, hold_ms = 15;

static void registry_global(void *data, struct wl_registry *reg,
                            uint32_t name, const char *iface, uint32_t ver) {
    (void)data; (void)ver;
    if (!strcmp(iface, wl_seat_interface.name))
        seat = wl_registry_bind(reg, name, &wl_seat_interface, 1);
    else if (!strcmp(iface, zwp_virtual_keyboard_manager_v1_interface.name))
        manager = wl_registry_bind(
            reg, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
}

static void registry_remove(void *d, struct wl_registry *r, uint32_t n) {
    (void)d; (void)r; (void)n;
}

static const struct wl_registry_listener registry_listener = {
    registry_global, registry_remove,
};

static uint32_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void msleep(int ms) {
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

/* find the keycode (and whether it needs shift) producing this keysym,
 * preferring unshifted positions */
static int find_key(xkb_keysym_t sym, xkb_keycode_t *out_kc, int *out_shift) {
    for (int level = 0; level <= 1; level++) {
        xkb_keycode_t min = xkb_keymap_min_keycode(keymap);
        xkb_keycode_t max = xkb_keymap_max_keycode(keymap);
        for (xkb_keycode_t kc = min; kc <= max; kc++) {
            const xkb_keysym_t *syms;
            int n = xkb_keymap_key_get_syms_by_level(keymap, kc, 0, level,
                                                     &syms);
            for (int i = 0; i < n; i++) {
                if (syms[i] == sym) {
                    *out_kc = kc;
                    *out_shift = level;
                    return 1;
                }
            }
        }
    }
    return 0;
}

static void press(xkb_keycode_t kc, xkb_mod_mask_t mods) {
    if (mods)
        zwp_virtual_keyboard_v1_modifiers(kbd, mods, 0, 0, 0);
    zwp_virtual_keyboard_v1_key(kbd, now_ms(), kc - 8,
                                WL_KEYBOARD_KEY_STATE_PRESSED);
    wl_display_flush(display);
    msleep(hold_ms);
    zwp_virtual_keyboard_v1_key(kbd, now_ms(), kc - 8,
                                WL_KEYBOARD_KEY_STATE_RELEASED);
    if (mods)
        zwp_virtual_keyboard_v1_modifiers(kbd, 0, 0, 0, 0);
    wl_display_flush(display);
    msleep(delay_ms);
}

static const struct { const char *alias, *name; } aliases[] = {
    {"enter", "Return"}, {"esc", "Escape"}, {"del", "Delete"},
    {"ins", "Insert"}, {"pgup", "Prior"}, {"pgdn", "Next"},
    {"pageup", "Prior"}, {"pagedown", "Next"}, {"backspace", "BackSpace"},
    {"spacebar", "space"}, {NULL, NULL},
};

static xkb_keysym_t parse_keysym(const char *name) {
    for (int i = 0; aliases[i].alias; i++)
        if (!strcasecmp(name, aliases[i].alias))
            name = aliases[i].name;
    xkb_keysym_t sym = xkb_keysym_from_name(name, XKB_KEYSYM_CASE_INSENSITIVE);
    if (sym == XKB_KEY_NoSymbol && strlen(name) == 1)
        sym = xkb_utf32_to_keysym((unsigned char)name[0]);
    return sym;
}

static int send_combo(const char *combo) {
    char buf[128];
    if (strlen(combo) >= sizeof(buf)) return 0;
    strcpy(buf, combo);
    xkb_mod_mask_t mods = 0;
    char *part = buf, *plus;
    while ((plus = strchr(part, '+')) && plus[1]) {
        *plus = 0;
        if (!strcasecmp(part, "ctrl") || !strcasecmp(part, "control"))
            mods |= mask_ctrl;
        else if (!strcasecmp(part, "shift"))
            mods |= mask_shift;
        else if (!strcasecmp(part, "alt") || !strcasecmp(part, "meta"))
            mods |= mask_alt;
        else if (!strcasecmp(part, "super") || !strcasecmp(part, "logo")
                 || !strcasecmp(part, "win") || !strcasecmp(part, "mod4"))
            mods |= mask_logo;
        else {
            fprintf(stderr, "wlkeyboard: unknown modifier '%s'\n", part);
            return 0;
        }
        part = plus + 1;
    }
    xkb_keysym_t sym = parse_keysym(part);
    xkb_keycode_t kc;
    int shift;
    if (sym == XKB_KEY_NoSymbol || !find_key(sym, &kc, &shift)) {
        fprintf(stderr, "wlkeyboard: no key for '%s' in keymap\n", part);
        return 0;
    }
    press(kc, mods | (shift ? mask_shift : 0));
    return 1;
}

static int send_text(const char *text) {
    for (const char *p = text; *p; p++) {
        if ((unsigned char)*p > 0x7f) {
            fprintf(stderr, "wlkeyboard: --text is ASCII-only "
                            "(use wtype for '%c...')\n", *p);
            return 0;
        }
        xkb_keysym_t sym = xkb_utf32_to_keysym((unsigned char)*p);
        xkb_keycode_t kc;
        int shift;
        if (sym == XKB_KEY_NoSymbol || !find_key(sym, &kc, &shift)) {
            fprintf(stderr, "wlkeyboard: no key for character 0x%02x\n", *p);
            return 0;
        }
        press(kc, shift ? mask_shift : 0);
    }
    return 1;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr,
            "usage: wlkeyboard [-d DELAY_MS] [-H HOLD_MS] "
            "[--text STRING | COMBO]...\n"
            "  COMBO like: Return BackSpace Tab Left ctrl+a ctrl+shift+t\n");
        return 2;
    }
    display = wl_display_connect(NULL);
    if (!display) {
        fprintf(stderr, "wlkeyboard: cannot connect to wayland display\n");
        return 1;
    }
    struct wl_registry *reg = wl_display_get_registry(display);
    wl_registry_add_listener(reg, &registry_listener, NULL);
    wl_display_roundtrip(display);
    if (!seat || !manager) {
        fprintf(stderr, "wlkeyboard: compositor lacks "
                        "zwp_virtual_keyboard_manager_v1 or wl_seat\n");
        return 1;
    }
    kbd = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(manager,
                                                                  seat);

    struct xkb_context *ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    struct xkb_rule_names names = {
        .rules = "evdev", .model = "pc105",
        .layout = getenv("WLKEYBOARD_LAYOUT") ? getenv("WLKEYBOARD_LAYOUT")
                                              : "us",
    };
    keymap = xkb_keymap_new_from_names(ctx, &names,
                                       XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!keymap) {
        fprintf(stderr, "wlkeyboard: failed to compile keymap\n");
        return 1;
    }
    char *kmstr = xkb_keymap_get_as_string(keymap,
                                           XKB_KEYMAP_FORMAT_TEXT_V1);
    size_t kmsize = strlen(kmstr) + 1;
    int fd = memfd_create("wlkeyboard-keymap", 0);
    if (fd < 0 || write(fd, kmstr, kmsize) != (ssize_t)kmsize) {
        fprintf(stderr, "wlkeyboard: keymap upload failed\n");
        return 1;
    }
    zwp_virtual_keyboard_v1_keymap(kbd, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1,
                                   fd, kmsize);
    /* make sure the compositor has applied the keymap before any key */
    wl_display_roundtrip(display);

    mask_shift = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_SHIFT);
    mask_ctrl = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_CTRL);
    mask_alt = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_ALT);
    mask_logo = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_LOGO);

    int ok = 1;
    for (int i = 1; i < argc && ok; i++) {
        if (!strcmp(argv[i], "-d") && i + 1 < argc)
            delay_ms = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-H") && i + 1 < argc)
            hold_ms = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--text") && i + 1 < argc)
            ok = send_text(argv[++i]);
        else
            ok = send_combo(argv[i]);
    }

    zwp_virtual_keyboard_v1_destroy(kbd);
    wl_display_roundtrip(display);
    wl_display_disconnect(display);
    return ok ? 0 : 1;
}
