/* Coordinator and public API. See popup_gpu.h for the layering.
 *
 * The API is a singleton because popupd hosts one GPU popup at a time and
 * the Python binding addresses it by module-level functions; the state it
 * wraps is a single PgContext, so nothing here reaches for a loose global.
 */
#include "popup_gpu.h"

#include <stdio.h>
#include <string.h>

static PgContext pg;

/* ---- internals --------------------------------------------------------- */

PgView pg_context_view(const PgContext *ctx)
{
    PgView view = {
        .config = &ctx->config,
        .geom   = &ctx->geom,
        .model  = &ctx->model,
        .fonts  = &ctx->renderer.fonts,
    };
    return view;
}

void pg_layout_rebuild(PgContext *ctx)
{
    ctx->geom = pg_layout_compute(&ctx->config);
    PgView view = pg_context_view(ctx);
    /* Re-derive the view from the user's intent rather than clamping the
       current value: a list that shrinks and grows back restores the
       position instead of being stuck at the top. */
    pg_scroll_reclamp(&ctx->input, &view);
}

/* Re-lay the rows around whatever the pointer is on, and keep the two in
   agreement.

   Re-laying can change what sits under a stationary pointer — the slot it
   rests in may be a gap the pin it just left was holding open — so the hover
   is re-tested afterwards. One extra pass always settles it: the second
   arrangement puts the pinned row at the very slot the pointer is over, so
   the third would find the same row again. */
void pg_settle_rows(PgContext *ctx)
{
    PgView view = pg_context_view(ctx);
    for (int pass = 0; pass < 2; pass++) {
        pg_model_arrange(&ctx->model, ctx->input.pin_id, ctx->input.pin_slot);
        if (!pg_hover_refresh(&ctx->input, &view)) break;
    }
}

void pg_on_damage(PgContext *ctx)
{
    pg_settle_rows(ctx);
    ctx->dirty = true;
}

void pg_on_click(PgContext *ctx, int row_id)
{
    if (ctx->click_cb) {
        ctx->click_cb(row_id, ctx->click_user);
        return;
    }
    /* No callback: drop the row, so the library is usable on its own. */
    for (int i = 0; i < ctx->model.count; i++)
        if (ctx->model.rows[i].id == row_id) {
            for (int j = i; j < ctx->model.count - 1; j++)
                ctx->model.rows[j] = ctx->model.rows[j + 1];
            ctx->model.count--;
            pg_settle_rows(ctx);      /* the pinned row may be the one gone */
            break;
        }
}

static PgScene scene_for(PgContext *ctx)
{
    PgScene scene = {
        .config = &ctx->config,
        .geom   = &ctx->geom,
        .model  = &ctx->model,
        .theme  = ctx->theme,
        .header_title = ctx->header_title,
        .header_value = ctx->header_value,
        .header_meta  = ctx->header_meta,
        .scroll       = ctx->input.scroll,
        .hover_row    = ctx->input.hover_row,
        .press_row    = ctx->input.press_row,
        .hover_button = ctx->input.hover_button,
        .hover_button2 = ctx->input.hover_button2,
        .hover_bar    = ctx->input.hover_bar,
        .dragging     = ctx->input.dragging,
    };
    PgView view = pg_context_view(ctx);
    scene.has_thumb = pg_scrollbar_thumb(&ctx->input, &view,
                                         &scene.thumb_y, &scene.thumb_h);
    return scene;
}

void pg_request_frame(PgContext *ctx)
{
    /* No frame is submitted while one is already in flight, nor while the
       output is asleep - the compositor simply stops sending frame callbacks
       then, and rendering correctly idles until it wakes. */
    if (!ctx->platform.configured || !ctx->dirty || ctx->frame_pending) return;

    if (ctx->platform.scale != ctx->renderer.scale) pg_platform_apply_scale(ctx);

    pg_platform_begin_frame(ctx);
    const PgScene scene = scene_for(ctx);
    pg_renderer_draw(&ctx->renderer, &scene);
    ctx->frames++;
    ctx->dirty = false;
    ctx->frame_pending = true;
    pg_platform_end_frame(ctx);
}

/* ---- public API -------------------------------------------------------- */

