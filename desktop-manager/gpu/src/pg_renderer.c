#include "pg_renderer.h"

#include <GLES2/gl2.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ARC_SEGS 8
/* The band under the bar is approximated with this many trapezoids. */
#define SHELL_BAND_STEPS 24

static const char *VERTEX_SRC =
"attribute vec2 pos; attribute vec2 uv; attribute vec4 col;\n"
"uniform vec2 res; varying vec2 v_uv; varying vec4 v_col;\n"
"void main(){ v_uv=uv; v_col=col;\n"
" gl_Position=vec4(pos.x/res.x*2.0-1.0, 1.0-pos.y/res.y*2.0, 0.0, 1.0); }\n";
/* A negative u marks a solid vertex, so shapes and glyphs share one pass. */
static const char *FRAGMENT_SRC =
"precision mediump float; varying vec2 v_uv; varying vec4 v_col;\n"
"uniform sampler2D tex;\n"
"void main(){ float a = v_uv.x<0.0 ? 1.0 : texture2D(tex,v_uv).a;\n"
" gl_FragColor=vec4(v_col.rgb, v_col.a*a); }\n";

static unsigned compile(GLenum type, const char *source)
{
    unsigned shader = glCreateShader(type);
    glShaderSource(shader, 1, &source, NULL);
    glCompileShader(shader);
    GLint ok = 0;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[1024];
        glGetShaderInfoLog(shader, sizeof log, NULL, log);
        fprintf(stderr, "popupgpu: shader: %s\n", log);
        return 0;
    }
    return shader;
}

bool pg_renderer_init(PgRenderer *r)
{
    memset(r, 0, sizeof *r);
    r->scale = 1.0f;
    pg_font_defaults(&r->fonts);

    const unsigned vs = compile(GL_VERTEX_SHADER, VERTEX_SRC);
    const unsigned fs = compile(GL_FRAGMENT_SHADER, FRAGMENT_SRC);
    if (!vs || !fs) return false;

    r->program = glCreateProgram();
    glAttachShader(r->program, vs);
    glAttachShader(r->program, fs);
    glLinkProgram(r->program);
    glUseProgram(r->program);
    r->u_res = glGetUniformLocation(r->program, "res");
    r->a_pos = glGetAttribLocation(r->program, "pos");
    r->a_uv  = glGetAttribLocation(r->program, "uv");
    r->a_col = glGetAttribLocation(r->program, "col");

    glGenBuffers(1, &r->vbo);
    glBindBuffer(GL_ARRAY_BUFFER, r->vbo);
    glEnableVertexAttribArray(r->a_pos);
    glEnableVertexAttribArray(r->a_uv);
    glEnableVertexAttribArray(r->a_col);
    glEnable(GL_BLEND);
    /* Colour blends normally, but alpha must accumulate rather than be
       weighted by itself. The surface carries an alpha channel and is cleared
       transparent so the shell's rounded corners show the desktop, and a
       plain GL_SRC_ALPHA factor applies to that channel too: a glyph pixel
       with coverage c lands on an opaque row as c*c + 1*(1-c), which is below
       1 for every antialiased edge. The compositor then shows the desktop
       through the text -- worst on small dim labels, which are nearly all
       edge. GL_ONE gives the alpha channel proper "over" compositing, so
       drawing on an opaque row leaves it opaque, and the antialiased shell
       edge stays correctly premultiplied. */
    glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA,
                        GL_ONE,       GL_ONE_MINUS_SRC_ALPHA);
    glUniform1i(glGetUniformLocation(r->program, "tex"), 0);
    glActiveTexture(GL_TEXTURE0);
    return true;
}

void pg_renderer_destroy(PgRenderer *r)
{
    /* The EGL context is torn down by the platform layer first, so the GL
       names are simply dropped rather than deleted. */
    pg_font_release(&r->fonts);
    memset(r, 0, sizeof *r);
}

