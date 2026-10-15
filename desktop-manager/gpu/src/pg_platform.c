#include "popup_gpu.h"

#include <GLES2/gl2.h>
#include <linux/input-event-codes.h>
#include <sys/mman.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* POPUPGPU_DEBUG_INPUT=1 traces pointer events. There is no way to inject a
   wl_pointer axis event from a script on wlroots, so this is how a real
   scroll gets observed. */
static int trace_input(void)
{
    static int enabled = -1;
    if (enabled < 0) enabled = getenv("POPUPGPU_DEBUG_INPUT") ? 1 : 0;
    return enabled;
}

/* Wayland listeners carry the context as their user data. */
#define CTX(d) ((PgContext *)(d))

/* ---- cursor ------------------------------------------------------------ */

/* A Wayland client owns its cursor: without wl_pointer_set_cursor the pointer
   keeps whatever image the previously entered surface set (an I-beam, if you
   came from a terminal). */
static void load_cursor(PgPlatform *p)
{
    if (!p->shm || !p->compositor) return;
    int wanted = (int)(p->scale + 0.999f);   /* buffer scale must be integral */
    if (wanted < 1) wanted = 1;
    if (p->cursor_theme && wanted == p->cursor_scale) return;
    p->cursor_scale = wanted;

    const char *env = getenv("XCURSOR_SIZE");
    int size = (env ? atoi(env) : PG_CURSOR_BASE_SIZE) * p->cursor_scale;
    if (size <= 0) size = PG_CURSOR_BASE_SIZE * p->cursor_scale;

    if (p->cursor_theme) wl_cursor_theme_destroy(p->cursor_theme);
    p->cursor_theme = wl_cursor_theme_load(getenv("XCURSOR_THEME"), size, p->shm);
    p->cursor = NULL;
    if (p->cursor_theme) {
        p->cursor = wl_cursor_theme_get_cursor(p->cursor_theme, "default");
        if (!p->cursor)
            p->cursor = wl_cursor_theme_get_cursor(p->cursor_theme, "left_ptr");
    }
    if (!p->cursor_surface)
        p->cursor_surface = wl_compositor_create_surface(p->compositor);
}

static void apply_cursor(PgPlatform *p, uint32_t serial)
{
    if (!p->pointer) return;
    load_cursor(p);
    if (!p->cursor || !p->cursor_surface || p->cursor->image_count == 0) return;
    struct wl_cursor_image *image = p->cursor->images[0];
    struct wl_buffer *buffer = wl_cursor_image_get_buffer(image);
    if (!buffer) return;
    wl_surface_set_buffer_scale(p->cursor_surface, p->cursor_scale);
    wl_surface_attach(p->cursor_surface, buffer, 0, 0);
    wl_surface_damage_buffer(p->cursor_surface, 0, 0, image->width, image->height);
    wl_surface_commit(p->cursor_surface);
    wl_pointer_set_cursor(p->pointer, serial, p->cursor_surface,
                          image->hotspot_x / p->cursor_scale,
                          image->hotspot_y / p->cursor_scale);
}

/* ---- pointer ----------------------------------------------------------- */

static PgScrollSource scroll_source(const PgPlatform *p)
{
    return (p->axis_source == WL_POINTER_AXIS_SOURCE_FINGER
         || p->axis_source == WL_POINTER_AXIS_SOURCE_CONTINUOUS)
        ? PG_SCROLL_FINGER : PG_SCROLL_WHEEL;
}

static void on_enter(void *data, struct wl_pointer *ptr, uint32_t serial,
                     struct wl_surface *surface, wl_fixed_t x, wl_fixed_t y)
{
    PgContext *ctx = CTX(data);
    ctx->platform.enter_serial = serial;
    apply_cursor(&ctx->platform, serial);
    PgView view = pg_context_view(ctx);
    if (pg_pointer_move(&ctx->input, &view,
                        wl_fixed_to_double(x), wl_fixed_to_double(y)))
        pg_on_damage(ctx);
}

