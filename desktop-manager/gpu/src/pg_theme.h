/* Catppuccin Mocha palette and the fixed dimensions of the popup shell.
 *
 * Values that differ per popup (widths, row heights, radii) live in
 * PgLayoutConfig instead; everything here is shared by every popup and is
 * transcribed from the GTK stylesheets so the two render identically.
 */
#ifndef PG_THEME_H
#define PG_THEME_H

typedef struct { float r, g, b, a; } PgColor;

#define PG_RGB(hex) { ((hex) >> 16 & 0xff) / 255.0f, \
                      ((hex) >>  8 & 0xff) / 255.0f, \
                      ((hex)       & 0xff) / 255.0f, 1.0f }

typedef struct {
    PgColor shell;        /* surface0, the popup body                  */
    PgColor border;       /* surface2, the shell contour and rules     */
    PgColor row;          /* base, a list row                          */
    PgColor row_hover;
    PgColor header;       /* blue, the column headings                 */
    PgColor title;        /* text                                      */
    PgColor subtitle;     /* overlay1                                  */
    PgColor accent;       /* green, "connected"                        */
    PgColor value_busy;   /* yellow                                    */
    PgColor value_hot;    /* red                                       */
    PgColor meta;         /* subtext0                                  */
    PgColor button;       /* surface1                                  */
    PgColor button_alt;
    PgColor button_hover; /* red, the destructive hover                */
    PgColor button_text;
    PgColor button_text_hover;
    PgColor trough;
    PgColor slider;
} PgTheme;

static const PgTheme PG_THEME_MOCHA = {
    .shell             = PG_RGB(0x313244),
    .border            = PG_RGB(0x585b70),
    .row               = PG_RGB(0x1e1e2e),
    .row_hover         = PG_RGB(0x27273b),
    .header            = PG_RGB(0x89b4fa),
    .title             = PG_RGB(0xcdd6f4),
    .subtitle          = PG_RGB(0x7f849c),
    .accent            = PG_RGB(0xa6e3a1),
    .value_busy        = PG_RGB(0xf9e2af),
    .value_hot         = PG_RGB(0xf38ba8),
    .meta              = PG_RGB(0xa6adc8),
    .button            = PG_RGB(0x45475a),
    .button_alt        = PG_RGB(0x45475a),
    .button_hover      = PG_RGB(0xf38ba8),
    .button_text       = PG_RGB(0xf38ba8),
    .button_text_hover = PG_RGB(0x181825),
    .trough            = PG_RGB(0x1e1e2e),
    .slider            = PG_RGB(0x45475a),
};

/* popup_theme.py: the shell contour starts on the bar rule's centreline. */
#define PG_JOIN_MASK        8
#define PG_SHELL_TOP        (PG_JOIN_MASK + 0.5f)
#define PG_SHELL_BOTTOM     10.0f
/* processes_popup.py content box: margins 18/10 with 16 at the sides. */
#define PG_CONTENT_TOP      (10 + PG_JOIN_MASK)
#define PG_CONTENT_BOTTOM   10
#define PG_CONTENT_SPACING  4
/* .proc-header's 1px border-bottom grows the header past its size request,
   so the list starts one pixel lower than the nominal box model suggests. */
#define PG_HEADER_BORDER    1
/* Measured against the GTK popup: the scrollbar column takes 18px. */
#define PG_SBAR_TOTAL_W     18
#define PG_SBAR_TROUGH_INSET 3
#define PG_SBAR_MIN_THUMB   36
#define PG_ROW_PAD_L        8
#define PG_ROW_PAD_R        6
#define PG_BOX_SPACING      8

#endif /* PG_THEME_H */