void pg_renderer_set_scale(PgRenderer *r, float scale, int buffer_w, int buffer_h)
{
    r->scale = scale;
    r->buffer_w = buffer_w;
    r->buffer_h = buffer_h;
    pg_font_build(&r->fonts, scale);
    glBindTexture(GL_TEXTURE_2D, r->fonts.texture);
}

/* ---- batching ---------------------------------------------------------- */

static void push(PgRenderer *r, float x, float y, float u, float v,
                 const PgColor *c)
{
    if (r->vert_count >= PG_MAX_VERTS) return;
    float *p = r->verts + r->vert_count * 8;
    p[0] = x; p[1] = y; p[2] = u; p[3] = v;
    p[4] = c->r; p[5] = c->g; p[6] = c->b; p[7] = c->a;
    r->vert_count++;
}

static void flush(PgRenderer *r)
{
    if (r->vert_count <= 0) return;
    glBufferData(GL_ARRAY_BUFFER, r->vert_count * 8 * sizeof(float),
                 r->verts, GL_STREAM_DRAW);
    glVertexAttribPointer(r->a_pos, 2, GL_FLOAT, GL_FALSE, 32, (void *)0);
    glVertexAttribPointer(r->a_uv,  2, GL_FLOAT, GL_FALSE, 32, (void *)8);
    glVertexAttribPointer(r->a_col, 4, GL_FLOAT, GL_FALSE, 32, (void *)16);
    glDrawArrays(GL_TRIANGLES, 0, r->vert_count);
    r->vert_count = 0;
}

/* ---- shapes ------------------------------------------------------------ */

static void rect(PgRenderer *r, float x, float y, float w, float h,
                 const PgColor *c)
{
    const float s = r->scale;
    x *= s; y *= s; w *= s; h *= s;
    push(r, x, y, -1, -1, c);     push(r, x + w, y, -1, -1, c);
    push(r, x, y + h, -1, -1, c);
    push(r, x + w, y, -1, -1, c); push(r, x + w, y + h, -1, -1, c);
    push(r, x, y + h, -1, -1, c);
}

static void rounded_rect(PgRenderer *r, float x, float y, float w, float h,
                         float radius, const PgColor *c)
{
    const float s = r->scale;
    if (radius * 2 > h) radius = h / 2;
    if (radius * 2 > w) radius = w / 2;
    const float cx[4] = { x + w - radius, x + w - radius, x + radius, x + radius };
    const float cy[4] = { y + radius, y + h - radius, y + h - radius, y + radius };
    const float start[4] = { -M_PI / 2, 0, M_PI / 2, M_PI };

    float pts[4 * (ARC_SEGS + 1) * 2];
    int n = 0;
    for (int k = 0; k < 4; k++)
        for (int i = 0; i <= ARC_SEGS; i++) {
            const float a = start[k] + (M_PI / 2) * i / ARC_SEGS;
            pts[n * 2] = cx[k] + radius * cosf(a);
            pts[n * 2 + 1] = cy[k] + radius * sinf(a);
            n++;
        }
    const float mx = x + w / 2, my = y + h / 2;
    for (int i = 0; i < n; i++) {
        const int j = (i + 1) % n;
        push(r, mx * s, my * s, -1, -1, c);
        push(r, pts[i * 2] * s, pts[i * 2 + 1] * s, -1, -1, c);
        push(r, pts[j * 2] * s, pts[j * 2 + 1] * s, -1, -1, c);
    }
}

static void stroke_polyline(PgRenderer *r, const float *pts, int n,
                            float width, const PgColor *c)
{
    const float s = r->scale;
    for (int i = 0; i + 1 < n; i++) {
        const float x0 = pts[i * 2], y0 = pts[i * 2 + 1];
        const float x1 = pts[(i + 1) * 2], y1 = pts[(i + 1) * 2 + 1];
        const float dx = x1 - x0, dy = y1 - y0;
        const float len = sqrtf(dx * dx + dy * dy);
        if (len < 1e-4f) continue;
        const float nx = -dy / len * (width / 2), ny = dx / len * (width / 2);
        push(r, (x0 + nx) * s, (y0 + ny) * s, -1, -1, c);
        push(r, (x1 + nx) * s, (y1 + ny) * s, -1, -1, c);
        push(r, (x0 - nx) * s, (y0 - ny) * s, -1, -1, c);
        push(r, (x1 + nx) * s, (y1 + ny) * s, -1, -1, c);
        push(r, (x1 - nx) * s, (y1 - ny) * s, -1, -1, c);
        push(r, (x0 - nx) * s, (y0 - ny) * s, -1, -1, c);
    }
}