int pg_open(const char *ns, int margin_top)
{
    const int rc = pg_platform_open(&pg, ns, margin_top);
    if (rc != 0) return rc;
    pg_layout_rebuild(&pg);
    pg_platform_apply_scale(&pg);
    pg.dirty = true;
    pg_request_frame(&pg);
    pg_platform_flush(&pg.platform);
    return 0;
}

/* Tear down completely: popupd opens and closes popups repeatedly, so the
   context must return to its initial state or the next pg_open() inherits a
   half-built surface. */
void pg_close(void)
{
    pg_renderer_destroy(&pg.renderer);
    pg_platform_destroy(&pg.platform);

    const PgLayoutConfig config = pg.config;   /* survives, like the fonts */
    pg = (PgContext){0};
    pg.config = config;
    pg.theme = &PG_THEME_MOCHA;
    pg.running = true;
    pg.dirty = true;
    pg_interaction_reset(&pg.input);
    pg_layout_rebuild(&pg);
}

int  pg_fd(void)      { return pg_platform_fd(&pg.platform); }
int  pg_running(void) { return pg.running; }
int  pg_dispatch(void) { return pg_platform_dispatch(&pg); }
long pg_frames(void)  { return pg.frames; }
int  pg_clicks(void)  { return pg.input.clicks; }

void pg_set_click_cb(void (*cb)(int, void *), void *user)
{
    pg.click_cb = cb;
    pg.click_user = user;
}

void pg_clear_rows(void) { pg.model.count = pg.model.slots = 0; }

/* action2/alt_id come last: a row with one button passes "" and 0. */
void pg_add_row(const char *title, const char *subtitle, const char *value,
                const char *meta, const char *action, int id, unsigned flags,
                const char *action2, int alt_id)
{
    if (pg.model.count >= PG_MAX_ROWS) return;
    PgRow *row = &pg.model.rows[pg.model.count++];
    snprintf(row->title,    sizeof row->title,    "%s", title    ? title    : "");
    snprintf(row->subtitle, sizeof row->subtitle, "%s", subtitle ? subtitle : "");
    snprintf(row->value,    sizeof row->value,    "%s", value    ? value    : "");
    snprintf(row->meta,     sizeof row->meta,     "%s", meta     ? meta     : "");
    snprintf(row->action,   sizeof row->action,   "%s", action   ? action   : "");
    snprintf(row->action2,  sizeof row->action2,  "%s", action2  ? action2  : "");
    row->id = id;
    row->alt_id = alt_id;
    row->flags = flags;
}

void pg_commit_rows(void)
{
    /* Before the layout: the scroll span counts display slots, and a pin
       holding one open past the end of a shrunken list adds to them. */
    pg_settle_rows(&pg);
    pg_layout_rebuild(&pg);
    pg.dirty = true;
    pg_request_frame(&pg);
    pg_platform_flush(&pg.platform);
}

/* Call before pg_open(). A zero-width column is omitted entirely. */
void pg_set_layout(int w, int h, int row_h, int row_gap,
                   int col_value, int col_meta, int col_action, int show_header)
{
    pg.config.width = w;
    pg.config.height = h;
    pg.config.row_height = row_h;
    pg.config.row_gap = row_gap;
    pg.config.value_width = col_value;
    pg.config.meta_width = col_meta;
    pg.config.action_width = col_action;
    pg.config.show_header = show_header != 0;
    pg_layout_rebuild(&pg);
}

/* Style knobs that differ between popups. Call before pg_open(). */
void pg_set_style(int side_margin, float shell_radius, float row_radius,
                  float btn_radius, float btn_h, int btn_auto, int btn_pad)
{
    pg.config.side_margin = side_margin;
    pg.config.shell_radius = shell_radius;
    pg.config.row_radius = row_radius;
    pg.config.button_radius = btn_radius;
    pg.config.button_height = btn_h;
    pg.config.button_auto = btn_auto != 0;
    pg.config.button_pad = btn_pad;
    pg_layout_rebuild(&pg);
}

void pg_set_font(int slot, const char *pattern, int px, int weight)
{
    pg_font_set(&pg.renderer.fonts, slot, pattern, px, weight);
}

void pg_add_icon(uint32_t codepoint)
{
    pg_font_add_icon(&pg.renderer.fonts, codepoint);
}

