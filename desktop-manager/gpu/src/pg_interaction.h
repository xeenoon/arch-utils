/* Scrolling, hover and hit-testing: the popup's behaviour, expressed over
 * generic events.
 *
 * Deliberately free of Wayland — the platform layer translates wl_pointer
 * and wl_keyboard into these calls — so the whole interaction model can be
 * exercised without a compositor. That is what the pg_test_* hooks drive.
 */
#ifndef PG_INTERACTION_H
#define PG_INTERACTION_H

#include <stdbool.h>
#include "pg_font.h"
#include "pg_layout.h"
#include "pg_model.h"

/* Touchpads report small smooth deltas; wheels report notches. Only the
   touchpad gets the gain, or wheel clicks would overshoot. */
#define PG_TRACKPAD_SCROLL_GAIN 1.5f

typedef enum { PG_SCROLL_WHEEL, PG_SCROLL_FINGER } PgScrollSource;
typedef enum {
    PG_KEY_OTHER, PG_KEY_ESCAPE, PG_KEY_PAGE_UP, PG_KEY_PAGE_DOWN,
    PG_KEY_HOME, PG_KEY_END,
} PgKey;

typedef struct {
    double pointer_x, pointer_y;      /* logical; negative means outside */
    int    hover_row, press_row;      /* display slots, not row indices */
    /* The row under the pointer, held at its slot until the pointer leaves
       it: a list that re-sorts under the cursor otherwise slides the row you
       were reading — and the button you were about to press — out from under
       you. pin_slot of -1 means nothing is held. */
    int    pin_id, pin_slot;
    /* The two action buttons are tracked apart: which one lights up, and
       which one a press is committed to, decide which id a click reports. */
    bool   hover_button, hover_button2;
    bool   press_alt;                 /* the press landed on the secondary */
    bool   hover_bar, dragging;
    float  drag_grab_dy;              /* grab point inside the thumb */

    float  scroll;                    /* clamped to what currently fits */
    /* What the user last asked for, kept apart from the clamped view: a list
       that briefly shrinks (a bluetooth scan dropping a device) would
       otherwise clamp scroll to 0 and lose the position for good. */
    float  scroll_want;
    float  velocity;
    double axis_accum;

    int    clicks, keys_seen;
    bool   quit_requested;
} PgInteraction;

/* Everything the behaviour needs to know about the world, gathered once so
   the interaction layer never reaches for globals. */
typedef struct {
    const PgLayoutConfig *config;
    const PgGeometry     *geom;
    const PgModel        *model;
    const PgFontAtlas    *fonts;
} PgView;

void  pg_interaction_reset(PgInteraction *in);

float pg_scroll_limit(const PgView *view);
/* The single place the view moves: clamps for display, remembers intent. */
void  pg_scroll_set(PgInteraction *in, const PgView *view, float value);
/* Re-derive the view from intent, after the list or the surface resized. */
void  pg_scroll_reclamp(PgInteraction *in, const PgView *view);

/* Thumb height is independent of position; false means nothing to scroll. */
bool  pg_scrollbar_thumb(const PgInteraction *in, const PgView *view,
                         float *thumb_y, float *thumb_h);
/* Returns true when something visible changed and a frame is needed. */
bool  pg_pointer_move(PgInteraction *in, const PgView *view, double x, double y);
/* Re-test what is under a stationary pointer, after the rows themselves
   moved: a refresh, or a re-lay that filled the slot the pointer sits in. */
bool  pg_hover_refresh(PgInteraction *in, const PgView *view);
bool  pg_pointer_leave(PgInteraction *in, const PgView *view);
bool  pg_pointer_down(PgInteraction *in, const PgView *view);
/* On release, *clicked_id receives the row id when a button was activated. */
bool  pg_pointer_up(PgInteraction *in, const PgView *view, int *clicked_id);
void  pg_pointer_axis(PgInteraction *in, double delta, PgScrollSource source);
bool  pg_pointer_axis_end(PgInteraction *in, const PgView *view);
void  pg_pointer_axis_stop(PgInteraction *in, PgScrollSource source);
bool  pg_key_press(PgInteraction *in, const PgView *view, PgKey key);
/* One step of the kinetic fling; false once it has come to rest. */
bool  pg_fling_step(PgInteraction *in, const PgView *view);

#endif /* PG_INTERACTION_H */
