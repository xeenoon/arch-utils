#include "pg_layout.h"
#include "pg_theme.h"

PgLayoutConfig pg_layout_defaults(void)
{
    PgLayoutConfig cfg = {
        .width = 500, .height = 408,
        .row_height = 30, .row_gap = 2,
        .header_height = 24, .show_header = true,
        .value_width = 66, .meta_width = 84, .action_width = 56,
        .side_margin = 16,
        .shell_radius = 10.0f,
        .row_radius = 7.0f, .button_radius = 5.0f, .button_height = 22.0f,
        .button_auto = false, .button_pad = 8,
    };
    return cfg;
}

/* A zero-width column is absent entirely, and costs no spacing either. */
static int gap_for(int column_width)
{
    return column_width > 0 ? PG_BOX_SPACING : 0;
}

PgGeometry pg_layout_compute(const PgLayoutConfig *cfg)
{
    PgGeometry g = {0};
    const int columns =
        cfg->value_width + cfg->meta_width + cfg->action_width
        + gap_for(cfg->value_width) + gap_for(cfg->meta_width)
        + gap_for(cfg->action_width);

    g.row_pitch = (float)(cfg->row_height + cfg->row_gap);
    g.content_w = (float)(cfg->width - cfg->side_margin * 2);

    const float header_block = cfg->show_header
        ? (float)(cfg->header_height + PG_HEADER_BORDER + PG_CONTENT_SPACING)
        : 0.0f;
    g.list_top    = PG_CONTENT_TOP + header_block;
    g.list_height = (float)cfg->height - g.list_top - PG_CONTENT_BOTTOM;

    /* Rows sit inside the scroller, so they stop short of the scrollbar. */
    g.row_w = g.content_w - PG_SBAR_TOTAL_W;
    const float row_inner = g.row_w - PG_ROW_PAD_L - PG_ROW_PAD_R;
    /* The info column takes the slack, exactly as the expanding GtkBox child
       does; every other column is a fixed width. */
    g.row_info_w = row_inner - columns;

    g.value_right = PG_ROW_PAD_L + g.row_info_w
                  + gap_for(cfg->value_width) + cfg->value_width;
    g.meta_right  = g.value_right + gap_for(cfg->meta_width) + cfg->meta_width;
    g.action_x    = g.meta_right + gap_for(cfg->action_width);

    /* The header is not inside the scroller, so it spans the full content
       width and its columns sit slightly right of the rows'. */
    const float header_inner = g.content_w - PG_ROW_PAD_L - PG_ROW_PAD_R;
    const float header_name  = header_inner - columns;
    g.header_value_right = PG_ROW_PAD_L + header_name
                         + gap_for(cfg->value_width) + cfg->value_width;
    g.header_meta_right  = g.header_value_right
                         + gap_for(cfg->meta_width) + cfg->meta_width;

    g.scrollbar_left  = (float)cfg->side_margin + g.row_w;
    g.scrollbar_right = (float)(cfg->width - cfg->side_margin);
    return g;
}

/* Both buttons are the label plus padding, never narrower than a tap target. */
static float button_width(const PgLayoutConfig *cfg, float label_width)
{
    const float w = label_width + cfg->button_pad * 2;
    return w < 24 ? 24 : w;
}

PgButtonBox pg_layout_button(const PgLayoutConfig *cfg, const PgGeometry *geom,
                             float label_width, bool has_label, float row_y)
{
    PgButtonBox box = {0};
    if (!has_label) return box;

    if (cfg->button_auto) {
        box.w = button_width(cfg, label_width);
        box.x = cfg->side_margin + geom->row_w - PG_ROW_PAD_R - box.w;
    } else {
        if (cfg->action_width <= 0) return box;
        box.w = (float)cfg->action_width;
        box.x = cfg->side_margin + geom->action_x;
    }
    box.h = cfg->button_height;
    box.y = row_y + (cfg->row_height - cfg->button_height) / 2.0f;
    box.visible = true;
    return box;
}

PgButtonBox pg_layout_button_secondary(const PgLayoutConfig *cfg,
                                       const PgGeometry *geom,
                                       const PgButtonBox *primary,
                                       float label_width, bool has_label,
                                       float row_y)
{
    PgButtonBox box = {0};
    if (!has_label || !cfg->button_auto) return box;

    /* Without a primary it simply takes the right edge itself, so a row that
       offers only the secondary action still looks like every other row. */
    const float right = (primary && primary->visible)
        ? primary->x - PG_BOX_SPACING
        : cfg->side_margin + geom->row_w - PG_ROW_PAD_R;
    box.w = button_width(cfg, label_width);
    box.x = right - box.w;
    box.h = cfg->button_height;
    box.y = row_y + (cfg->row_height - cfg->button_height) / 2.0f;
    box.visible = true;
    return box;
}