void pg_set_header(const char *a, const char *b, const char *c)
{
    snprintf(pg.header_title, sizeof pg.header_title, "%s", a ? a : "");
    snprintf(pg.header_value, sizeof pg.header_value, "%s", b ? b : "");
    snprintf(pg.header_meta,  sizeof pg.header_meta,  "%s", c ? c : "");
}

/* Grow or shrink the surface after open: these popups start at one row and
   resize as results arrive. */
void pg_resize(int height)
{
    if (height == pg.config.height || height <= 0) return;
    pg.config.height = height;
    pg_platform_resize(&pg);
    pg_layout_rebuild(&pg);          /* list_height changed */
    pg.dirty = true;
    pg_request_frame(&pg);
    pg_platform_flush(&pg.platform);
}

/* ---- test and benchmark hooks ------------------------------------------ */

/* Neither a scroll axis event nor an ordered drag can be injected from a
   script on wlroots, so the interaction layer is driven directly. These go
   through the same calls the platform layer makes, and render the same way
   pg_dispatch() does. */
static void after_synthetic_event(void)
{
    pg_request_frame(&pg);
    pg_platform_flush(&pg.platform);
}

void pg_test_motion(double x, double y)
{
    PgView view = pg_context_view(&pg);
    /* pg_on_damage, not a bare dirty flag: it is what re-lays the rows
       around the pointer, so a test drives exactly what wl_pointer does. */
    if (pg_pointer_move(&pg.input, &view, x, y)) pg_on_damage(&pg);
    after_synthetic_event();
}

void pg_test_button(int pressed)
{
    PgView view = pg_context_view(&pg);
    if (pressed) {
        if (pg_pointer_down(&pg.input, &view)) pg_on_damage(&pg);
    } else {
        int clicked = -1;
        if (pg_pointer_up(&pg.input, &view, &clicked)) pg_on_damage(&pg);
        if (clicked >= 0) pg_on_click(&pg, clicked);
    }
    after_synthetic_event();
}

float pg_test_scroll(void)   { return pg.input.scroll; }
int   pg_test_hover_row(void) { return pg.input.hover_row; }

/* Which of a row's buttons the pointer is on: 0 neither, 1 the row's own
   action, 2 the one to its left. */
int pg_test_hover_button(void)
{
    return pg.input.hover_button2 ? 2 : pg.input.hover_button ? 1 : 0;
}
int   pg_test_slots(void)     { return pg.model.slots; }

/* The row id shown in a display slot, or -1 for a gap. Lets a test read the
   order off the surface the way the renderer draws it. */
int pg_test_slot_id(int slot)
{
    const PgRow *row = pg_model_row(&pg.model, slot);
    return row ? row->id : -1;
}

int   pg_test_dragging(void) { return pg.input.dragging; }

/* Drives the scroll the way the GTK harness drives its adjustment, so
   before/after are measured through the same path. */
void pg_scroll_by(float delta)
{
    PgView view = pg_context_view(&pg);
    pg_scroll_set(&pg.input, &view, pg.input.scroll + delta);
    pg_on_damage(&pg);              /* the rows moved under the pointer */
    after_synthetic_event();
}

float pg_scroll_max(void)
{
    PgView view = pg_context_view(&pg);
    return pg_scroll_limit(&view);
}

/* Geometry is derived from the GTK box model and moves when the styling
   changes, so tests read it from here rather than restating constants. */
void pg_geom(float *list_top, float *list_h, float *sbar_cx, float *row_x)
{
    if (list_top) *list_top = pg.geom.list_top;
    if (list_h)   *list_h   = pg.geom.list_height;
    if (sbar_cx)  *sbar_cx  = (pg.geom.scrollbar_left + pg.geom.scrollbar_right) / 2.0f;
    if (row_x)    *row_x    = pg.config.side_margin + PG_ROW_PAD_L;
}

/* The context needs sane defaults before the first pg_set_* call. */
__attribute__((constructor))
static void pg_static_init(void)
{
    pg.config = pg_layout_defaults();
    pg.theme = &PG_THEME_MOCHA;
    pg.running = true;
    pg.dirty = true;
    pg_interaction_reset(&pg.input);
    pg_font_defaults(&pg.renderer.fonts);
    pg_layout_rebuild(&pg);
}
