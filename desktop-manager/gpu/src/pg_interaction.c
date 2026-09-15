#include "pg_interaction.h"
#include "pg_theme.h"

#include <math.h>
#include <string.h>

#define FLING_FEED       6.0
#define FLING_MAX        6000.0f
#define FLING_FRICTION   0.93f
#define FLING_REST       2.0f
#define FLING_HZ         120.0f

void pg_interaction_reset(PgInteraction *in)
{
    memset(in, 0, sizeof *in);
    in->pointer_x = in->pointer_y = -1;
    in->hover_row = in->press_row = -1;
}

float pg_scroll_limit(const PgView *view)
{
    const float span = view->model->count * view->geom->row_pitch
                     - view->config->row_gap - view->geom->list_height;
    return span > 0 ? span : 0;
}

void pg_scroll_set(PgInteraction *in, const PgView *view, float value)
{
    const float limit = pg_scroll_limit(view);
    in->scroll_want = value < 0 ? 0 : value;
    in->scroll = in->scroll_want > limit ? limit : in->scroll_want;
}

void pg_scroll_reclamp(PgInteraction *in, const PgView *view)
{
    pg_scroll_set(in, view, in->scroll_want);
}

bool pg_scrollbar_thumb(const PgInteraction *in, const PgView *view,
                        float *thumb_y, float *thumb_h)
{
    const float limit = pg_scroll_limit(view);
    if (limit <= 0 || view->model->count <= 0) return false;
    const float track = view->geom->list_height - PG_SBAR_TROUGH_INSET * 2;
    float height = track * view->geom->list_height
                 / (view->model->count * view->geom->row_pitch);
    if (height < PG_SBAR_MIN_THUMB) height = PG_SBAR_MIN_THUMB;
    if (height > track) height = track;
    *thumb_h = height;
    *thumb_y = view->geom->list_top + PG_SBAR_TROUGH_INSET
             + (track - height) * (in->scroll / limit);
    return true;
}

/* Measure this row's label and ask layout where the button lands. */
static PgButtonBox row_button(const PgView *view, const PgRow *row, float row_y)
{
    const bool has_label = row->action[0] != '\0';
    const float label_w = has_label
        ? pg_font_measure(view->fonts, PG_FONT_SMALL, row->action) : 0;
    return pg_layout_button(view->config, view->geom, label_w, has_label, row_y);
}

static bool over_scrollbar(const PgInteraction *in, const PgView *view)
{
    float thumb_y, thumb_h;
    if (!pg_scrollbar_thumb(in, view, &thumb_y, &thumb_h)) return false;
    return in->pointer_x >= view->geom->scrollbar_left
        && in->pointer_x <= view->geom->scrollbar_right
        && in->pointer_y >= view->geom->list_top
        && in->pointer_y <  view->geom->list_top + view->geom->list_height;
}

/* Map a grabbed pointer position back onto the scroll range. */
static void scroll_from_pointer(PgInteraction *in, const PgView *view)
{
    float thumb_y, thumb_h;
    if (!pg_scrollbar_thumb(in, view, &thumb_y, &thumb_h)) return;
    const float track = view->geom->list_height
                      - PG_SBAR_TROUGH_INSET * 2 - thumb_h;
    const float limit = pg_scroll_limit(view);
    pg_scroll_set(in, view, track > 0
        ? (float)(in->pointer_y - in->drag_grab_dy - view->geom->list_top
                  - PG_SBAR_TROUGH_INSET) / track * limit
        : 0);
}

static bool hit_test(PgInteraction *in, const PgView *view)
{
    const int was_row = in->hover_row;
    const bool was_button = in->hover_button, was_bar = in->hover_bar;

    in->hover_row = -1;
    in->hover_button = false;
    in->hover_bar = in->dragging || over_scrollbar(in, view);

    const float top = view->geom->list_top;
    const float bottom = top + view->geom->list_height;
    /* The scrollbar sits over the rows; while it has the pointer the rows
       must not also light up. */
    if (!in->hover_bar && in->pointer_x >= 0
        && in->pointer_y >= top && in->pointer_y < bottom) {
        const int index =
            (int)((in->pointer_y - top + in->scroll) / view->geom->row_pitch);
        if (index >= 0 && index < view->model->count) {
            in->hover_row = index;
            const PgRow *row = &view->model->rows[index];
            const float row_y = top + index * view->geom->row_pitch - in->scroll;
            const PgButtonBox button = row_button(view, row, row_y);
            if (button.visible && !(row->flags & PG_ACTION_OFF))
                in->hover_button = in->pointer_x >= button.x
                                && in->pointer_x <= button.x + button.w;
        }
    }
    return in->hover_row != was_row || in->hover_button != was_button
        || in->hover_bar != was_bar;
}