static void on_leave(void *data, struct wl_pointer *ptr, uint32_t serial,
                     struct wl_surface *surface)
{
    PgContext *ctx = CTX(data);
    PgView view = pg_context_view(ctx);
    if (pg_pointer_leave(&ctx->input, &view)) pg_on_damage(ctx);
}

static void on_motion(void *data, struct wl_pointer *ptr, uint32_t time,
                      wl_fixed_t x, wl_fixed_t y)
{
    PgContext *ctx = CTX(data);
    const double lx = wl_fixed_to_double(x), ly = wl_fixed_to_double(y);
    if (trace_input())
        fprintf(stderr, "popupgpu: MOTION (%.1f,%.1f) dragging=%d scroll=%.1f\n",
                lx, ly, ctx->input.dragging, ctx->input.scroll);
    PgView view = pg_context_view(ctx);
    if (pg_pointer_move(&ctx->input, &view, lx, ly)) pg_on_damage(ctx);
}

static void on_button(void *data, struct wl_pointer *ptr, uint32_t serial,
                      uint32_t time, uint32_t button, uint32_t state)
{
    PgContext *ctx = CTX(data);
    if (trace_input())
        fprintf(stderr, "popupgpu: BTN %u state=%u at (%.1f,%.1f) dragging=%d\n",
                button, state, ctx->input.pointer_x, ctx->input.pointer_y,
                ctx->input.dragging);
    if (button != BTN_LEFT) return;
    PgView view = pg_context_view(ctx);
    if (state == WL_POINTER_BUTTON_STATE_PRESSED) {
        if (pg_pointer_down(&ctx->input, &view)) pg_on_damage(ctx);
    } else {
        int clicked = -1;
        if (pg_pointer_up(&ctx->input, &view, &clicked)) pg_on_damage(ctx);
        if (clicked >= 0) pg_on_click(ctx, clicked);
    }
}

static void on_axis(void *data, struct wl_pointer *ptr, uint32_t time,
                    uint32_t axis, wl_fixed_t value)
{
    PgContext *ctx = CTX(data);
    if (trace_input())
        fprintf(stderr, "popupgpu: AXIS axis=%u value=%.2f\n",
                axis, wl_fixed_to_double(value));
    if (axis != WL_POINTER_AXIS_VERTICAL_SCROLL) return;
    pg_pointer_axis(&ctx->input, wl_fixed_to_double(value),
                    scroll_source(&ctx->platform));
}

static void on_frame(void *data, struct wl_pointer *ptr)
{
    PgContext *ctx = CTX(data);
    PgView view = pg_context_view(ctx);
    if (pg_pointer_axis_end(&ctx->input, &view)) pg_on_damage(ctx);
}

/* libwayland calls every listener slot the negotiated version can emit, and
   aborts on a NULL one. wl_seat is bound at v5, which emits axis_source,
   axis_stop and axis_discrete on every scroll -- leaving those NULL crashed
   the client (and popupd with it) the moment a real scroll arrived. Fill the
   whole struct, including slots newer versions would use. */
static void on_axis_source(void *data, struct wl_pointer *ptr, uint32_t source)
{
    PgContext *ctx = CTX(data);
    if (trace_input()) fprintf(stderr, "popupgpu: AXIS_SOURCE %u\n", source);
    ctx->platform.axis_source = source;
}
static void on_axis_stop(void *data, struct wl_pointer *ptr, uint32_t time,
                         uint32_t axis)
{
    PgContext *ctx = CTX(data);
    pg_pointer_axis_stop(&ctx->input, scroll_source(&ctx->platform));
}
static void on_axis_discrete(void *d, struct wl_pointer *p, uint32_t a, int32_t v) {}
static void on_axis_v120(void *d, struct wl_pointer *p, uint32_t a, int32_t v) {}
static void on_axis_dir(void *d, struct wl_pointer *p, uint32_t a, uint32_t dir) {}
static void on_warp(void *d, struct wl_pointer *p, wl_fixed_t x, wl_fixed_t y) {}

