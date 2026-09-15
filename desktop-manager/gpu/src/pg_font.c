#include "pg_font.h"

#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_MULTIPLE_MASTERS_H
#include <fontconfig/fontconfig.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Specs mirror the GTK CSS:
     .proc-name  600 10px Adwaita Sans      .proc-pid   9px  Adwaita Mono
     .proc-cpu   600 10px Adwaita Mono      .proc-mem  10px  Adwaita Mono
     .col-head / button.end  600 9px Adwaita Sans                        */
void pg_font_defaults(PgFontAtlas *atlas)
{
    static const PgFontSpec defaults[PG_FONT_COUNT] = {
        [PG_FONT_TITLE]    = { "Adwaita Sans",                 10, 600 },
        [PG_FONT_SUBTITLE] = { "Adwaita Mono",                  9, 400 },
        [PG_FONT_VALUE]    = { "Adwaita Mono:weight=semibold", 10, 600 },
        [PG_FONT_META]     = { "Adwaita Mono",                 10, 400 },
        [PG_FONT_SMALL]    = { "Adwaita Sans",                  9, 600 },
        [PG_FONT_ICON]     = { "Symbols Nerd Font",            10, 400 },
    };
    memset(atlas, 0, sizeof *atlas);
    memcpy(atlas->spec, defaults, sizeof defaults);
}

void pg_font_set(PgFontAtlas *atlas, int slot,
                 const char *pattern, int px, int weight)
{
    if (slot < 0 || slot >= PG_FONT_COUNT) return;
    snprintf(atlas->spec[slot].pattern, sizeof atlas->spec[0].pattern,
             "%s", pattern ? pattern : "");
    atlas->spec[slot].px = px;
    atlas->spec[slot].weight = weight;
}

void pg_font_add_icon(PgFontAtlas *atlas, uint32_t codepoint)
{
    if (atlas->icon_count < PG_MAX_ICONS)
        atlas->icon_codepoints[atlas->icon_count++] = codepoint;
}

static const char *resolve_path(const char *pattern)
{
    static char out[512];
    out[0] = '\0';
    FcInit();
    FcPattern *pat = FcNameParse((const FcChar8 *)pattern);
    FcConfigSubstitute(NULL, pat, FcMatchPattern);
    FcDefaultSubstitute(pat);
    FcResult result;
    FcPattern *match = FcFontMatch(NULL, pat, &result);
    FcChar8 *file = NULL;
    if (match && FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch)
        snprintf(out, sizeof out, "%s", (char *)file);
    FcPatternDestroy(pat);
    if (match) FcPatternDestroy(match);
    return out;
}

/* AdwaitaSans-Regular.ttf is a variable font: fontconfig hands back the same
   file for every weight, so asking it for semibold silently yields Regular.
   The weight has to be set on the 'wght' axis instead. Adwaita Mono is not
   variable - it ships discrete files - so fontconfig resolves that one. */
static void set_variable_weight(FT_Library ft, FT_Face face, int weight)
{
    if (!(face->face_flags & FT_FACE_FLAG_MULTIPLE_MASTERS)) return;
    FT_MM_Var *mm = NULL;
    if (FT_Get_MM_Var(face, &mm) || !mm) return;
    FT_Fixed coords[16];
    FT_UInt axes = mm->num_axis < 16 ? mm->num_axis : 16;
    for (FT_UInt i = 0; i < axes; i++) {
        coords[i] = mm->axis[i].def;
        if (mm->axis[i].tag == FT_MAKE_TAG('w', 'g', 'h', 't'))
            coords[i] = (FT_Fixed)weight << 16;
    }
    FT_Set_Var_Design_Coordinates(face, axes, coords);
    FT_Done_MM_Var(ft, mm);
}

/* Cursor into the atlas bitmap while packing. */
typedef struct { unsigned char *bitmap; int x, y, row_height; } Packer;