/* ---- text -------------------------------------------------------------- */

static void text_at(PgRenderer *r, int slot, float x, float baseline,
                    const char *text, const PgColor *c)
{
    const float s = r->scale;
    float px = x * s, py = baseline * s;
    uint32_t codepoint;
    for (const unsigned char *p = (const unsigned char *)text; *p; ) {
        p += pg_utf8_next(p, &codepoint);
        const PgGlyph *g;
        float advance;
        if (!pg_font_glyph(&r->fonts, slot, codepoint, &g, &advance)) continue;
        const float x0 = px + g->left, y0 = py - g->top;
        if (g->w > 0 && g->h > 0) {
            push(r, x0, y0, g->u0, g->v0, c);
            push(r, x0 + g->w, y0, g->u1, g->v0, c);
            push(r, x0, y0 + g->h, g->u0, g->v1, c);
            push(r, x0 + g->w, y0, g->u1, g->v0, c);
            push(r, x0 + g->w, y0 + g->h, g->u1, g->v1, c);
            push(r, x0, y0 + g->h, g->u0, g->v1, c);
        }
        px += advance * s;
    }
}

static void text_right(PgRenderer *r, int slot, float right, float baseline,
                       const char *text, const PgColor *c)
{
    text_at(r, slot, right - pg_font_measure(&r->fonts, slot, text),
            baseline, text, c);
}

/* Truncate with an ellipsis when it will not fit, the way a GTK label with
   ellipsize=END does. */
static void text_clipped(PgRenderer *r, int slot, float x, float baseline,
                         const char *text, const PgColor *c, float max_w)
{
    if (max_w <= 0 || pg_font_measure(&r->fonts, slot, text) <= max_w) {
        text_at(r, slot, x, baseline, text, c);
        return;
    }
    const float ellipsis = pg_font_measure(&r->fonts, slot, "...");
    char buf[192];
    int n = 0;
    float width = 0;
    uint32_t codepoint;
    for (const unsigned char *p = (const unsigned char *)text; *p; ) {
        const unsigned char *start = p;
        const int len = pg_utf8_next(p, &codepoint);
        p += len;
        const PgGlyph *g;
        float advance;
        if (!pg_font_glyph(&r->fonts, slot, codepoint, &g, &advance)) continue;
        if (width + advance + ellipsis > max_w) break;
        if (n + len >= (int)sizeof buf - 1) break;
        memcpy(buf + n, start, len);
        n += len;
        width += advance;
    }
    buf[n] = '\0';
    text_at(r, slot, x, baseline, buf, c);
    text_at(r, slot, x + width, baseline, "...", c);
}

/* ---- the popup --------------------------------------------------------- */

/* draw_attached_shell(): the body narrows from the bar via two concave arcs,
   so the top edge spans the full width while the body sits inset by the
   radius. This is that arc solved for the inset at a given y: 0 at the bar,
   growing to the radius where the body begins. */
static float shell_inset(float y, float radius)
{
    const float d = y - (PG_SHELL_TOP + radius);
    const float t = radius * radius - d * d;
    return t > 0 ? sqrtf(t) : 0;
}