static const struct wl_pointer_listener pointer_listener = {
    .enter = on_enter, .leave = on_leave, .motion = on_motion,
    .button = on_button, .axis = on_axis, .frame = on_frame,
    .axis_source = on_axis_source, .axis_stop = on_axis_stop,
    .axis_discrete = on_axis_discrete, .axis_value120 = on_axis_v120,
    .axis_relative_direction = on_axis_dir, .warp = on_warp,
};

/* ---- keyboard ---------------------------------------------------------- */

static void on_keymap(void *data, struct wl_keyboard *kbd, uint32_t format,
                      int32_t fd, uint32_t size)
{
    PgPlatform *p = &CTX(data)->platform;
    if (format != WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1) { close(fd); return; }
    char *map = mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (map == MAP_FAILED) { close(fd); return; }
    if (!p->xkb) p->xkb = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (p->xkb_state) xkb_state_unref(p->xkb_state);
    if (p->keymap) xkb_keymap_unref(p->keymap);
    p->keymap = xkb_keymap_new_from_string(p->xkb, map, XKB_KEYMAP_FORMAT_TEXT_V1,
                                           XKB_KEYMAP_COMPILE_NO_FLAGS);
    p->xkb_state = p->keymap ? xkb_state_new(p->keymap) : NULL;
    munmap(map, size);
    close(fd);
}

static PgKey translate_key(xkb_keysym_t sym)
{
    switch (sym) {
    case XKB_KEY_Escape:    return PG_KEY_ESCAPE;
    case XKB_KEY_Page_Down: return PG_KEY_PAGE_DOWN;
    case XKB_KEY_Page_Up:   return PG_KEY_PAGE_UP;
    case XKB_KEY_Home:      return PG_KEY_HOME;
    case XKB_KEY_End:       return PG_KEY_END;
    default:                return PG_KEY_OTHER;
    }
}

static void on_key(void *data, struct wl_keyboard *kbd, uint32_t serial,
                   uint32_t time, uint32_t key, uint32_t state)
{
    PgContext *ctx = CTX(data);
    if (state != WL_KEYBOARD_KEY_STATE_PRESSED || !ctx->platform.xkb_state) return;
    const xkb_keysym_t sym =
        xkb_state_key_get_one_sym(ctx->platform.xkb_state, key + 8);
    PgView view = pg_context_view(ctx);
    if (pg_key_press(&ctx->input, &view, translate_key(sym))) {
        if (ctx->input.quit_requested) ctx->running = false;
        pg_on_damage(ctx);
    }
}

static void on_modifiers(void *data, struct wl_keyboard *kbd, uint32_t serial,
                         uint32_t depressed, uint32_t latched, uint32_t locked,
                         uint32_t group)
{
    PgPlatform *p = &CTX(data)->platform;
    if (p->xkb_state)
        xkb_state_update_mask(p->xkb_state, depressed, latched, locked, 0, 0, group);
}
static void on_kb_enter(void *d, struct wl_keyboard *k, uint32_t s,
                        struct wl_surface *sf, struct wl_array *keys) {}
static void on_kb_leave(void *d, struct wl_keyboard *k, uint32_t s,
                        struct wl_surface *sf) {}
static void on_repeat(void *d, struct wl_keyboard *k, int32_t rate, int32_t delay) {}

static const struct wl_keyboard_listener keyboard_listener = {
    .keymap = on_keymap, .enter = on_kb_enter, .leave = on_kb_leave,
    .key = on_key, .modifiers = on_modifiers, .repeat_info = on_repeat,
};