static PgGlyph pack_glyph(Packer *p, FT_GlyphSlot slot)
{
    const int w = slot->bitmap.width, h = slot->bitmap.rows;
    if (p->x + w + 1 >= PG_ATLAS_SIZE) {
        p->x = 1;
        p->y += p->row_height + 1;
        p->row_height = 0;
    }
    for (int row = 0; row < h; row++)
        memcpy(p->bitmap + (p->y + row) * PG_ATLAS_SIZE + p->x,
               slot->bitmap.buffer + row * slot->bitmap.pitch, w);
    PgGlyph glyph = {
        .advance = slot->advance.x / 64.0f,
        .w = w, .h = h,
        .left = slot->bitmap_left, .top = slot->bitmap_top,
        .u0 = p->x / (float)PG_ATLAS_SIZE,
        .v0 = p->y / (float)PG_ATLAS_SIZE,
        .u1 = (p->x + w) / (float)PG_ATLAS_SIZE,
        .v1 = (p->y + h) / (float)PG_ATLAS_SIZE,
    };
    p->x += w + 1;
    if (h > p->row_height) p->row_height = h;
    return glyph;
}

static unsigned long codepoint_at(int index)
{
    return index == PG_GLYPH_DOT ? 0x00B7
                                 : (unsigned long)(PG_GLYPH_FIRST + index);
}

static void build_face(PgFontAtlas *atlas, FT_Library ft, Packer *packer,
                       int slot, float scale)
{
    const PgFontSpec *spec = &atlas->spec[slot];
    FT_Face face;
    if (FT_New_Face(ft, resolve_path(spec->pattern), 0, &face)) {
        fprintf(stderr, "popupgpu: font load failed: %s\n", spec->pattern);
        return;
    }
    PgFont *font = &atlas->fonts[slot];

    /* Pass 1: metrics and advances at 1x, matching GTK's layout. */
    FT_Set_Char_Size(face, 0, (FT_F26Dot6)(spec->px * 64), 72, 72);
    set_variable_weight(ft, face, spec->weight);
    font->ascent  = face->size->metrics.ascender / 64.0f;
    font->descent = -face->size->metrics.descender / 64.0f;
    for (int i = 0; i < PG_GLYPH_COUNT; i++) {
        /* Unhinted advances: hinted ones round up per glyph, which
           accumulates into visibly wider runs than Pango lays out. */
        font->advance[i] = FT_Load_Char(face, codepoint_at(i), FT_LOAD_NO_HINTING)
                         ? 0 : face->glyph->linearHoriAdvance / 65536.0f;
    }

    /* Pass 2: rasterise at device resolution. A fractional size matters --
       at scale 1.5 a 9px font is 13.5 device px, and rounding to 14 makes
       every glyph a pixel too tall. */
    FT_Set_Char_Size(face, 0, (FT_F26Dot6)(spec->px * scale * 64.0f + 0.5f), 72, 72);
    set_variable_weight(ft, face, spec->weight);
    if (getenv("POPUPGPU_DEBUG_FONT"))
        fprintf(stderr, "popupgpu: font[%d] %-32s -> %s  em=%.2f asc=%.2f desc=%.2f\n",
                slot, spec->pattern, resolve_path(spec->pattern),
                spec->px * scale, font->ascent, font->descent);
    for (int i = 0; i < PG_GLYPH_COUNT; i++) {
        if (FT_Load_Char(face, codepoint_at(i), FT_LOAD_RENDER)) continue;
        font->glyphs[i] = pack_glyph(packer, face->glyph);
    }
    FT_Done_Face(face);
}

/* Status icons live in the Nerd Font's private-use area, so they come from
   their own face into the same atlas. */
static void build_icons(PgFontAtlas *atlas, FT_Library ft, Packer *packer,
                        float scale)
{
    if (atlas->icon_count <= 0) return;
    const PgFontSpec *spec = &atlas->spec[PG_FONT_ICON];
    FT_Face face;
    if (FT_New_Face(ft, resolve_path(spec->pattern), 0, &face)) return;

    FT_Set_Char_Size(face, 0, (FT_F26Dot6)(spec->px * 64), 72, 72);
    for (int i = 0; i < atlas->icon_count; i++)
        atlas->icon_advance[i] =
            FT_Load_Char(face, atlas->icon_codepoints[i], FT_LOAD_NO_HINTING)
            ? 0 : face->glyph->linearHoriAdvance / 65536.0f;

    FT_Set_Char_Size(face, 0, (FT_F26Dot6)(spec->px * scale * 64.0f + 0.5f), 72, 72);
    for (int i = 0; i < atlas->icon_count; i++) {
        if (FT_Load_Char(face, atlas->icon_codepoints[i], FT_LOAD_RENDER)) continue;
        atlas->icon_glyphs[i] = pack_glyph(packer, face->glyph);
    }
    FT_Done_Face(face);
}

