/* GLES2 batching and the popup's drawing.
 *
 * Consumes a PgScene: it never reads interaction or platform state directly,
 * so what ends up on screen is entirely determined by what it is handed.
 */
#ifndef PG_RENDERER_H
#define PG_RENDERER_H

#include <stdbool.h>
#include "pg_font.h"
#include "pg_layout.h"
#include "pg_model.h"
#include "pg_theme.h"

#define PG_MAX_VERTS 60000

typedef struct {
    unsigned program, vbo;
    int u_res, a_pos, a_uv, a_col;
    float verts[PG_MAX_VERTS * 8];    /* x y u v r g b a */
    int   vert_count;
    float scale;                      /* device px per logical px */
    int   buffer_w, buffer_h;
    PgFontAtlas fonts;
} PgRenderer;

/* Everything one frame needs, gathered by the coordinator. */
typedef struct {
    const PgLayoutConfig *config;
    const PgGeometry     *geom;
    const PgModel        *model;
    const PgTheme        *theme;
    const char *header_title, *header_value, *header_meta;
    float scroll;
    int   hover_row, press_row;
    bool  hover_button, hover_button2, hover_bar, dragging;
    bool  has_thumb;
    float thumb_y, thumb_h;
} PgScene;

bool pg_renderer_init(PgRenderer *r);
void pg_renderer_destroy(PgRenderer *r);
/* Rebuilds the glyph atlas for a new output scale. */
void pg_renderer_set_scale(PgRenderer *r, float scale, int buffer_w, int buffer_h);
void pg_renderer_draw(PgRenderer *r, const PgScene *scene);

#endif /* PG_RENDERER_H */