static void on_seat_caps(void *data, struct wl_seat *seat, uint32_t caps)
{
    PgContext *ctx = CTX(data);
    PgPlatform *p = &ctx->platform;
    if ((caps & WL_SEAT_CAPABILITY_POINTER) && !p->pointer) {
        p->pointer = wl_seat_get_pointer(seat);
        wl_pointer_add_listener(p->pointer, &pointer_listener, ctx);
    }
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !p->keyboard) {
        p->keyboard = wl_seat_get_keyboard(seat);
        wl_keyboard_add_listener(p->keyboard, &keyboard_listener, ctx);
    }
}
static void on_seat_name(void *d, struct wl_seat *s, const char *n) {}
static const struct wl_seat_listener seat_listener = { on_seat_caps, on_seat_name };

/* ---- surface ----------------------------------------------------------- */

static void on_preferred_scale(void *data, struct wp_fractional_scale_v1 *fs,
                               uint32_t scale_120)
{
    PgContext *ctx = CTX(data);
    ctx->platform.scale = scale_120 / 120.0f;
    ctx->dirty = true;
}
static const struct wp_fractional_scale_v1_listener scale_listener = {
    on_preferred_scale
};

static void on_configure(void *data, struct zwlr_layer_surface_v1 *ls,
                         uint32_t serial, uint32_t w, uint32_t h)
{
    PgContext *ctx = CTX(data);
    zwlr_layer_surface_v1_ack_configure(ls, serial);
    ctx->platform.configured = true;
    ctx->dirty = true;
}
static void on_closed(void *data, struct zwlr_layer_surface_v1 *ls)
{
    CTX(data)->running = false;
}
static const struct zwlr_layer_surface_v1_listener surface_listener = {
    on_configure, on_closed
};

static void on_global(void *data, struct wl_registry *reg, uint32_t id,
                      const char *iface, uint32_t version)
{
    PgContext *ctx = CTX(data);
    PgPlatform *p = &ctx->platform;
    if (!strcmp(iface, "wl_compositor"))
        p->compositor = wl_registry_bind(reg, id, &wl_compositor_interface, 4);
    else if (!strcmp(iface, "zwlr_layer_shell_v1")) {
        /* v4 is the first with ON_DEMAND keyboard interactivity; below that
           the only alternatives are EXCLUSIVE (steals every keystroke) and
           NONE. */
        p->layer_shell_version = version < 4 ? version : 4;
        p->layer_shell = wl_registry_bind(reg, id, &zwlr_layer_shell_v1_interface,
                                          p->layer_shell_version);
    }
    else if (!strcmp(iface, "wp_viewporter"))
        p->viewporter = wl_registry_bind(reg, id, &wp_viewporter_interface, 1);
    else if (!strcmp(iface, "wp_fractional_scale_manager_v1"))
        p->scale_manager = wl_registry_bind(
            reg, id, &wp_fractional_scale_manager_v1_interface, 1);
    else if (!strcmp(iface, "wl_shm"))
        p->shm = wl_registry_bind(reg, id, &wl_shm_interface, 1);
    else if (!strcmp(iface, "wl_seat")) {
        p->seat = wl_registry_bind(reg, id, &wl_seat_interface, 5);
        wl_seat_add_listener(p->seat, &seat_listener, ctx);
    }
}
static void on_global_remove(void *d, struct wl_registry *r, uint32_t n) {}
static const struct wl_registry_listener registry_listener = {
    on_global, on_global_remove
};

/* ---- frame pacing ------------------------------------------------------ */

static void on_frame_done(void *data, struct wl_callback *cb, uint32_t time);
static const struct wl_callback_listener frame_listener = { on_frame_done };

static void on_frame_done(void *data, struct wl_callback *cb, uint32_t time)
{
    PgContext *ctx = CTX(data);
    wl_callback_destroy(cb);
    ctx->frame_pending = false;
    PgView view = pg_context_view(ctx);
    if (pg_fling_step(&ctx->input, &view)) ctx->dirty = true;
    pg_request_frame(ctx);
}

void pg_platform_begin_frame(PgContext *ctx)
{
    struct wl_callback *cb = wl_surface_frame(ctx->platform.surface);
    wl_callback_add_listener(cb, &frame_listener, ctx);
}