bool pg_pointer_move(PgInteraction *in, const PgView *view, double x, double y)
{
    in->pointer_x = x;
    in->pointer_y = y;
    bool changed = false;
    /* The implicit pointer grab keeps motion coming while the button is held,
       so a drag survives the pointer leaving the thumb (or the surface). */
    if (in->dragging) {
        scroll_from_pointer(in, view);
        changed = true;
    }
    return hit_test(in, view) || changed;
}

bool pg_pointer_leave(PgInteraction *in, const PgView *view)
{
    in->pointer_x = in->pointer_y = -1;
    return hit_test(in, view);
}

bool pg_pointer_down(PgInteraction *in, const PgView *view)
{
    in->velocity = 0;                 /* touching the list stops a fling */
    if (over_scrollbar(in, view)) {
        float thumb_y, thumb_h;
        pg_scrollbar_thumb(in, view, &thumb_y, &thumb_h);
        if (in->pointer_y >= thumb_y && in->pointer_y < thumb_y + thumb_h) {
            in->drag_grab_dy = (float)(in->pointer_y - thumb_y);
        } else {
            in->drag_grab_dy = thumb_h / 2.0f;   /* trough: centre and go */
            scroll_from_pointer(in, view);
        }
        in->dragging = true;
        in->press_row = -1;
        hit_test(in, view);
        return true;
    }
    in->press_row = (in->hover_row >= 0 && in->hover_button) ? in->hover_row : -1;
    return true;
}

bool pg_pointer_up(PgInteraction *in, const PgView *view, int *clicked_id)
{
    *clicked_id = -1;
    if (in->dragging) {
        in->dragging = false;
        in->press_row = -1;
        hit_test(in, view);
        return true;
    }
    if (in->press_row >= 0 && in->press_row == in->hover_row && in->hover_button) {
        in->clicks++;
        *clicked_id = view->model->rows[in->press_row].id;
    }
    in->press_row = -1;
    return true;
}

void pg_pointer_axis(PgInteraction *in, double delta, PgScrollSource source)
{
    if (source == PG_SCROLL_FINGER) delta *= PG_TRACKPAD_SCROLL_GAIN;
    in->axis_accum += delta;
    in->velocity += delta * FLING_FEED;          /* feed the fling */
    if (in->velocity >  FLING_MAX) in->velocity =  FLING_MAX;
    if (in->velocity < -FLING_MAX) in->velocity = -FLING_MAX;
}

bool pg_pointer_axis_end(PgInteraction *in, const PgView *view)
{
    if (in->axis_accum == 0) return false;
    const float before = in->scroll;
    pg_scroll_set(in, view, in->scroll + (float)in->axis_accum);
    if (in->scroll == before) in->velocity = 0;  /* hit an end */
    in->axis_accum = 0;
    hit_test(in, view);
    return true;
}

void pg_pointer_axis_stop(PgInteraction *in, PgScrollSource source)
{
    /* A wheel stops dead; lifting a finger hands off to the kinetic fling. */
    if (source == PG_SCROLL_WHEEL) in->velocity = 0;
}

bool pg_key_press(PgInteraction *in, const PgView *view, PgKey key)
{
    switch (key) {
    case PG_KEY_ESCAPE:    in->quit_requested = true; break;
    case PG_KEY_PAGE_DOWN: pg_scroll_set(in, view, in->scroll + view->geom->list_height);
                           in->velocity = 0; break;
    case PG_KEY_PAGE_UP:   pg_scroll_set(in, view, in->scroll - view->geom->list_height);
                           in->velocity = 0; break;
    case PG_KEY_HOME:      pg_scroll_set(in, view, 0); in->velocity = 0; break;
    case PG_KEY_END:       pg_scroll_set(in, view, pg_scroll_limit(view));
                           in->velocity = 0; break;
    default:               return false;
    }
    in->keys_seen++;
    hit_test(in, view);
    return true;
}

bool pg_fling_step(PgInteraction *in, const PgView *view)
{
    if (fabsf(in->velocity) <= FLING_REST) {
        in->velocity = 0;
        return false;
    }
    const float before = in->scroll;
    pg_scroll_set(in, view, in->scroll + in->velocity / FLING_HZ);
    in->velocity *= FLING_FRICTION;
    if (in->scroll == before) in->velocity = 0;  /* ran into an end */
    hit_test(in, view);
    return true;
}
