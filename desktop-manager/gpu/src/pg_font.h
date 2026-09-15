/* Glyph atlas: FreeType rasterisation and Pango-compatible text metrics.
 *
 * Knows nothing about rows, layout or Wayland. Callers ask it to measure a
 * string or to resolve a codepoint to a glyph; the renderer turns those into
 * triangles.
 */
#ifndef PG_FONT_H
#define PG_FONT_H

#include <stdbool.h>
#include <stdint.h>

/* One atlas holds every face the popup uses: GTK styles each column with a
   different family, size and weight, so matching it needs all of them. */
enum {
    PG_FONT_TITLE,      /* .proc-name / .device-name */
    PG_FONT_SUBTITLE,   /* .proc-pid / .meta         */
    PG_FONT_VALUE,      /* .proc-cpu                 */
    PG_FONT_META,       /* .proc-mem                 */
    PG_FONT_SMALL,      /* .col-head and button.end  */
    PG_FONT_ICON,       /* Nerd Font status glyphs   */
    PG_FONT_COUNT,
};

#define PG_ATLAS_SIZE   1024
#define PG_GLYPH_FIRST  32
#define PG_GLYPH_LAST   127
#define PG_GLYPH_DOT    (PG_GLYPH_LAST - PG_GLYPH_FIRST)   /* U+00B7 */
#define PG_GLYPH_COUNT  (PG_GLYPH_DOT + 1)
#define PG_MAX_ICONS    16

typedef struct {
    float advance;            /* device px, as rasterised */
    float w, h, left, top;    /* bitmap box */
    float u0, v0, u1, v1;     /* atlas coordinates */
} PgGlyph;

/* Layout metrics come from scale 1 and glyphs from device resolution: GTK3
   has no fractional-scale support, so it lays out at 1x and lets the
   compositor upscale. Matching its geometry means matching its 1x metrics,
   while still rasterising sharp. */
typedef struct {
    PgGlyph glyphs[PG_GLYPH_COUNT];
    float   advance[PG_GLYPH_COUNT];   /* logical, unhinted */
    float   ascent, descent;           /* logical, 1x-hinted */
} PgFont;

typedef struct {
    char pattern[64];
    int  px;
    int  weight;
} PgFontSpec;

typedef struct {
    PgFontSpec spec[PG_FONT_COUNT];
    PgFont     fonts[PG_FONT_COUNT];
    uint32_t   icon_codepoints[PG_MAX_ICONS];
    PgGlyph    icon_glyphs[PG_MAX_ICONS];
    float      icon_advance[PG_MAX_ICONS];
    int        icon_count;
    unsigned   texture;                /* GLuint */
} PgFontAtlas;

void  pg_font_defaults(PgFontAtlas *atlas);
void  pg_font_set(PgFontAtlas *atlas, int slot,
                  const char *pattern, int px, int weight);
void  pg_font_add_icon(PgFontAtlas *atlas, uint32_t codepoint);
/* Rasterises every face into one texture at the given device scale. */
void  pg_font_build(PgFontAtlas *atlas, float scale);
void  pg_font_release(PgFontAtlas *atlas);

int   pg_utf8_next(const unsigned char *text, uint32_t *codepoint);
bool  pg_font_glyph(const PgFontAtlas *atlas, int slot, uint32_t codepoint,
                    const PgGlyph **glyph, float *advance);
float pg_font_measure(const PgFontAtlas *atlas, int slot, const char *text);
/* Baseline that centres one line in a box, the way Pango centres on the
   logical extents. */
float pg_font_baseline(const PgFontAtlas *atlas, int slot,
                       float box_y, float box_h);
float pg_font_line_height(const PgFontAtlas *atlas, int slot);

#endif /* PG_FONT_H */