void pg_platform_end_frame(PgContext *ctx)
{
    eglSwapBuffers(ctx->platform.egl_display, ctx->platform.egl_surface);
}

void pg_platform_apply_scale(PgContext *ctx)
{
    PgPlatform *p = &ctx->platform;
    p->buffer_w = (int)(ctx->config.width * p->scale + 0.5f);
    p->buffer_h = (int)(ctx->config.height * p->scale + 0.5f);
    wl_egl_window_resize(p->egl_window, p->buffer_w, p->buffer_h, 0, 0);
    if (p->viewport)
        wp_viewport_set_destination(p->viewport, ctx->config.width, ctx->config.height);
    pg_renderer_set_scale(&ctx->renderer, p->scale, p->buffer_w, p->buffer_h);
    if (p->enter_serial) apply_cursor(p, p->enter_serial);
}

void pg_platform_resize(PgContext *ctx)
{
    PgPlatform *p = &ctx->platform;
    zwlr_layer_surface_v1_set_size(p->layer_surface,
                                   ctx->config.width, ctx->config.height);
    wl_surface_commit(p->surface);
    p->buffer_w = (int)(ctx->config.width * p->scale + 0.5f);
    p->buffer_h = (int)(ctx->config.height * p->scale + 0.5f);
    wl_egl_window_resize(p->egl_window, p->buffer_w, p->buffer_h, 0, 0);
    if (p->viewport)
        wp_viewport_set_destination(p->viewport, ctx->config.width, ctx->config.height);
    ctx->renderer.buffer_w = p->buffer_w;
    ctx->renderer.buffer_h = p->buffer_h;
}

/* ---- lifecycle --------------------------------------------------------- */

