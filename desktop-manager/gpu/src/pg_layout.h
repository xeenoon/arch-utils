/* Box-model arithmetic, ported from the GTK popups' widget packing.
 *
 * Pure: no Wayland, no GL, no global state. pg_layout_compute() turns the
 * caller's configuration into every coordinate the renderer and the hit
 * tester need, so the two can never disagree about where a button is.
 */
#ifndef PG_LAYOUT_H
#define PG_LAYOUT_H

#include <stdbool.h>

typedef struct {
    int   width, height;
    int   row_height, row_gap;
    int   header_height;
    bool  show_header;
    int   value_width, meta_width, action_width;   /* 0 omits the column */
    int   side_margin;
    float shell_radius;
    float row_radius, button_radius, button_height;
    bool  button_auto;         /* size the button to its label, like GTK */
    int   button_pad;
} PgLayoutConfig;

typedef struct {
    float row_pitch;
    float content_w;
    float list_top, list_height;
    float row_w, row_info_w;
    float value_right, meta_right, action_x;       /* row-relative */
    float header_value_right, header_meta_right;   /* content-relative */
    float scrollbar_left, scrollbar_right;
} PgGeometry;

/* Where a row's action button sits. GTK sizes a button to its label plus
   padding; processes instead gives every row the same fixed column. The
   caller measures the label, so this stays free of font state and both the
   renderer and the hit tester derive the box the same way. */
typedef struct {
    bool  visible;
    float x, y, w, h;
} PgButtonBox;

PgButtonBox pg_layout_button(const PgLayoutConfig *cfg, const PgGeometry *geom,
                             float label_width, bool has_label, float row_y);

/* The secondary button, packed immediately left of the primary with the same
   spacing GTK puts between two buttons in a box. Auto-sized buttons only:
   the fixed action column is one button wide by definition, so a popup using
   it gets an invisible box back rather than two buttons in one slot. */
PgButtonBox pg_layout_button_secondary(const PgLayoutConfig *cfg,
                                       const PgGeometry *geom,
                                       const PgButtonBox *primary,
                                       float label_width, bool has_label,
                                       float row_y);

PgLayoutConfig pg_layout_defaults(void);
PgGeometry     pg_layout_compute(const PgLayoutConfig *cfg);

#endif /* PG_LAYOUT_H */
