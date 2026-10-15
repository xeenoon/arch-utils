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
    in->pin_slot = -1;
}

float pg_scroll_limit(const PgView *view)
{
    const float span = view->model->slots * view->geom->row_pitch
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
    if (limit <= 0 || view->model->slots <= 0) return false;
    const float track = view->geom->list_height - PG_SBAR_TROUGH_INSET * 2;
    float height = track * view->geom->list_height
                 / (view->model->slots * view->geom->row_pitch);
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

/* The same, for the button sitting to the primary's left. */
static PgButtonBox row_button2(const PgView *view, const PgRow *row,
                               const PgButtonBox *primary, float row_y)
{
    const bool has_label = row->action2[0] != '\0';
    const float label_w = has_label
        ? pg_font_measure(view->fonts, PG_FONT_SMALL, row->action2) : 0;
    return pg_layout_button_secondary(view->config, view->geom, primary,
                                      label_w, has_label, row_y);
}

/* Buttons span the full row height, so the row hit is the y test. */
static bool over_button(const PgInteraction *in, const PgButtonBox *box)
{
    return box->visible && in->pointer_x >= box->x
        && in->pointer_x <= box->x + box->w;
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
    const bool was_button2 = in->hover_button2;

    in->hover_row = -1;
    in->hover_button = in->hover_button2 = false;
    in->hover_bar = in->dragging || over_scrollbar(in, view);

    const float top = view->geom->list_top;
    const float bottom = top + view->geom->list_height;
    /* The scrollbar sits over the rows; while it has the pointer the rows
       must not also light up. */
    if (!in->hover_bar && in->pointer_x >= 0
        && in->pointer_y >= top && in->pointer_y < bottom) {
        const int slot =
            (int)((in->pointer_y - top + in->scroll) / view->geom->row_pitch);
        /* A gap holds no row, so the pointer resting in one hovers nothing
           and lets the list fall back into its proper order. */
        const PgRow *row = pg_model_row(view->model, slot);
        if (row) {
            in->hover_row = slot;
            const float row_y = top + slot * view->geom->row_pitch - in->scroll;
            const PgButtonBox button = row_button(view, row, row_y);
            const PgButtonBox alt = row_button2(view, row, &button, row_y);
            if (!(row->flags & PG_ACTION_OFF)) {
                in->hover_button  = over_button(in, &button);
                in->hover_button2 = over_button(in, &alt);
            }
        }
    }
    /* Whatever is hovered is what is pinned; nothing hovered pins nothing,
       and the next arrangement puts the list back in the caller's order. */
    const PgRow *hovered = pg_model_row(view->model, in->hover_row);
    in->pin_id = hovered ? hovered->id : 0;
    in->pin_slot = hovered ? in->hover_row : -1;

    return in->hover_row != was_row || in->hover_button != was_button
        || in->hover_button2 != was_button2 || in->hover_bar != was_bar;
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

bool pg_hover_refresh(PgInteraction *in, const PgView *view)
{
    return hit_test(in, view);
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
    in->press_row = (in->hover_row >= 0 && (in->hover_button || in->hover_button2))
                  ? in->hover_row : -1;
    /* Remembered from the press: releasing over the other button of the same
       row must not fire the action you did not press. */
    in->press_alt = in->hover_button2;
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
    const PgRow *pressed = pg_model_row(view->model, in->press_row);
    const bool on_pressed_button = in->press_alt ? in->hover_button2
                                                 : in->hover_button;
    if (pressed && in->press_row == in->hover_row && on_pressed_button) {
        in->clicks++;
        *clicked_id = in->press_alt ? pressed->alt_id : pressed->id;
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