static bool init_egl(PgContext *ctx)
{
    PgPlatform *p = &ctx->platform;
    p->egl_display = eglGetDisplay((EGLNativeDisplayType)p->display);
    eglInitialize(p->egl_display, NULL, NULL);
    eglBindAPI(EGL_OPENGL_ES_API);

    const EGLint attribs[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_NONE
    };
    EGLConfig config;
    EGLint count = 0;
    if (!eglChooseConfig(p->egl_display, attribs, &config, 1, &count) || count < 1)
        return false;

    const EGLint context_attribs[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    p->egl_context = eglCreateContext(p->egl_display, config, EGL_NO_CONTEXT,
                                      context_attribs);
    p->egl_window = wl_egl_window_create(p->surface, ctx->config.width,
                                         ctx->config.height);
    p->egl_surface = eglCreateWindowSurface(p->egl_display, config,
                                            (EGLNativeWindowType)p->egl_window, NULL);
    eglMakeCurrent(p->egl_display, p->egl_surface, p->egl_surface, p->egl_context);
    eglSwapInterval(p->egl_display, 1);
    return true;
}

int pg_platform_open(PgContext *ctx, const char *namespace, int margin_top)
{
    PgPlatform *p = &ctx->platform;
    p->scale = 1.0f;
    p->cursor_scale = 1;
    p->layer_shell_version = 1;
    p->axis_source = WL_POINTER_AXIS_SOURCE_WHEEL;
    p->egl_display = EGL_NO_DISPLAY;

    p->display = wl_display_connect(NULL);
    if (!p->display) return -1;
    struct wl_registry *registry = wl_display_get_registry(p->display);
    wl_registry_add_listener(registry, &registry_listener, ctx);
    wl_display_roundtrip(p->display);
    if (!p->layer_shell) return -2;

    p->surface = wl_compositor_create_surface(p->compositor);
    p->layer_surface = zwlr_layer_shell_v1_get_layer_surface(
        p->layer_shell, p->surface, NULL,
        ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY, namespace);
    zwlr_layer_surface_v1_add_listener(p->layer_surface, &surface_listener, ctx);
    zwlr_layer_surface_v1_set_size(p->layer_surface,
                                   ctx->config.width, ctx->config.height);
    zwlr_layer_surface_v1_set_anchor(p->layer_surface,
                                     ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP);
    zwlr_layer_surface_v1_set_margin(p->layer_surface, margin_top, 0, 0, 0);
    /* ON_DEMAND: the popup takes keyboard focus only when clicked, so other
       windows stay typable while it is open. EXCLUSIVE would swallow
       everything; NONE would lose Escape. */
    zwlr_layer_surface_v1_set_keyboard_interactivity(p->layer_surface,
        p->layer_shell_version >= 4
            ? ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_ON_DEMAND
            : ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE);

    if (p->scale_manager) {
        struct wp_fractional_scale_v1 *fs =
            wp_fractional_scale_manager_v1_get_fractional_scale(p->scale_manager,
                                                               p->surface);
        wp_fractional_scale_v1_add_listener(fs, &scale_listener, ctx);
    }
    fprintf(stderr, "popupgpu: layer-shell v%u, keyboard=%s, cursor=%s\n",
            p->layer_shell_version,
            p->layer_shell_version >= 4 ? "on-demand" : "none(no v4)",
            p->shm ? "themed" : "NO wl_shm");
    if (p->viewporter)
        p->viewport = wp_viewporter_get_viewport(p->viewporter, p->surface);
    wl_surface_commit(p->surface);
    while (!p->configured) wl_display_dispatch(p->display);

    if (!init_egl(ctx)) return -3;
    if (!pg_renderer_init(&ctx->renderer)) return -4;
    return 0;
}

int pg_platform_fd(const PgPlatform *p)
{
    return wl_display_get_fd(p->display);
}

void pg_platform_flush(const PgPlatform *p)
{
    if (p->display) wl_display_flush(p->display);
}

int pg_platform_dispatch(PgContext *ctx)
{
    PgPlatform *p = &ctx->platform;
    if (wl_display_dispatch(p->display) == -1) {
        const int err = wl_display_get_error(p->display);
        uint32_t id = 0;
        const struct wl_interface *iface = NULL;
        const uint32_t code = wl_display_get_protocol_error(p->display, &iface, &id);
        fprintf(stderr,
                "popupgpu: display error %d (%s); protocol error %u on %s id=%u\n",
                err, strerror(err), code, iface ? iface->name : "?", id);
        return -1;
    }
    pg_request_frame(ctx);
    wl_display_flush(p->display);
    return ctx->running;
}

void pg_platform_destroy(PgPlatform *p)
{
    if (p->egl_display != EGL_NO_DISPLAY) {
        eglMakeCurrent(p->egl_display, EGL_NO_SURFACE, EGL_NO_SURFACE,
                       EGL_NO_CONTEXT);
        if (p->egl_surface) eglDestroySurface(p->egl_display, p->egl_surface);
        if (p->egl_context) eglDestroyContext(p->egl_display, p->egl_context);
        eglTerminate(p->egl_display);
    }
    if (p->egl_window) wl_egl_window_destroy(p->egl_window);

    /* Everything that owns wayland proxies must be torn down while the
       display is still connected. wl_cursor_theme_destroy() marshals destroy
       requests for the wl_buffers it made from the shm pool, so running it
       after wl_display_disconnect() dereferences freed proxies and segfaults
       the whole host process -- which for a popup hosted in popupd means the
       daemon dies mid-close, stranding the tray icon it had just lit. */
    if (p->cursor_theme) wl_cursor_theme_destroy(p->cursor_theme);
    if (p->cursor_surface) wl_surface_destroy(p->cursor_surface);

    if (p->xkb_state) xkb_state_unref(p->xkb_state);
    if (p->keymap) xkb_keymap_unref(p->keymap);
    if (p->xkb) xkb_context_unref(p->xkb);

    if (p->display) wl_display_disconnect(p->display);
    memset(p, 0, sizeof *p);
    p->egl_display = EGL_NO_DISPLAY;
}
