/* Wayland, EGL and input devices: the ugly outer shell.
 *
 * Translates compositor events into calls on the interaction layer; it owns
 * no popup behaviour of its own.
 */
#ifndef PG_PLATFORM_H
#define PG_PLATFORM_H

#include <stdbool.h>
#include <stdint.h>

#include <wayland-client.h>
#include <wayland-egl.h>
#include <wayland-cursor.h>
#include <EGL/egl.h>
#include <xkbcommon/xkbcommon.h>

#include "layer.h"
#include "frac.h"
#include "vp.h"

#define PG_CURSOR_BASE_SIZE 24

typedef struct {
    struct wl_display    *display;
    struct wl_compositor *compositor;
    struct wl_surface    *surface;
    struct wl_shm        *shm;
    struct wl_seat       *seat;
    struct wl_pointer    *pointer;
    struct wl_keyboard   *keyboard;

    struct zwlr_layer_shell_v1   *layer_shell;
    struct zwlr_layer_surface_v1 *layer_surface;
    uint32_t layer_shell_version;

    struct wp_viewporter *viewporter;
    struct wp_viewport   *viewport;
    struct wp_fractional_scale_manager_v1 *scale_manager;

    struct wl_egl_window *egl_window;
    EGLDisplay egl_display;
    EGLSurface egl_surface;
    EGLContext egl_context;

    struct wl_cursor_theme *cursor_theme;
    struct wl_cursor       *cursor;
    struct wl_surface      *cursor_surface;
    int      cursor_scale;
    uint32_t enter_serial;

    struct xkb_context *xkb;
    struct xkb_keymap  *keymap;
    struct xkb_state   *xkb_state;

    uint32_t axis_source;
    float    scale;             /* device px per logical px */
    int      buffer_w, buffer_h;
    bool     configured;
} PgPlatform;

struct PgContext;

/* Connects, creates the layer surface and brings up EGL. Returns 0, or
   -1 with no display, -2 with no layer-shell. */
int  pg_platform_open(struct PgContext *ctx, const char *namespace, int margin_top);
void pg_platform_destroy(PgPlatform *p);
int  pg_platform_fd(const PgPlatform *p);
/* One round of event handling; returns the running flag, or -1 on error. */
int  pg_platform_dispatch(struct PgContext *ctx);
void pg_platform_flush(const PgPlatform *p);
/* Resizes the surface and its buffer to the config's current height. */
void pg_platform_resize(struct PgContext *ctx);
/* Applies the compositor's preferred scale: buffer size and glyph atlas. */
void pg_platform_apply_scale(struct PgContext *ctx);
void pg_platform_begin_frame(struct PgContext *ctx);
void pg_platform_end_frame(struct PgContext *ctx);

#endif /* PG_PLATFORM_H */