void pg_font_build(PgFontAtlas *atlas, float scale)
{
    FT_Library ft;
    FT_Init_FreeType(&ft);
    unsigned char *bitmap = calloc(PG_ATLAS_SIZE * PG_ATLAS_SIZE, 1);
    Packer packer = { .bitmap = bitmap, .x = 1, .y = 1, .row_height = 0 };

    for (int slot = 0; slot < PG_FONT_COUNT; slot++)
        build_face(atlas, ft, &packer, slot, scale);
    build_icons(atlas, ft, &packer, scale);

    if (atlas->texture) glDeleteTextures(1, &atlas->texture);
    glGenTextures(1, &atlas->texture);
    glBindTexture(GL_TEXTURE_2D, atlas->texture);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_ALPHA, PG_ATLAS_SIZE, PG_ATLAS_SIZE, 0,
                 GL_ALPHA, GL_UNSIGNED_BYTE, bitmap);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);

    free(bitmap);
    FT_Done_FreeType(ft);
}

void pg_font_release(PgFontAtlas *atlas)
{
    /* The GL context is already gone by the time a popup closes, so the
       texture name is simply dropped rather than deleted. */
    atlas->texture = 0;
}

int pg_utf8_next(const unsigned char *text, uint32_t *codepoint)
{
    if (text[0] < 0x80) { *codepoint = text[0]; return 1; }
    if ((text[0] & 0xE0) == 0xC0 && (text[1] & 0xC0) == 0x80) {
        *codepoint = ((uint32_t)(text[0] & 0x1F) << 6) | (text[1] & 0x3F);
        return 2;
    }
    if ((text[0] & 0xF0) == 0xE0 && (text[1] & 0xC0) == 0x80
        && (text[2] & 0xC0) == 0x80) {
        *codepoint = ((uint32_t)(text[0] & 0x0F) << 12)
                   | ((uint32_t)(text[1] & 0x3F) << 6) | (text[2] & 0x3F);
        return 3;
    }
    if ((text[0] & 0xF8) == 0xF0 && (text[1] & 0xC0) == 0x80
        && (text[2] & 0xC0) == 0x80 && (text[3] & 0xC0) == 0x80) {
        *codepoint = ((uint32_t)(text[0] & 0x07) << 18)
                   | ((uint32_t)(text[1] & 0x3F) << 12)
                   | ((uint32_t)(text[2] & 0x3F) << 6) | (text[3] & 0x3F);
        return 4;
    }
    *codepoint = 0xFFFD;
    return 1;
}

bool pg_font_glyph(const PgFontAtlas *atlas, int slot, uint32_t codepoint,
                   const PgGlyph **glyph, float *advance)
{
    if (codepoint >= PG_GLYPH_FIRST && codepoint < PG_GLYPH_LAST) {
        const int i = codepoint - PG_GLYPH_FIRST;
        *glyph = &atlas->fonts[slot].glyphs[i];
        *advance = atlas->fonts[slot].advance[i];
        return true;
    }
    if (codepoint == 0x00B7) {
        *glyph = &atlas->fonts[slot].glyphs[PG_GLYPH_DOT];
        *advance = atlas->fonts[slot].advance[PG_GLYPH_DOT];
        return true;
    }
    for (int i = 0; i < atlas->icon_count; i++)
        if (atlas->icon_codepoints[i] == codepoint) {
            *glyph = &atlas->icon_glyphs[i];
            *advance = atlas->icon_advance[i];
            return true;
        }
    return false;
}

float pg_font_measure(const PgFontAtlas *atlas, int slot, const char *text)
{
    float width = 0;
    uint32_t codepoint;
    for (const unsigned char *p = (const unsigned char *)text; *p; ) {
        p += pg_utf8_next(p, &codepoint);
        const PgGlyph *glyph;
        float advance;
        if (pg_font_glyph(atlas, slot, codepoint, &glyph, &advance))
            width += advance;
    }
    return width;
}

float pg_font_line_height(const PgFontAtlas *atlas, int slot)
{
    return atlas->fonts[slot].ascent + atlas->fonts[slot].descent;
}

float pg_font_baseline(const PgFontAtlas *atlas, int slot,
                       float box_y, float box_h)
{
    const float line = pg_font_line_height(atlas, slot);
    return box_y + (box_h - line) / 2.0f + atlas->fonts[slot].ascent;
}