static int shell_contour(const PgLayoutConfig *cfg, float *pts)
{
    const float radius = cfg->shell_radius;
    const float w = (float)cfg->width, h = (float)cfg->height;
    const float cy = PG_SHELL_TOP + radius;
    const float bottom = h - PG_SHELL_BOTTOM - 0.5f;
    int n = 0;
    #define P(px, py) do { pts[n * 2] = (px); pts[n * 2 + 1] = (py); n++; } while (0)
    for (int i = 0; i <= ARC_SEGS * 2; i++) {          /* top-right concave */
        const float a = -M_PI / 2 - (M_PI / 2) * i / (ARC_SEGS * 2);
        P(w + radius * cosf(a), cy + radius * sinf(a));
    }
    for (int i = 0; i <= ARC_SEGS; i++) {              /* bottom-right */
        const float a = (M_PI / 2) * i / ARC_SEGS;
        P(w - radius - PG_SHELL_BOTTOM + PG_SHELL_BOTTOM * cosf(a),
          bottom + PG_SHELL_BOTTOM * sinf(a));
    }
    for (int i = 0; i <= ARC_SEGS; i++) {              /* bottom-left */
        const float a = M_PI / 2 + (M_PI / 2) * i / ARC_SEGS;
        P(radius + PG_SHELL_BOTTOM + PG_SHELL_BOTTOM * cosf(a),
          bottom + PG_SHELL_BOTTOM * sinf(a));
    }
    for (int i = 0; i <= ARC_SEGS * 2; i++) {          /* top-left concave */
        const float a = -(M_PI / 2) * i / (ARC_SEGS * 2);
        P(radius * cosf(a), cy + radius * sinf(a));
    }
    #undef P
    return n;
}

static void draw_shell(PgRenderer *r, const PgScene *scene)
{
    const PgLayoutConfig *cfg = scene->config;
    const PgColor *shell = &scene->theme->shell;
    const float s = r->scale;
    const float w = (float)cfg->width, h = (float)cfg->height;
    const float radius = cfg->shell_radius;

    /* Band under the bar: full width at the rule, narrowing to the body. */
    for (int i = 0; i < SHELL_BAND_STEPS; i++) {
        const float y0 = PG_SHELL_TOP + radius * i / (float)SHELL_BAND_STEPS;
        const float y1 = PG_SHELL_TOP + radius * (i + 1) / (float)SHELL_BAND_STEPS;
        const float a0 = shell_inset(y0, radius), a1 = shell_inset(y1, radius);
        push(r, a0 * s, y0 * s, -1, -1, shell);
        push(r, (w - a0) * s, y0 * s, -1, -1, shell);
        push(r, a1 * s, y1 * s, -1, -1, shell);
        push(r, (w - a0) * s, y0 * s, -1, -1, shell);
        push(r, (w - a1) * s, y1 * s, -1, -1, shell);
        push(r, a1 * s, y1 * s, -1, -1, shell);
    }
    /* Body below the band, with rounded bottom corners only. */
    const float body_top = PG_SHELL_TOP + radius;
    rounded_rect(r, radius, body_top - PG_SHELL_BOTTOM, w - radius * 2,
                 (h - 0.5f) - body_top + PG_SHELL_BOTTOM, PG_SHELL_BOTTOM, shell);
    /* The bridge straddles the bar rule so no blended sample shows through. */
    rect(r, 0, PG_SHELL_TOP - 1.5f, w, 2, shell);
    flush(r);

    float pts[256];
    const int n = shell_contour(cfg, pts);
    stroke_polyline(r, pts, n, 1.0f, &scene->theme->border);
    flush(r);
}

static void draw_header(PgRenderer *r, const PgScene *scene)
{
    const PgLayoutConfig *cfg = scene->config;
    if (!cfg->show_header) return;
    const PgColor *head = &scene->theme->header;
    /* The border-bottom sits inside the header's box. */
    const float baseline = pg_font_baseline(&r->fonts, PG_FONT_SMALL,
        PG_CONTENT_TOP, cfg->header_height - PG_HEADER_BORDER);

    text_at(r, PG_FONT_SMALL, cfg->side_margin + PG_ROW_PAD_L, baseline,
            scene->header_title, head);
    if (cfg->value_width > 0)
        text_right(r, PG_FONT_SMALL,
                   cfg->side_margin + scene->geom->header_value_right,
                   baseline, scene->header_value, head);
    if (cfg->meta_width > 0)
        text_right(r, PG_FONT_SMALL,
                   cfg->side_margin + scene->geom->header_meta_right,
                   baseline, scene->header_meta, head);
    rect(r, cfg->side_margin, PG_CONTENT_TOP + cfg->header_height,
         scene->geom->content_w, PG_HEADER_BORDER, &scene->theme->border);
}

/* One action button: plate, then its label centred on it. A row's two
   buttons differ only in where they sit and how they are styled, so both
   come through here and cannot drift apart. */
static void draw_button(PgRenderer *r, const PgScene *scene,
                        const PgButtonBox *box, const char *label,
                        float label_w, bool disabled, bool hovering, bool alt)
{
    if (!box->visible) return;
    const PgTheme *theme = scene->theme;

    const PgColor *bg = (hovering && !disabled) ? &theme->button_hover
                      : alt ? &theme->button_alt : &theme->button;
    rounded_rect(r, box->x, box->y, box->w, box->h,
                 scene->config->button_radius, bg);

    const PgColor *fg = disabled ? &theme->subtitle
                      : hovering ? &theme->button_text_hover
                      : alt ? &theme->accent : &theme->button_text;
    text_at(r, PG_FONT_SMALL, box->x + (box->w - label_w) / 2,
            pg_font_baseline(&r->fonts, PG_FONT_SMALL, box->y, box->h),
            label, fg);
}

static void draw_row(PgRenderer *r, const PgScene *scene, int slot, float y)
{
    const PgLayoutConfig *cfg = scene->config;
    const PgGeometry *geom = scene->geom;
    const PgTheme *theme = scene->theme;
    const PgRow *row = pg_model_row(scene->model, slot);
    /* A gap is drawn as nothing at all — no plate, just the shell showing
       through where the list no longer reaches. */
    if (!row) return;

    /* The row under the pointer is lifted off the others. It is also the row
       being held at this slot, so the lift is what says why it is not
       moving. */
    const bool hovered = slot == scene->hover_row;
    rounded_rect(r, cfg->side_margin, y, geom->row_w, cfg->row_height,
                 cfg->row_radius, hovered ? &theme->row_hover : &theme->row);

    const bool has_label = row->action[0] != '\0';
    const float label_w = has_label
        ? pg_font_measure(&r->fonts, PG_FONT_SMALL, row->action) : 0;
    const PgButtonBox button = pg_layout_button(cfg, geom, label_w, has_label, y);
    const bool has_label2 = row->action2[0] != '\0';
    const float label2_w = has_label2
        ? pg_font_measure(&r->fonts, PG_FONT_SMALL, row->action2) : 0;
    const PgButtonBox button2 =
        pg_layout_button_secondary(cfg, geom, &button, label2_w, has_label2, y);
    const bool disabled = (row->flags & PG_ACTION_OFF) != 0;

    /* Title over subtitle, the pair centred in the row like the GtkBox. */
    const float title_h = pg_font_line_height(&r->fonts, PG_FONT_TITLE);
    const float sub_h = pg_font_line_height(&r->fonts, PG_FONT_SUBTITLE);
    const float top = y + (cfg->row_height - (title_h + sub_h)) / 2.0f;
    const float tx = cfg->side_margin + PG_ROW_PAD_L;
    /* The name runs up to the leftmost button, so a second one takes its
       width out of the name rather than printing underneath it. */
    const float buttons_left = button2.visible ? button2.x
                             : button.visible  ? button.x
                             : cfg->side_margin + geom->row_w - PG_ROW_PAD_R;
    float avail = cfg->button_auto
        ? buttons_left - tx - PG_BOX_SPACING
        : geom->row_info_w;

    text_clipped(r, PG_FONT_TITLE, tx, top + r->fonts.fonts[PG_FONT_TITLE].ascent,
                 row->title, &theme->title, avail);
    if (row->subtitle[0])
        text_clipped(r, PG_FONT_SUBTITLE, tx,
                     top + title_h + r->fonts.fonts[PG_FONT_SUBTITLE].ascent,
                     row->subtitle,
                     (row->flags & PG_SUB_ACCENT) ? &theme->accent : &theme->subtitle,
                     avail);

    if (cfg->value_width > 0 && row->value[0]) {
        const PgColor *c = (row->flags & PG_VALUE_HOT) ? &theme->value_hot
                         : (row->flags & PG_VALUE_BUSY) ? &theme->value_busy
                         : &theme->title;
        text_right(r, PG_FONT_VALUE, cfg->side_margin + geom->value_right,
                   pg_font_baseline(&r->fonts, PG_FONT_VALUE, y, cfg->row_height),
                   row->value, c);
    }
    if (cfg->meta_width > 0 && row->meta[0])
        text_right(r, PG_FONT_META, cfg->side_margin + geom->meta_right,
                   pg_font_baseline(&r->fonts, PG_FONT_META, y, cfg->row_height),
                   row->meta, &theme->meta);

    /* Buttons last: their plates would otherwise sit under the row's text,
       and the name above is already clipped to stop short of them. */
    draw_button(r, scene, &button, row->action, label_w, disabled,
                hovered && scene->hover_button,
                (row->flags & PG_ACTION_ALT) != 0);
    /* The secondary never takes the ALT styling: it is the plain action of
       the pair, whatever state the row's own button is reporting. */
    draw_button(r, scene, &button2, row->action2, label2_w, disabled,
                hovered && scene->hover_button2, false);
}

static void draw_rows(PgRenderer *r, const PgScene *scene)
{
    const PgGeometry *geom = scene->geom;
    const float s = r->scale;

    /* Rows are clipped to the list viewport: a row scrolled half out of view
       must not paint over the header. glScissor's origin is bottom-left. */
    glEnable(GL_SCISSOR_TEST);
    glScissor(0, (int)((scene->config->height - (geom->list_top + geom->list_height)) * s + 0.5f),
              r->buffer_w, (int)(geom->list_height * s + 0.5f));

    int first = (int)(scene->scroll / geom->row_pitch);
    if (first < 0) first = 0;
    int last = first + (int)(geom->list_height / geom->row_pitch) + 2;
    if (last > scene->model->slots) last = scene->model->slots;

    for (int i = first; i < last; i++) {
        const float y = geom->list_top + i * geom->row_pitch - scene->scroll;
        if (y + scene->config->row_height < geom->list_top
            || y > geom->list_top + geom->list_height) continue;
        draw_row(r, scene, i, y);
    }
    flush(r);
    glDisable(GL_SCISSOR_TEST);
}

/* GTK scrollbar: an inset trough with a bordered thumb. */
static void draw_scrollbar(PgRenderer *r, const PgScene *scene)
{
    if (!scene->has_thumb) return;
    const PgGeometry *geom = scene->geom;
    const float x = scene->config->side_margin + geom->row_w;
    rounded_rect(r, x + 2, geom->list_top + 3, 12, geom->list_height - 6, 8,
                 &scene->theme->trough);
    rounded_rect(r, x + 3, scene->thumb_y, 10, scene->thumb_h, 7,
                 &scene->theme->border);
    rounded_rect(r, x + 4, scene->thumb_y + 1, 8, scene->thumb_h - 2, 6,
                 &scene->theme->slider);
    flush(r);
}

void pg_renderer_draw(PgRenderer *r, const PgScene *scene)
{
    glViewport(0, 0, r->buffer_w, r->buffer_h);
    glUniform2f(r->u_res, (float)r->buffer_w, (float)r->buffer_h);
    /* Transparent outside the shell: the rounded corners must show through. */
    glClearColor(0, 0, 0, 0);
    glClear(GL_COLOR_BUFFER_BIT);
    glBindBuffer(GL_ARRAY_BUFFER, r->vbo);
    glDisable(GL_SCISSOR_TEST);
    r->vert_count = 0;

    draw_shell(r, scene);
    draw_header(r, scene);
    flush(r);
    draw_rows(r, scene);
    draw_scrollbar(r, scene);
}
