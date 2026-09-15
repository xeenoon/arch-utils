/* libpopupgpu - GPU-rendered popup surface for desktop-manager.
 *
 * Direct Wayland + wlr-layer-shell + EGL/GLES2. Replaces GTK3 rendering for
 * the popups whose scrolling was CPU-bound. Popup *logic* stays in Python
 * (see popup_gpu.py); only rendering and input live here, so these popups
 * coexist with the GTK3 ones instead of forcing a daemon split.
 *
 * Rendering is damage-driven: an open, untouched popup submits no frames.
 */
#include <wayland-client.h>
#include <wayland-egl.h>
#include <wayland-cursor.h>
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_MULTIPLE_MASTERS_H
#include <fontconfig/fontconfig.h>
#include <xkbcommon/xkbcommon.h>
#include <linux/input-event-codes.h>
#include <sys/mman.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>
#include "xdg-shell-client-protocol.h"
#include "layer.h"
#include "frac.h"
#include "vp.h"

/* Layout is per-popup now: processes is a 500x408 list of 30px rows, while
   wifi/bluetooth are narrower with 44px rows and resize as results arrive.
   Set through pg_set_layout() before pg_open(). */
static int W = 500, H = 408;
static int ROW_H = 30, ROW_SPACING = 2;
static int HEADER_H = 24;
static int COL_CPU_W = 66, COL_MEM_W = 84, COL_END_W = 56;
static int SHOW_HEADER = 1;
/* Per-popup styling: processes and bluetooth differ in margins, radii, font
   sizes and whether the action button is fixed-width or sized to its label. */
static int SIDE_MARGIN = 16;
static float SHELL_RADIUS = 10.0f;
static float ROW_RADIUS = 7.0f, BTN_RADIUS = 5.0f, BTN_H = 22.0f;
static int BTN_AUTO = 0;          /* size the button to its label, like GTK */
static int BTN_PAD = 8;
static char hdr_a[24] = "Name", hdr_b[16] = "CPU", hdr_c[16] = "Memory";
#define ROW_PITCH (ROW_H + ROW_SPACING)
/* popup_theme.py: the shell contour starts on the bar rule's centreline. */
#define JOIN_MASK 8
#define SHELL_TOP (JOIN_MASK + 0.5f)
#define SHELL_BOTTOM 10.0f
/* processes_popup.py content box: margins 18/10 with 16 at the sides. */
#define CONTENT_TOP (10 + JOIN_MASK)
#define CONTENT_BOTTOM 10
#define CONTENT_W (W - SIDE_MARGIN * 2)
#define CONTENT_SPACING 4
/* .proc-header's 1px border-bottom grows the header past its size request,
   so the list starts one pixel lower than the nominal box model suggests. */
#define HEADER_BORDER 1
#define HEADER_BLOCK (SHOW_HEADER ? (HEADER_H + HEADER_BORDER + CONTENT_SPACING) : 0)
#define LIST_TOP (CONTENT_TOP + HEADER_BLOCK)
#define LIST_H (H - LIST_TOP - CONTENT_BOTTOM)
/* Measured against the GTK popup: the scrollbar column takes 18px. */
#define SBAR_TOTAL_W 18
#define ROW_W (CONTENT_W - SBAR_TOTAL_W)
#define ROW_PAD_L 8
#define ROW_PAD_R 6
#define BOX_SPACING 8
/* The name/info column takes the slack, exactly as the expanding GtkBox
   child does. A zero-width column is simply absent, and costs no spacing. */
#define COL_GAP(w) ((w) > 0 ? BOX_SPACING : 0)
#define COLS_FIXED (COL_CPU_W + COL_MEM_W + COL_END_W \
                    + COL_GAP(COL_CPU_W) + COL_GAP(COL_MEM_W) + COL_GAP(COL_END_W))
#define ROW_INNER_W (ROW_W - ROW_PAD_L - ROW_PAD_R)
#define ROW_INFO_W (ROW_INNER_W - COLS_FIXED)
#define ROW_CPU_R (ROW_PAD_L + ROW_INFO_W + COL_GAP(COL_CPU_W) + COL_CPU_W)
#define ROW_MEM_R (ROW_CPU_R + COL_GAP(COL_MEM_W) + COL_MEM_W)
#define ROW_BTN_X (ROW_MEM_R + COL_GAP(COL_END_W))
/* The header spans the full content width - it is not inside the scroller -
   so its columns sit slightly right of the rows'. */
#define HDR_INNER_W (CONTENT_W - ROW_PAD_L - ROW_PAD_R)
#define HDR_NAME_W (HDR_INNER_W - COLS_FIXED)
#define HDR_CPU_R (ROW_PAD_L + HDR_NAME_W + COL_GAP(COL_CPU_W) + COL_CPU_W)
#define HDR_MEM_R (HDR_CPU_R + COL_GAP(COL_MEM_W) + COL_MEM_W)

#define ATLAS 1024
#define FIRST 32
#define LAST  127
#define DOT   (LAST - FIRST + 1)
#define NGLYPH (DOT + 1)
/* The scrollbar column sits between the rows and the content edge. */
#define SBAR_GRAB_L (SIDE_MARGIN + ROW_W)
#define SBAR_GRAB_R (W - SIDE_MARGIN)
#define SBAR_TROUGH_INSET 3
#define SBAR_MIN_THUMB 36
/* Touchpads report small smooth deltas; wheels report notches. Only the
   touchpad gets the gain, or wheel clicks would overshoot. */
#define TRACKPAD_SCROLL_GAIN 1.5f
#define CURSOR_BASE_SIZE 24
#define MAXROWS 512

/* A row is a title over a subtitle, up to two right-aligned columns and one
   action button. processes fills all of it; bluetooth/wifi leave the numeric
   columns empty and vary the button's label and style per row. */
enum {
    PG_SUB_ACCENT   = 1u << 0,   /* subtitle in the accent colour */
    PG_ACTION_OFF   = 1u << 1,   /* button drawn disabled, not clickable */
    PG_ACTION_ALT   = 1u << 2,   /* button in the "connected" style */
    PG_VALUE_BUSY   = 1u << 3,
    PG_VALUE_HOT    = 1u << 4,
};
typedef struct {
    char title[64];
    char subtitle[96];
    char value[32];
    char meta[32];
    char action[24];
    int  id;                     /* pid, or the caller's own row id */
    unsigned flags;
} Row;
static Row rows[MAXROWS];
static int n_rows = 0, clicks = 0, keys_seen = 0;
static void (*click_cb)(int pid, void *user) = NULL;
static void *click_user = NULL;

static struct wl_display *dpy; static struct wl_compositor *comp;
static struct wl_surface *surf; static struct zwlr_layer_shell_v1 *lshell;
static struct zwlr_layer_surface_v1 *layer_surface;
static struct wp_viewporter *vper; static struct wp_fractional_scale_manager_v1 *fsm;
static struct wp_viewport *vport; static struct wl_egl_window *ew;
static int configured = 0, running = 1;
static float S = 1.0f;

typedef struct { float ax, bw, bh, bl, bt, u0, v0, u1, v1; } Glyph;
/* One texture holds every face the popup uses; GTK styles each column with a
   different family/size/weight, so matching it needs all of them. */
enum { F_NAME, F_PID, F_CPU, F_MEM, F_SMALL, F_ICON, F_COUNT };
#define MAX_ICONS 16
/* Layout metrics are taken at scale 1, hinted the way FreeType hints them,
   because GTK3 has no fractional-scale support: it lays out and rasterises at
   1x and lets the compositor upscale. Matching its geometry therefore means
   matching its 1x metrics. Glyphs are still rasterised at device resolution,
   so this popup's text is sharper than the GTK original rather than a blurry
   upscale - the one place a pixel-exact match is neither possible nor wanted. */
typedef struct {
    Glyph g[NGLYPH];        /* device-resolution raster */
    float adv[NGLYPH];      /* logical advance, as GTK would lay it out */
    float ascent, descent;  /* logical, 1x-hinted */
} Font;
/* Icons share one slot: same raster/advance layout, keyed by index. */
static Glyph icon_g[MAX_ICONS];
static float icon_adv[MAX_ICONS];
static Font fonts[F_COUNT];
static GLuint g_atlas = 0, g_prog, g_vbo;
static GLint u_res, a_pos, a_uv, a_col;

/* ---- seat: pointer + keyboard ------------------------------------------ */
static struct wl_seat *seat; static struct wl_pointer *ptr; static struct wl_keyboard *kbd;
static struct wl_shm *shm;
static uint32_t lshell_ver = 1;
static struct wl_cursor_theme *ctheme; static struct wl_cursor *cursor;
static struct wl_surface *cursor_surf; static int cursor_scale = 1;
static uint32_t enter_serial = 0;
static uint32_t axis_src = WL_POINTER_AXIS_SOURCE_WHEEL;
static struct xkb_context *xkb_ctx; static struct xkb_keymap *xkb_map; static struct xkb_state *xkb_st;

static double px_l = -1, py_l = -1;      /* pointer, logical coords */
static int hover_row = -1, hover_btn = 0, press_row = -1;
static int hover_bar = 0, dragging = 0;
static float drag_grab_dy = 0;           /* grab point inside the thumb */
static float scroll = 0, velocity = 0;
/* What the user last asked for, kept apart from the clamped view. A list that
   briefly shrinks (a bluetooth scan dropping a device for one refresh) would
   otherwise clamp `scroll` to 0 and lose the position for good -- the list
   grows back but the view stays at the top. */
static float scroll_want = 0;
static int dirty = 1, frame_pending = 0;
static double axis_accum = 0;

static float scroll_max(void);
static int axis_tracing(void);
static float text_w(int f, const char *s);
static void set_scroll(float v);

/* A Wayland client owns its cursor: without wl_pointer_set_cursor the pointer
   keeps whatever image the previously entered surface set (an I-beam, if you
   came from a terminal). */
static void load_cursor(void){
    if(!shm || !comp) return;
    int want = (int)(S + 0.999f);            /* buffer scale must be integral */
    if(want < 1) want = 1;
    if(ctheme && want == cursor_scale) return;
    cursor_scale = want;
    const char *env_size = getenv("XCURSOR_SIZE");
    int size = (env_size ? atoi(env_size) : CURSOR_BASE_SIZE) * cursor_scale;
    if(size <= 0) size = CURSOR_BASE_SIZE * cursor_scale;
    if(ctheme) wl_cursor_theme_destroy(ctheme);
    ctheme = wl_cursor_theme_load(getenv("XCURSOR_THEME"), size, shm);
    cursor = NULL;
    if(ctheme){
        cursor = wl_cursor_theme_get_cursor(ctheme, "default");
        if(!cursor) cursor = wl_cursor_theme_get_cursor(ctheme, "left_ptr");
    }
    if(!cursor_surf) cursor_surf = wl_compositor_create_surface(comp);
}
static void apply_cursor(uint32_t serial){
    if(!ptr) return;
    load_cursor();
    if(!cursor || !cursor_surf || cursor->image_count == 0) return;
    struct wl_cursor_image *img = cursor->images[0];
    struct wl_buffer *buf = wl_cursor_image_get_buffer(img);
    if(!buf) return;
    wl_surface_set_buffer_scale(cursor_surf, cursor_scale);
    wl_surface_attach(cursor_surf, buf, 0, 0);
    wl_surface_damage_buffer(cursor_surf, 0, 0, img->width, img->height);
    wl_surface_commit(cursor_surf);
    wl_pointer_set_cursor(ptr, serial, cursor_surf,
                          img->hotspot_x / cursor_scale,
                          img->hotspot_y / cursor_scale);
}
static void mark_dirty(void){ dirty = 1; }

/* Thumb height is independent of position; height 0 means "nothing to
   scroll, no scrollbar". */
/* GTK sizes a button to its label plus padding; processes instead gives every
   row the same 56px column. Both shapes come out of here. */
static float button_w(const Row *r){
    if(!r->action[0]) return 0;
    if(!BTN_AUTO) return COL_END_W;
    float w = text_w(F_SMALL, r->action) + BTN_PAD * 2;
    return w < 24 ? 24 : w;
}
static float button_x(const Row *r){
    if(BTN_AUTO) return SIDE_MARGIN + ROW_W - ROW_PAD_R - button_w(r);
    return SIDE_MARGIN + ROW_BTN_X;
}
static int scrollbar_thumb(float *ty, float *th){
    float m = scroll_max();
    if(m <= 0 || n_rows <= 0) return 0;
    float track = LIST_H - SBAR_TROUGH_INSET * 2;
    float h = track * (float)LIST_H / (n_rows * ROW_PITCH);
    if(h < SBAR_MIN_THUMB) h = SBAR_MIN_THUMB;
    if(h > track) h = track;
    *th = h;
    *ty = LIST_TOP + SBAR_TROUGH_INSET + (track - h) * (scroll / m);
    return 1;
}
/* Map a grabbed pointer position back onto the scroll range. */
static void scroll_from_pointer(void){
    float ty, th;
    if(!scrollbar_thumb(&ty, &th)) return;
    float track = LIST_H - SBAR_TROUGH_INSET * 2 - th;
    float m = scroll_max();
    set_scroll(track > 0
        ? ((float)(py_l - drag_grab_dy - LIST_TOP - SBAR_TROUGH_INSET) / track) * m
        : 0);
    mark_dirty();
}
static int over_scrollbar(void){
    float ty, th;
    if(!scrollbar_thumb(&ty, &th)) return 0;
    return px_l >= SBAR_GRAB_L && px_l <= SBAR_GRAB_R
        && py_l >= LIST_TOP && py_l < LIST_TOP + LIST_H;
}
static void hit_test(void){
    int old_row = hover_row, old_btn = hover_btn, old_bar = hover_bar;
    hover_row = -1; hover_btn = 0;
    hover_bar = dragging || over_scrollbar();
    /* The scrollbar sits over the rows; while it has the pointer the rows
       must not also light up. */
    if(!hover_bar && px_l >= 0 && py_l >= LIST_TOP && py_l < LIST_TOP + LIST_H){
        int idx = (int)((py_l - LIST_TOP + scroll) / ROW_PITCH);
        if(idx >= 0 && idx < n_rows){
            hover_row = idx;
            /* Was hardcoded to W-70..W-14, which stopped matching the drawn
               button when the layout was aligned to GTK's box model. */
            const Row *r = &rows[idx];
            double bx = button_x(r), bw_ = button_w(r);
            hover_btn = bw_ > 0 && !(r->flags & PG_ACTION_OFF)
                     && px_l >= bx && px_l <= bx + bw_;
        }
    }
    if(hover_row != old_row || hover_btn != old_btn || hover_bar != old_bar)
        mark_dirty();
}
static void p_enter(void*d,struct wl_pointer*p,uint32_t s,struct wl_surface*sf,
                    wl_fixed_t x,wl_fixed_t y){
    enter_serial = s;
    px_l = wl_fixed_to_double(x); py_l = wl_fixed_to_double(y);
    apply_cursor(s);
    hit_test();
}
static void p_leave(void*d,struct wl_pointer*p,uint32_t s,struct wl_surface*sf){
    px_l = py_l = -1; hit_test();
}
static void p_motion(void*d,struct wl_pointer*p,uint32_t t,wl_fixed_t x,wl_fixed_t y){
    px_l = wl_fixed_to_double(x); py_l = wl_fixed_to_double(y);
    /* The implicit pointer grab keeps motion coming while the button is held,
       so a drag survives the pointer leaving the thumb (or the surface). */
    if(axis_tracing()) fprintf(stderr,"popupgpu: MOTION (%.1f,%.1f) dragging=%d scroll=%.1f\n",
                               px_l,py_l,dragging,scroll);
    if(dragging) scroll_from_pointer();
    hit_test();
}
static void p_button(void*d,struct wl_pointer*p,uint32_t ser,uint32_t t,
                     uint32_t button,uint32_t state){
    if(axis_tracing()) fprintf(stderr,"popupgpu: BTN %u state=%u at (%.1f,%.1f) "
        "over_bar=%d dragging=%d\n",button,state,px_l,py_l,over_scrollbar(),dragging);
    if(button != BTN_LEFT) return;
    if(state == WL_POINTER_BUTTON_STATE_PRESSED){
        velocity = 0;                       /* touching the list stops a fling */
        if(over_scrollbar()){
            float ty, th;
            scrollbar_thumb(&ty, &th);
            if(py_l >= ty && py_l < ty + th){
                drag_grab_dy = (float)(py_l - ty);   /* grab where clicked */
            } else {
                drag_grab_dy = th / 2.0f;            /* trough: centre and go */
                scroll_from_pointer();
            }
            dragging = 1; press_row = -1;
            hit_test(); mark_dirty();
            return;
        }
        press_row = (hover_row >= 0 && hover_btn) ? hover_row : -1;
    } else {
        if(dragging){
            dragging = 0; press_row = -1;
            hit_test(); mark_dirty();
            return;
        }
        if(press_row >= 0 && press_row == hover_row && hover_btn){
            clicks++;
            if(click_cb) click_cb(rows[press_row].id, click_user);
            else { for(int i=press_row;i<n_rows-1;i++) rows[i]=rows[i+1]; n_rows--; }
        }
        press_row = -1;
    }
    mark_dirty();
}
/* POPUPGPU_DEBUG_INPUT=1 traces pointer events (axis, buttons, motion); there is no way to inject a
   wl_pointer axis event from a script on this setup, so this is how a real
   scroll gets observed. */
static int dbg_axis = -1;
static int axis_tracing(void){
    if(dbg_axis < 0) dbg_axis = getenv("POPUPGPU_DEBUG_INPUT") ? 1 : 0;
    return dbg_axis;
}
static void p_axis(void*d,struct wl_pointer*p,uint32_t t,uint32_t axis,wl_fixed_t val){
    if(axis_tracing()) fprintf(stderr,"popupgpu: AXIS axis=%u value=%.2f\n",
                               axis, wl_fixed_to_double(val));
    if(axis != WL_POINTER_AXIS_VERTICAL_SCROLL) return;
    double dv = wl_fixed_to_double(val);
    if(axis_src == WL_POINTER_AXIS_SOURCE_FINGER ||
       axis_src == WL_POINTER_AXIS_SOURCE_CONTINUOUS)
        dv *= TRACKPAD_SCROLL_GAIN;
    axis_accum += dv;
    velocity += dv * 6.0;                   /* feed the fling */
    if(velocity >  6000) velocity =  6000;
    if(velocity < -6000) velocity = -6000;
}
static void p_frame(void*d,struct wl_pointer*p){
    if(axis_accum != 0){
        float before = scroll;
        set_scroll(scroll + axis_accum);
        if(scroll == before) velocity = 0;      /* hit an end */
        axis_accum = 0; hit_test(); mark_dirty();
    }
}
/* libwayland calls every listener slot the negotiated version can emit, and
   aborts on a NULL one. wl_seat is bound at v5, which emits axis_source,
   axis_stop and axis_discrete on every scroll — leaving those NULL crashed
   the client (and popupd with it) the moment a real scroll arrived. Fill the
   whole struct, including slots newer versions would use. */
static void p_axis_source(void*d,struct wl_pointer*p,uint32_t source){
    if(axis_tracing()) fprintf(stderr,"popupgpu: AXIS_SOURCE %u\n",source);
    axis_src = source;
}
static void p_axis_stop(void*d,struct wl_pointer*p,uint32_t t,uint32_t axis){
    /* A wheel stops dead; lifting a finger hands off to the kinetic fling. */
    if(axis_src == WL_POINTER_AXIS_SOURCE_WHEEL) velocity = 0;
}
static void p_axis_discrete(void*d,struct wl_pointer*p,uint32_t axis,int32_t dis){}
static void p_axis_v120(void*d,struct wl_pointer*p,uint32_t axis,int32_t v120){}
static void p_axis_dir(void*d,struct wl_pointer*p,uint32_t axis,uint32_t dir){}
static void p_warp(void*d,struct wl_pointer*p,wl_fixed_t x,wl_fixed_t y){}

static const struct wl_pointer_listener ptr_l = {
    .enter = p_enter, .leave = p_leave, .motion = p_motion, .button = p_button,
    .axis = p_axis, .frame = p_frame,
    .axis_source = p_axis_source, .axis_stop = p_axis_stop,
    .axis_discrete = p_axis_discrete, .axis_value120 = p_axis_v120,
    .axis_relative_direction = p_axis_dir, .warp = p_warp,
};
static void k_keymap(void*d,struct wl_keyboard*k,uint32_t fmt,int32_t fd,uint32_t size){
    if(fmt != WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1){ close(fd); return; }
    char *map = mmap(NULL,size,PROT_READ,MAP_PRIVATE,fd,0);
    if(map == MAP_FAILED){ close(fd); return; }
    if(!xkb_ctx) xkb_ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if(xkb_st) xkb_state_unref(xkb_st);
    if(xkb_map) xkb_keymap_unref(xkb_map);
    xkb_map = xkb_keymap_new_from_string(xkb_ctx,map,XKB_KEYMAP_FORMAT_TEXT_V1,
                                         XKB_KEYMAP_COMPILE_NO_FLAGS);
    xkb_st = xkb_map ? xkb_state_new(xkb_map) : NULL;
    munmap(map,size); close(fd);
}
static void k_enter(void*d,struct wl_keyboard*k,uint32_t s,struct wl_surface*sf,struct wl_array*keys){}
static void k_leave(void*d,struct wl_keyboard*k,uint32_t s,struct wl_surface*sf){}
static void k_key(void*d,struct wl_keyboard*k,uint32_t ser,uint32_t t,
                  uint32_t key,uint32_t state){
    if(state != WL_KEYBOARD_KEY_STATE_PRESSED || !xkb_st) return;
    xkb_keysym_t sym = xkb_state_key_get_one_sym(xkb_st, key + 8);
    if(sym == XKB_KEY_Escape) running = 0;
    else if(sym == XKB_KEY_Page_Down){ set_scroll(scroll + LIST_H); velocity = 0; }
    else if(sym == XKB_KEY_Page_Up){   set_scroll(scroll - LIST_H); velocity = 0; }
    else if(sym == XKB_KEY_Home){ set_scroll(0); velocity = 0; }
    else if(sym == XKB_KEY_End){  set_scroll(scroll_max()); velocity = 0; }
    else return;
    keys_seen++; hit_test(); mark_dirty();
}
static void k_mods(void*d,struct wl_keyboard*k,uint32_t ser,uint32_t dep,
                   uint32_t lat,uint32_t lock,uint32_t grp){
    if(xkb_st) xkb_state_update_mask(xkb_st,dep,lat,lock,0,0,grp);
}
static void k_repeat(void*d,struct wl_keyboard*k,int32_t rate,int32_t delay){}
static const struct wl_keyboard_listener kbd_l = {
    .keymap = k_keymap, .enter = k_enter, .leave = k_leave, .key = k_key,
    .modifiers = k_mods, .repeat_info = k_repeat,
};
static void seat_caps(void*d,struct wl_seat*s,uint32_t caps){
    if((caps & WL_SEAT_CAPABILITY_POINTER) && !ptr){
        ptr = wl_seat_get_pointer(s); wl_pointer_add_listener(ptr,&ptr_l,NULL);
    }
    if((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !kbd){
        kbd = wl_seat_get_keyboard(s); wl_keyboard_add_listener(kbd,&kbd_l,NULL);
    }
}
static void seat_name(void*d,struct wl_seat*s,const char*n){}
static const struct wl_seat_listener seat_l = { seat_caps, seat_name };

static float scroll_max(void){
    float m = n_rows * ROW_PITCH - ROW_SPACING - LIST_H;
    return m > 0 ? m : 0;
}
/* Single place that moves the view: clamps for display, remembers intent. */
static void set_scroll(float v){
    float m = scroll_max();
    scroll_want = v < 0 ? 0 : v;
    scroll = scroll_want > m ? m : scroll_want;
}
/* ---- glyph atlas ------------------------------------------------------- */
static char *font_path(const char *name){
    FcInit(); FcPattern *pat=FcNameParse((const FcChar8*)name);
    FcConfigSubstitute(NULL,pat,FcMatchPattern); FcDefaultSubstitute(pat);
    FcResult res; FcPattern *m=FcFontMatch(NULL,pat,&res);
    FcChar8 *file=NULL; static char out[512];
    if(m && FcPatternGetString(m,FC_FILE,0,&file)==FcResultMatch)
        snprintf(out,sizeof out,"%s",(char*)file);
    FcPatternDestroy(pat); if(m) FcPatternDestroy(m);
    return out;
}
/* Pack every face into one atlas. Specs mirror the GTK CSS:
     .proc-name  600 10px Adwaita Sans      .proc-pid   9px  Adwaita Mono
     .proc-cpu   600 10px Adwaita Mono      .proc-mem  10px  Adwaita Mono
     .col-head / button.end  600 9px Adwaita Sans                        */
static struct { char pattern[64]; int px; int weight; } FONT_SPEC[F_COUNT] = {
    [F_NAME]  = { "Adwaita Sans",                 10, 600 },
    [F_PID]   = { "Adwaita Mono",                  9, 400 },
    [F_CPU]   = { "Adwaita Mono:weight=semibold", 10, 600 },
    [F_MEM]   = { "Adwaita Mono",                 10, 400 },
    [F_SMALL] = { "Adwaita Sans",                  9, 600 },
    [F_ICON]  = { "Symbols Nerd Font",            10, 400 },
};
/* Codepoints outside ASCII that the popup needs (status icons and the like).
   Registered before pg_open so they land in the atlas with everything else. */
static uint32_t icon_cp[MAX_ICONS];
static int n_icons = 0;
/* AdwaitaSans-Regular.ttf is a variable font: fontconfig hands back the same
   file for every weight, so asking it for semibold silently yields Regular.
   The weight has to be set on the 'wght' axis instead. Adwaita Mono is not
   variable - it ships discrete files - so fontconfig resolves that one. */
static void set_variable_weight(FT_Library ft, FT_Face face, int weight){
    if(!(face->face_flags & FT_FACE_FLAG_MULTIPLE_MASTERS)) return;
    FT_MM_Var *mm = NULL;
    if(FT_Get_MM_Var(face, &mm) || !mm) return;
    FT_Fixed coords[16];
    FT_UInt n = mm->num_axis < 16 ? mm->num_axis : 16;
    for(FT_UInt i=0; i<n; i++){
        coords[i] = mm->axis[i].def;
        if(mm->axis[i].tag == FT_MAKE_TAG('w','g','h','t'))
            coords[i] = (FT_Fixed)weight << 16;
    }
    FT_Set_Var_Design_Coordinates(face, n, coords);
    FT_Done_MM_Var(ft, mm);
}
static void build_atlas(void){
    FT_Library ft; FT_Init_FreeType(&ft);
    unsigned char *buf = calloc(ATLAS*ATLAS, 1);
    int x=1, y=1, rowh=0;
    for(int f=0; f<F_COUNT; f++){
        FT_Face face;
        if(FT_New_Face(ft, font_path(FONT_SPEC[f].pattern), 0, &face)){
            fprintf(stderr,"popupgpu: font load failed: %s\n", FONT_SPEC[f].pattern);
            continue;
        }
        /* Fractional size: at scale 1.5 a 9px font is 13.5 device px, and
           rounding that to 14 makes every glyph a pixel too tall. */
        /* Pass 1: metrics + advances at 1x, matching GTK's layout. */
        FT_Set_Char_Size(face, 0, (FT_F26Dot6)(FONT_SPEC[f].px * 64), 72, 72);
        set_variable_weight(ft, face, FONT_SPEC[f].weight);
        fonts[f].ascent  = face->size->metrics.ascender / 64.0f;
        fonts[f].descent = -face->size->metrics.descender / 64.0f;
        for(int i=0;i<NGLYPH;i++){
            unsigned long cp = (i==DOT) ? 0x00B7 : (unsigned long)(FIRST+i);
            /* Unhinted (fractional) advance: hinted ones round up per glyph,
               which accumulates into visibly wider runs than Pango lays out. */
            fonts[f].adv[i] = FT_Load_Char(face, cp, FT_LOAD_NO_HINTING)
                            ? 0 : face->glyph->linearHoriAdvance / 65536.0f;
        }
        /* Pass 2: rasterise at device resolution. */
        FT_F26Dot6 size = (FT_F26Dot6)(FONT_SPEC[f].px * S * 64.0f + 0.5f);
        FT_Set_Char_Size(face, 0, size, 72, 72);
        set_variable_weight(ft, face, FONT_SPEC[f].weight);
        if(getenv("POPUPGPU_DEBUG_FONT"))
            fprintf(stderr,"popupgpu: font[%d] %-32s -> %s  em=%.2f asc=%.2f desc=%.2f\n",
                    f, FONT_SPEC[f].pattern, font_path(FONT_SPEC[f].pattern),
                    FONT_SPEC[f].px*S, fonts[f].ascent, fonts[f].descent);
        for(int i=0;i<NGLYPH;i++){
            unsigned long cp = (i==DOT) ? 0x00B7 : (unsigned long)(FIRST+i);
            if(FT_Load_Char(face, cp, FT_LOAD_RENDER)) continue;
            FT_GlyphSlot sl = face->glyph;
            int bw = sl->bitmap.width, bh = sl->bitmap.rows;
            if(x+bw+1 >= ATLAS){ x=1; y+=rowh+1; rowh=0; }
            for(int r=0;r<bh;r++)
                memcpy(buf+(y+r)*ATLAS+x, sl->bitmap.buffer+r*sl->bitmap.pitch, bw);
            fonts[f].g[i] = (Glyph){ sl->advance.x/64.0f, bw, bh,
                sl->bitmap_left, sl->bitmap_top,
                x/(float)ATLAS, y/(float)ATLAS,
                (x+bw)/(float)ATLAS, (y+bh)/(float)ATLAS };
            x += bw+1; if(bh>rowh) rowh=bh;
        }
        FT_Done_Face(face);
    }
    /* Status icons live in the Nerd Font's private-use area, so they are
       rasterised from their own face into the same atlas. */
    if(n_icons > 0){
        FT_Face face;
        if(!FT_New_Face(ft, font_path(FONT_SPEC[F_ICON].pattern), 0, &face)){
            FT_Set_Char_Size(face, 0, (FT_F26Dot6)(FONT_SPEC[F_ICON].px * 64), 72, 72);
            for(int i=0;i<n_icons;i++)
                icon_adv[i] = FT_Load_Char(face, icon_cp[i], FT_LOAD_NO_HINTING)
                            ? 0 : face->glyph->linearHoriAdvance / 65536.0f;
            FT_Set_Char_Size(face, 0,
                (FT_F26Dot6)(FONT_SPEC[F_ICON].px * S * 64.0f + 0.5f), 72, 72);
            for(int i=0;i<n_icons;i++){
                if(FT_Load_Char(face, icon_cp[i], FT_LOAD_RENDER)) continue;
                FT_GlyphSlot sl = face->glyph;
                int gw = sl->bitmap.width, gh = sl->bitmap.rows;
                if(x+gw+1 >= ATLAS){ x=1; y+=rowh+1; rowh=0; }
                for(int r=0;r<gh;r++)
                    memcpy(buf+(y+r)*ATLAS+x, sl->bitmap.buffer+r*sl->bitmap.pitch, gw);
                icon_g[i] = (Glyph){ sl->advance.x/64.0f, gw, gh,
                    sl->bitmap_left, sl->bitmap_top,
                    x/(float)ATLAS, y/(float)ATLAS,
                    (x+gw)/(float)ATLAS, (y+gh)/(float)ATLAS };
                x += gw+1; if(gh>rowh) rowh=gh;
            }
            FT_Done_Face(face);
        }
    }
    if(g_atlas) glDeleteTextures(1,&g_atlas);
    glGenTextures(1,&g_atlas); glBindTexture(GL_TEXTURE_2D,g_atlas);
    glPixelStorei(GL_UNPACK_ALIGNMENT,1);
    glTexImage2D(GL_TEXTURE_2D,0,GL_ALPHA,ATLAS,ATLAS,0,GL_ALPHA,GL_UNSIGNED_BYTE,buf);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
    free(buf); FT_Done_FreeType(ft);
}
static const char *VS=
"attribute vec2 pos; attribute vec2 uv; attribute vec4 col;\n"
"uniform vec2 res; varying vec2 v_uv; varying vec4 v_col;\n"
"void main(){ v_uv=uv; v_col=col;\n"
" gl_Position=vec4(pos.x/res.x*2.0-1.0, 1.0-pos.y/res.y*2.0, 0.0, 1.0); }\n";
static const char *FS=
"precision mediump float; varying vec2 v_uv; varying vec4 v_col;\n"
"uniform sampler2D tex;\n"
"void main(){ float a = v_uv.x<0.0 ? 1.0 : texture2D(tex,v_uv).a;\n"
" gl_FragColor=vec4(v_col.rgb, v_col.a*a); }\n";
static GLuint sh(GLenum t,const char*s){
    GLuint o=glCreateShader(t); glShaderSource(o,1,&s,NULL); glCompileShader(o);
    GLint ok; glGetShaderiv(o,GL_COMPILE_STATUS,&ok);
    if(!ok){ char g[1024]; glGetShaderInfoLog(o,1024,NULL,g); fprintf(stderr,"shader: %s\n",g); exit(1);} 
    return o;
}
#define MAXV 60000
static float vbuf[MAXV*8]; static int nv=0;
static void push(float x,float y,float u,float v,float*c){
    if(nv>=MAXV) return;
    float*p=vbuf+nv*8;
    p[0]=x;p[1]=y;p[2]=u;p[3]=v;p[4]=c[0];p[5]=c[1];p[6]=c[2];p[7]=c[3]; nv++;
}
static void rect(float x,float y,float w,float h,float*c){
    x*=S;y*=S;w*=S;h*=S;
    push(x,y,-1,-1,c); push(x+w,y,-1,-1,c); push(x,y+h,-1,-1,c);
    push(x+w,y,-1,-1,c); push(x+w,y+h,-1,-1,c); push(x,y+h,-1,-1,c);
}
/* Text is positioned by baseline, like Pango, so column metrics match. */
/* Decode one UTF-8 scalar. Returns bytes consumed; *cp is the codepoint. */
static int utf8_next(const unsigned char *p, uint32_t *cp){
    if(p[0] < 0x80){ *cp = p[0]; return 1; }
    if((p[0] & 0xE0) == 0xC0 && (p[1] & 0xC0) == 0x80){
        *cp = ((uint32_t)(p[0] & 0x1F) << 6) | (p[1] & 0x3F); return 2;
    }
    if((p[0] & 0xF0) == 0xE0 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80){
        *cp = ((uint32_t)(p[0] & 0x0F) << 12) | ((uint32_t)(p[1] & 0x3F) << 6)
            | (p[2] & 0x3F); return 3;
    }
    if((p[0] & 0xF8) == 0xF0 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80
       && (p[3] & 0xC0) == 0x80){
        *cp = ((uint32_t)(p[0] & 0x07) << 18) | ((uint32_t)(p[1] & 0x3F) << 12)
            | ((uint32_t)(p[2] & 0x3F) << 6) | (p[3] & 0x3F); return 4;
    }
    *cp = 0xFFFD; return 1;
}
/* Resolve a codepoint to its glyph + logical advance, in the text font or,
   for a registered icon, in the icon face. Returns 0 if unrenderable. */
static int glyph_for(int f, uint32_t cp, const Glyph **g, float *adv){
    if(cp >= FIRST && cp < LAST){
        *g = &fonts[f].g[cp - FIRST]; *adv = fonts[f].adv[cp - FIRST]; return 1;
    }
    if(cp == 0x00B7){ *g = &fonts[f].g[DOT]; *adv = fonts[f].adv[DOT]; return 1; }
    for(int i=0;i<n_icons;i++)
        if(icon_cp[i] == cp){ *g = &icon_g[i]; *adv = icon_adv[i]; return 1; }
    return 0;
}
static float text_w(int f,const char*s){
    float w=0; uint32_t cp;
    for(const unsigned char*p=(const unsigned char*)s;*p;){
        p += utf8_next(p,&cp);
        const Glyph *g; float a;
        if(glyph_for(f,cp,&g,&a)) w += a;
    }
    return w;
}
static void text_at(int f,float x,float baseline,const char*s,float*c){
    float px = x*S, py = baseline*S; uint32_t cp;
    for(const unsigned char*p=(const unsigned char*)s;*p;){
        p += utf8_next(p,&cp);
        const Glyph *g; float a;
        if(!glyph_for(f,cp,&g,&a)) continue;
        float x0=px+g->bl, y0=py-g->bt, w=g->bw, h=g->bh;
        if(w>0&&h>0){
            push(x0,y0,g->u0,g->v0,c);     push(x0+w,y0,g->u1,g->v0,c);
            push(x0,y0+h,g->u0,g->v1,c);   push(x0+w,y0,g->u1,g->v0,c);
            push(x0+w,y0+h,g->u1,g->v1,c); push(x0,y0+h,g->u0,g->v1,c);
        }
        px += a * S;
    }
}
/* Draw truncated with an ellipsis when it will not fit, the way a GTK label
   with ellipsize=END does. */
static void text_clipped(int f,float x,float baseline,const char*s,float*c,float max_w){
    if(max_w <= 0 || text_w(f,s) <= max_w){ text_at(f,x,baseline,s,c); return; }
    float ell = text_w(f,"...");
    char buf[192]; int n=0; float w=0; uint32_t cp;
    for(const unsigned char*p=(const unsigned char*)s;*p;){
        const unsigned char *start = p;
        int len = utf8_next(p,&cp); p += len;
        const Glyph *g; float a;
        if(!glyph_for(f,cp,&g,&a)) continue;
        if(w + a + ell > max_w) break;
        if(n + len >= (int)sizeof buf - 1) break;
        memcpy(buf+n, start, len); n += len; w += a;
    }
    buf[n] = 0;
    text_at(f,x,baseline,buf,c);
    text_at(f,x+w,baseline,"...",c);
}
static void text_right(int f,float right,float baseline,const char*s,float*c){
    text_at(f, right - text_w(f,s), baseline, s, c);
}
static float center_baseline(int f,float box_y,float box_h){
    float lh = fonts[f].ascent + fonts[f].descent;
    return box_y + (box_h - lh) / 2.0f + fonts[f].ascent;
}

/* ---- shapes ------------------------------------------------------------ */
#define ARC_SEGS 8
static void flush_batch(void);
static void rrect(float x,float y,float w,float h,float r,float*c){
    if(r*2 > h) r = h/2;
    if(r*2 > w) r = w/2;
    float cx[4]={x+w-r, x+w-r, x+r, x+r}, cy[4]={y+r, y+h-r, y+h-r, y+r};
    float a0[4]={-M_PI/2, 0, M_PI/2, M_PI};
    float pts[4*(ARC_SEGS+1)*2]; int n=0;
    for(int k=0;k<4;k++)
        for(int i=0;i<=ARC_SEGS;i++){
            float a = a0[k] + (M_PI/2) * i / ARC_SEGS;
            pts[n*2] = cx[k] + r*cosf(a); pts[n*2+1] = cy[k] + r*sinf(a); n++;
        }
    float mx = x+w/2, my = y+h/2;
    for(int i=0;i<n;i++){
        int j=(i+1)%n;
        push(mx*S,my*S,-1,-1,c);
        push(pts[i*2]*S,pts[i*2+1]*S,-1,-1,c);
        push(pts[j*2]*S,pts[j*2+1]*S,-1,-1,c);
    }
}
/* draw_attached_shell(): the body narrows from the bar via two concave arcs,
   so the top edge spans the full width while the body sits inset by the
   radius. x_edge() is that arc solved for x at a given y. */
static float shell_edge(float y){
    float d = y - (SHELL_TOP + SHELL_RADIUS);
    float t = SHELL_RADIUS*SHELL_RADIUS - d*d;
    return t > 0 ? sqrtf(t) : 0;
}
static void shell_contour(float *pts,int *out_n){
    int n=0;
    #define P(px,py) do{ pts[n*2]=(px); pts[n*2+1]=(py); n++; }while(0)
    for(int i=0;i<=ARC_SEGS*2;i++){            /* top-right concave */
        float a = -M_PI/2 - (M_PI/2)*i/(ARC_SEGS*2);
        P(W + SHELL_RADIUS*cosf(a), SHELL_TOP + SHELL_RADIUS + SHELL_RADIUS*sinf(a));
    }
    for(int i=0;i<=ARC_SEGS;i++){              /* bottom-right */
        float a = (M_PI/2)*i/ARC_SEGS;
        P(W - SHELL_RADIUS - SHELL_BOTTOM + SHELL_BOTTOM*cosf(a),
          H - SHELL_BOTTOM - 0.5f + SHELL_BOTTOM*sinf(a));
    }
    for(int i=0;i<=ARC_SEGS;i++){              /* bottom-left */
        float a = M_PI/2 + (M_PI/2)*i/ARC_SEGS;
        P(SHELL_RADIUS + SHELL_BOTTOM + SHELL_BOTTOM*cosf(a),
          H - SHELL_BOTTOM - 0.5f + SHELL_BOTTOM*sinf(a));
    }
    for(int i=0;i<=ARC_SEGS*2;i++){            /* top-left concave */
        float a = -(M_PI/2)*i/(ARC_SEGS*2);
        P(SHELL_RADIUS*cosf(a), SHELL_TOP + SHELL_RADIUS + SHELL_RADIUS*sinf(a));
    }
    #undef P
    *out_n = n;
}
static void stroke_polyline(float *pts,int n,float w,float*c){
    for(int i=0;i+1<n;i++){
        float x0=pts[i*2], y0=pts[i*2+1], x1=pts[(i+1)*2], y1=pts[(i+1)*2+1];
        float dx=x1-x0, dy=y1-y0, len=sqrtf(dx*dx+dy*dy);
        if(len < 1e-4f) continue;
        float nx=-dy/len*(w/2), ny=dx/len*(w/2);
        push((x0+nx)*S,(y0+ny)*S,-1,-1,c); push((x1+nx)*S,(y1+ny)*S,-1,-1,c);
        push((x0-nx)*S,(y0-ny)*S,-1,-1,c);
        push((x1+nx)*S,(y1+ny)*S,-1,-1,c); push((x1-nx)*S,(y1-ny)*S,-1,-1,c);
        push((x0-nx)*S,(y0-ny)*S,-1,-1,c);
    }
}
static void draw_shell(float *shell,float *border){
    /* Band under the bar: full width at the rule, narrowing to the body. */
    const int N = 24;
    for(int i=0;i<N;i++){
        float y0 = SHELL_TOP + SHELL_RADIUS*i/(float)N;
        float y1 = SHELL_TOP + SHELL_RADIUS*(i+1)/(float)N;
        /* shell_edge() already IS the inset from the outer edge: 0 at the bar
           (full width) growing to SHELL_RADIUS where the body begins. It was
           subtracted from the radius here, which mirrored the band vertically
           -- pinched at the bar, full width at the body. */
        float a0 = shell_edge(y0);
        float a1 = shell_edge(y1);
        push(a0*S,y0*S,-1,-1,shell);       push((W-a0)*S,y0*S,-1,-1,shell);
        push(a1*S,y1*S,-1,-1,shell);
        push((W-a0)*S,y0*S,-1,-1,shell);   push((W-a1)*S,y1*S,-1,-1,shell);
        push(a1*S,y1*S,-1,-1,shell);
    }
    /* Body below the band, with rounded bottom corners only. */
    float by = SHELL_TOP + SHELL_RADIUS;
    rrect(SHELL_RADIUS, by - SHELL_BOTTOM, W - SHELL_RADIUS*2,
          (H - 0.5f) - by + SHELL_BOTTOM, SHELL_BOTTOM, shell);
    /* The bridge straddles the bar rule so no blended sample shows through. */
    push(0,(SHELL_TOP-1.5f)*S,-1,-1,shell); push(W*S,(SHELL_TOP-1.5f)*S,-1,-1,shell);
    push(0,(SHELL_TOP+0.5f)*S,-1,-1,shell);
    push(W*S,(SHELL_TOP-1.5f)*S,-1,-1,shell); push(W*S,(SHELL_TOP+0.5f)*S,-1,-1,shell);
    push(0,(SHELL_TOP+0.5f)*S,-1,-1,shell);
    flush_batch();
    float pts[256]; int n;
    shell_contour(pts,&n);
    stroke_polyline(pts,n,1.0f,border);
    flush_batch();
}

/* ---- frame ------------------------------------------------------------- */
static long frames=0;
static int bw=0, bh=0; static float last_scale=0;  /* set by apply_scale */
static void apply_scale(void){
    last_scale=S; bw=(int)(W*S+0.5f); bh=(int)(H*S+0.5f);
    wl_egl_window_resize(ew,bw,bh,0,0);
    if(vport) wp_viewport_set_destination(vport,W,H);
    build_atlas();
    glBindTexture(GL_TEXTURE_2D,g_atlas);
    if(enter_serial) apply_cursor(enter_serial);
}
static void flush_batch(void){
    if(nv <= 0) return;
    glBufferData(GL_ARRAY_BUFFER,nv*8*sizeof(float),vbuf,GL_STREAM_DRAW);
    glVertexAttribPointer(a_pos,2,GL_FLOAT,GL_FALSE,32,(void*)0);
    glVertexAttribPointer(a_uv,2,GL_FLOAT,GL_FALSE,32,(void*)8);
    glVertexAttribPointer(a_col,4,GL_FLOAT,GL_FALSE,32,(void*)16);
    glDrawArrays(GL_TRIANGLES,0,nv);
    nv = 0;
}
static void render(void){
    if(S!=last_scale) apply_scale();
    /* Catppuccin Mocha, straight from the GTK stylesheets. */
    float shell[4]={0x31/255.f,0x32/255.f,0x44/255.f,1};
    float border[4]={0x58/255.f,0x5b/255.f,0x70/255.f,1};
    float rowbg[4]={0x1e/255.f,0x1e/255.f,0x2e/255.f,1};
    float headc[4]={0x89/255.f,0xb4/255.f,0xfa/255.f,1};
    float namec[4]={0xcd/255.f,0xd6/255.f,0xf4/255.f,1};
    float pidc[4]={0x7f/255.f,0x84/255.f,0x9c/255.f,1};
    float busyc[4]={0xf9/255.f,0xe2/255.f,0xaf/255.f,1};
    float hotc[4]={0xf3/255.f,0x8b/255.f,0xa8/255.f,1};
    float memc[4]={0xa6/255.f,0xad/255.f,0xc8/255.f,1};
    float btnbg[4]={0x45/255.f,0x47/255.f,0x5a/255.f,1};
    float btnhov[4]={0xf3/255.f,0x8b/255.f,0xa8/255.f,1};
    float btnfg[4]={0xf3/255.f,0x8b/255.f,0xa8/255.f,1};
    float btnfghov[4]={0x18/255.f,0x18/255.f,0x25/255.f,1};
    float okc[4]={0xa6/255.f,0xe3/255.f,0xa1/255.f,1};      /* connected */
    float altbg[4]={0x45/255.f,0x47/255.f,0x5a/255.f,1};
    float troughc[4]={0x1e/255.f,0x1e/255.f,0x2e/255.f,1};
    float sliderc[4]={0x45/255.f,0x47/255.f,0x5a/255.f,1};

    glViewport(0,0,bw,bh); glUniform2f(u_res,(float)bw,(float)bh);
    /* Transparent outside the shell: the rounded corners must show through. */
    glClearColor(0,0,0,0); glClear(GL_COLOR_BUFFER_BIT);
    glBindBuffer(GL_ARRAY_BUFFER,g_vbo);
    glDisable(GL_SCISSOR_TEST);
    nv=0;
    draw_shell(shell, border);

    /* Header: name left, CPU/Memory right-aligned in their columns, with the
       1px rule underneath (.proc-header border-bottom). */
    /* The border-bottom sits inside the header's 24px box. */
    if(SHOW_HEADER){
        float hb = center_baseline(F_SMALL, CONTENT_TOP, HEADER_H - HEADER_BORDER);
        text_at(F_SMALL, SIDE_MARGIN + ROW_PAD_L, hb, hdr_a, headc);
        if(COL_CPU_W > 0) text_right(F_SMALL, SIDE_MARGIN + HDR_CPU_R, hb, hdr_b, headc);
        if(COL_MEM_W > 0) text_right(F_SMALL, SIDE_MARGIN + HDR_MEM_R, hb, hdr_c, headc);
        rect(SIDE_MARGIN, CONTENT_TOP + HEADER_H, CONTENT_W, HEADER_BORDER, border);
    }
    flush_batch();

    glEnable(GL_SCISSOR_TEST);
    glScissor(0, (int)((H - (LIST_TOP + LIST_H)) * S + 0.5f),
              bw, (int)(LIST_H * S + 0.5f));
    int first=(int)(scroll/ROW_PITCH); if(first<0) first=0;
    int last=first+LIST_H/ROW_PITCH+2; if(last>n_rows) last=n_rows;
    float lh_name = fonts[F_NAME].ascent + fonts[F_NAME].descent;
    float lh_pid  = fonts[F_PID].ascent  + fonts[F_PID].descent;
    for(int i=first;i<last;i++){
        float y=LIST_TOP+i*ROW_PITCH-scroll;
        if(y+ROW_H<LIST_TOP||y>LIST_TOP+LIST_H) continue;
        rrect(SIDE_MARGIN, y, ROW_W, ROW_H, ROW_RADIUS, rowbg);

        Row *r = &rows[i];
        float btnw = button_w(r);
        int has_btn = btnw > 0;
        int disabled = (r->flags & PG_ACTION_OFF) != 0;
        int hovering = (i == hover_row && hover_btn);
        float bx = button_x(r), by = y + (ROW_H - BTN_H)/2;
        if(has_btn){
            float *bg = (hovering && !disabled) ? btnhov
                      : (r->flags & PG_ACTION_ALT) ? altbg : btnbg;
            rrect(bx, by, btnw, BTN_H, BTN_RADIUS, bg);
        }

        /* title over subtitle, the pair centred in the row like the GtkBox. */
        float top = y + (ROW_H - (lh_name + lh_pid)) / 2.0f;
        float tx = SIDE_MARGIN + ROW_PAD_L;
        float avail = (has_btn ? bx : SIDE_MARGIN + ROW_W - ROW_PAD_R) - tx - 8;
        if(!BTN_AUTO) avail = ROW_INFO_W;
        text_clipped(F_NAME, tx, top + fonts[F_NAME].ascent, r->title, namec, avail);
        if(r->subtitle[0])
            text_clipped(F_PID, tx, top + lh_name + fonts[F_PID].ascent,
                         r->subtitle, (r->flags & PG_SUB_ACCENT) ? okc : pidc,
                         avail);

        if(COL_CPU_W > 0 && r->value[0]){
            float *cc = (r->flags & PG_VALUE_HOT) ? hotc
                      : (r->flags & PG_VALUE_BUSY) ? busyc : namec;
            text_right(F_CPU, SIDE_MARGIN + ROW_CPU_R,
                       center_baseline(F_CPU,y,ROW_H), r->value, cc);
        }
        if(COL_MEM_W > 0 && r->meta[0])
            text_right(F_MEM, SIDE_MARGIN + ROW_MEM_R,
                       center_baseline(F_MEM,y,ROW_H), r->meta, memc);

        if(has_btn){
            float *fg = disabled ? pidc
                      : hovering ? btnfghov
                      : (r->flags & PG_ACTION_ALT) ? okc : btnfg;
            float tw = text_w(F_SMALL, r->action);
            text_at(F_SMALL, bx + (btnw - tw)/2,
                    center_baseline(F_SMALL,by,BTN_H), r->action, fg);
        }
    }
    flush_batch();
    glDisable(GL_SCISSOR_TEST);

    /* GTK scrollbar: inset trough with a bordered thumb. */
    float ty, th;
    if(scrollbar_thumb(&ty, &th)){
        rrect(SIDE_MARGIN + ROW_W + 2, LIST_TOP + 3, 12, LIST_H - 6, 8, troughc);
        rrect(SIDE_MARGIN + ROW_W + 3, ty, 10, th, 7, border);
        rrect(SIDE_MARGIN + ROW_W + 4, ty + 1, 8, th - 2, 6, sliderc);
        flush_batch();
    }
    frames++;
}
/* ---- library API ------------------------------------------------------- */
static struct wl_callback_listener frame_l;
static EGLDisplay ed = EGL_NO_DISPLAY; static EGLSurface es; static EGLContext ctx;

static void frame_done(void*d,struct wl_callback*cb,uint32_t t);
static void pg_tick(void);

static void frame_done(void*d,struct wl_callback*cb,uint32_t t){
    wl_callback_destroy(cb); frame_pending=0;
    if(fabsf(velocity) > 2.0f){
        float before = scroll;
        set_scroll(scroll + velocity/120.0f);
        velocity *= 0.93f;
        if(scroll == before) velocity = 0;      /* fling ran into an end */
        hit_test(); dirty=1;
    } else velocity=0;
    pg_tick();
}
static void pref_scale(void*d,struct wp_fractional_scale_v1*f,uint32_t s120){ S=s120/120.0f; dirty=1; }
static const struct wp_fractional_scale_v1_listener fs_l={pref_scale};
static void ls_cfg(void*d,struct zwlr_layer_surface_v1*ls,uint32_t ser,uint32_t w,uint32_t h){
    zwlr_layer_surface_v1_ack_configure(ls,ser); configured=1; dirty=1;
}
static void ls_closed(void*d,struct zwlr_layer_surface_v1*ls){ running=0; }
static const struct zwlr_layer_surface_v1_listener ls_l={ls_cfg,ls_closed};
static void reg(void*d,struct wl_registry*r,uint32_t id,const char*i,uint32_t v){
    if(!strcmp(i,"wl_compositor")) comp=wl_registry_bind(r,id,&wl_compositor_interface,4);
    else if(!strcmp(i,"zwlr_layer_shell_v1")){
        /* v4 is the first with ON_DEMAND keyboard interactivity; below that
           the only alternatives are EXCLUSIVE (steals every keystroke) and
           NONE. */
        lshell_ver = v < 4 ? v : 4;
        lshell=wl_registry_bind(r,id,&zwlr_layer_shell_v1_interface,lshell_ver);
    }
    else if(!strcmp(i,"wp_viewporter")) vper=wl_registry_bind(r,id,&wp_viewporter_interface,1);
    else if(!strcmp(i,"wp_fractional_scale_manager_v1")) fsm=wl_registry_bind(r,id,&wp_fractional_scale_manager_v1_interface,1);
    else if(!strcmp(i,"wl_shm")) shm=wl_registry_bind(r,id,&wl_shm_interface,1);
    else if(!strcmp(i,"wl_seat")){ seat=wl_registry_bind(r,id,&wl_seat_interface,5);
        wl_seat_add_listener(seat,&seat_l,NULL); }
}
static void regr(void*d,struct wl_registry*r,uint32_t n){}
static const struct wl_registry_listener reg_l={reg,regr};

static void pg_tick(void){
    /* No frame is submitted while one is already in flight, nor while the
       output is asleep - the compositor simply stops sending frame callbacks
       then, and rendering correctly idles until it wakes. */
    if(!configured || !dirty || frame_pending) return;
    struct wl_callback*cb=wl_surface_frame(surf);
    wl_callback_add_listener(cb,&frame_l,NULL);
    render(); dirty=0; frame_pending=1;
    eglSwapBuffers(ed,es);
}
/* public ---------------------------------------------------------------- */
int pg_open(const char *ns, int margin_top){
    dpy=wl_display_connect(NULL); if(!dpy) return -1;
    struct wl_registry*r=wl_display_get_registry(dpy);
    wl_registry_add_listener(r,&reg_l,NULL); wl_display_roundtrip(dpy);
    if(!lshell) return -2;
    frame_l.done = frame_done;
    surf=wl_compositor_create_surface(comp);
    struct zwlr_layer_surface_v1 *ls=zwlr_layer_shell_v1_get_layer_surface(
        lshell,surf,NULL,ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY,ns);
    layer_surface = ls;
    zwlr_layer_surface_v1_add_listener(ls,&ls_l,NULL);
    zwlr_layer_surface_v1_set_size(ls,W,H);
    zwlr_layer_surface_v1_set_anchor(ls,ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP);
    zwlr_layer_surface_v1_set_margin(ls,margin_top,0,0,0);
    /* ON_DEMAND: the popup takes keyboard focus only when clicked, so other
       windows stay typable while it is open. EXCLUSIVE would swallow
       everything; NONE would lose Escape. */
    zwlr_layer_surface_v1_set_keyboard_interactivity(ls,
        lshell_ver >= 4 ? ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_ON_DEMAND
                        : ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE);
    if(fsm){ struct wp_fractional_scale_v1*fs=
        wp_fractional_scale_manager_v1_get_fractional_scale(fsm,surf);
        wp_fractional_scale_v1_add_listener(fs,&fs_l,NULL); }
    fprintf(stderr,"popupgpu: layer-shell v%u, keyboard=%s, cursor=%s\n",
            lshell_ver, lshell_ver>=4 ? "on-demand" : "none(no v4)",
            shm ? "themed" : "NO wl_shm");
    if(vper) vport=wp_viewporter_get_viewport(vper,surf);
    wl_surface_commit(surf);
    while(!configured) wl_display_dispatch(dpy);

    ed=eglGetDisplay((EGLNativeDisplayType)dpy);
    eglInitialize(ed,NULL,NULL); eglBindAPI(EGL_OPENGL_ES_API);
    EGLint at[]={EGL_SURFACE_TYPE,EGL_WINDOW_BIT,EGL_RED_SIZE,8,EGL_GREEN_SIZE,8,
                 EGL_BLUE_SIZE,8,EGL_ALPHA_SIZE,8,EGL_RENDERABLE_TYPE,EGL_OPENGL_ES2_BIT,EGL_NONE};
    EGLConfig cfg; EGLint n; eglChooseConfig(ed,at,&cfg,1,&n);
    EGLint ca[]={EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};
    ctx=eglCreateContext(ed,cfg,EGL_NO_CONTEXT,ca);
    ew=wl_egl_window_create(surf,W,H);
    es=eglCreateWindowSurface(ed,cfg,(EGLNativeWindowType)ew,NULL);
    eglMakeCurrent(ed,es,es,ctx); eglSwapInterval(ed,1);
    g_prog=glCreateProgram();
    glAttachShader(g_prog,sh(GL_VERTEX_SHADER,VS));
    glAttachShader(g_prog,sh(GL_FRAGMENT_SHADER,FS));
    glLinkProgram(g_prog); glUseProgram(g_prog);
    u_res=glGetUniformLocation(g_prog,"res");
    a_pos=glGetAttribLocation(g_prog,"pos");
    a_uv=glGetAttribLocation(g_prog,"uv");
    a_col=glGetAttribLocation(g_prog,"col");
    glGenBuffers(1,&g_vbo); glBindBuffer(GL_ARRAY_BUFFER,g_vbo);
    glEnableVertexAttribArray(a_pos); glEnableVertexAttribArray(a_uv); glEnableVertexAttribArray(a_col);
    glEnable(GL_BLEND); glBlendFunc(GL_SRC_ALPHA,GL_ONE_MINUS_SRC_ALPHA);
    glUniform1i(glGetUniformLocation(g_prog,"tex"),0);
    glActiveTexture(GL_TEXTURE0);
    apply_scale();
    dirty=1; pg_tick();
    wl_display_flush(dpy);
    return 0;
}
int  pg_fd(void){ return wl_display_get_fd(dpy); }
int  pg_running(void){ return running; }
void pg_set_click_cb(void (*cb)(int,void*), void *u){ click_cb=cb; click_user=u; }
void pg_clear_rows(void){ n_rows=0; }
void pg_add_row(const char *title, const char *subtitle, const char *value,
                const char *meta, const char *action, int id, unsigned flags){
    if(n_rows >= MAXROWS) return;
    Row *r = &rows[n_rows++];
    snprintf(r->title,    sizeof r->title,    "%s", title    ? title    : "");
    snprintf(r->subtitle, sizeof r->subtitle, "%s", subtitle ? subtitle : "");
    snprintf(r->value,    sizeof r->value,    "%s", value    ? value    : "");
    snprintf(r->meta,     sizeof r->meta,     "%s", meta     ? meta     : "");
    snprintf(r->action,   sizeof r->action,   "%s", action   ? action   : "");
    r->id = id;
    r->flags = flags;
}
/* Call before pg_open(). A zero-width column is omitted entirely. */
void pg_set_layout(int w, int h, int row_h, int row_gap,
                   int col_value, int col_meta, int col_action, int show_header){
    W = w; H = h; ROW_H = row_h; ROW_SPACING = row_gap;
    COL_CPU_W = col_value; COL_MEM_W = col_meta; COL_END_W = col_action;
    SHOW_HEADER = show_header;
}
/* Style knobs that differ between popups. Call before pg_open(). */
void pg_set_style(int side_margin, float shell_radius, float row_radius,
                  float btn_radius, float btn_h, int btn_auto, int btn_pad){
    SIDE_MARGIN = side_margin; SHELL_RADIUS = shell_radius;
    ROW_RADIUS = row_radius; BTN_RADIUS = btn_radius; BTN_H = btn_h;
    BTN_AUTO = btn_auto; BTN_PAD = btn_pad;
}
void pg_set_font(int slot, const char *pattern, int px, int weight){
    if(slot < 0 || slot >= F_COUNT) return;
    snprintf(FONT_SPEC[slot].pattern, sizeof FONT_SPEC[0].pattern, "%s", pattern);
    FONT_SPEC[slot].px = px; FONT_SPEC[slot].weight = weight;
}
void pg_add_icon(uint32_t codepoint){
    if(n_icons < MAX_ICONS) icon_cp[n_icons++] = codepoint;
}
/* Grow or shrink the surface after open: these popups start at one row and
   resize as results arrive. */
void pg_resize(int height){
    if(height == H || height <= 0) return;
    H = height;
    zwlr_layer_surface_v1_set_size(layer_surface, W, H);
    wl_surface_commit(surf);
    bw = (int)(W*S+0.5f); bh = (int)(H*S+0.5f);
    wl_egl_window_resize(ew, bw, bh, 0, 0);
    if(vport) wp_viewport_set_destination(vport, W, H);
    set_scroll(scroll_want);        /* LIST_H changed: re-derive the view */
    dirty = 1; pg_tick(); wl_display_flush(dpy);
}
void pg_set_header(const char *a, const char *b, const char *c){
    snprintf(hdr_a, sizeof hdr_a, "%s", a ? a : "");
    snprintf(hdr_b, sizeof hdr_b, "%s", b ? b : "");
    snprintf(hdr_c, sizeof hdr_c, "%s", c ? c : "");
}
void pg_commit_rows(void){
    /* Re-derive the view from the user's intent rather than clamping the
       current value: a list that shrinks and grows back restores the
       position instead of being stuck at the top. */
    set_scroll(scroll_want);
    dirty=1; pg_tick(); wl_display_flush(dpy);
}
/* Called from the host main loop when the wayland fd is readable. */
int pg_dispatch(void){
    if(wl_display_dispatch(dpy)==-1){
        int err = wl_display_get_error(dpy);
        uint32_t id = 0; const struct wl_interface *iface = NULL;
        uint32_t code = wl_display_get_protocol_error(dpy, &iface, &id);
        fprintf(stderr,"popupgpu: display error %d (%s); protocol error %u on %s id=%u\n",
                err, strerror(err), code, iface ? iface->name : "?", id);
        return -1;
    }
    pg_tick(); wl_display_flush(dpy); return running;
}
/* Tear down completely: popupd opens and closes popups repeatedly, so every
   global must return to its initial value or the next pg_open() inherits a
   half-built surface. */
void pg_close(void){
    if(ed != EGL_NO_DISPLAY){
        eglMakeCurrent(ed,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);
        if(es) eglDestroySurface(ed,es);
        if(ctx) eglDestroyContext(ed,ctx);
        eglTerminate(ed);
    }
    ed=EGL_NO_DISPLAY; es=NULL; ctx=NULL;
    if(ew){ wl_egl_window_destroy(ew); ew=NULL; }

    /* Everything that owns wayland proxies must be torn down while the
       display is still connected. wl_cursor_theme_destroy() marshals destroy
       requests for the wl_buffers it made from the shm pool, so running it
       after wl_display_disconnect() dereferences freed proxies and segfaults
       the whole host process -- which for a popup hosted in popupd means the
       daemon dies mid-close, stranding the tray icon it had just lit. */
    if(ctheme){ wl_cursor_theme_destroy(ctheme); ctheme=NULL; }
    cursor=NULL;
    if(cursor_surf){ wl_surface_destroy(cursor_surf); cursor_surf=NULL; }

    if(dpy){ wl_display_disconnect(dpy); dpy=NULL; }
    comp=NULL; lshell=NULL; layer_surface=NULL; vper=NULL; fsm=NULL; vport=NULL; surf=NULL;
    seat=NULL; ptr=NULL; kbd=NULL; shm=NULL;
    cursor_scale=1; enter_serial=0; lshell_ver=1;
    bw=0; bh=0;
    if(xkb_st){ xkb_state_unref(xkb_st); xkb_st=NULL; }
    if(xkb_map){ xkb_keymap_unref(xkb_map); xkb_map=NULL; }
    configured=0; running=1; frame_pending=0; dirty=1;
    scroll=0; scroll_want=0; velocity=0; axis_accum=0;
    hover_row=-1; hover_btn=0; press_row=-1; px_l=py_l=-1;
    n_rows=0; clicks=0; keys_seen=0; frames=0;
    g_atlas=0; last_scale=0; S=1.0f; bw=W; bh=H; nv=0;
    click_cb=NULL; click_user=NULL;
}
long pg_frames(void){ return frames; }
int  pg_clicks(void){ return clicks; }
/* Test hooks: feed synthetic pointer events through the real handlers.
   Neither a scroll axis event nor an ordered drag can be injected from a
   script on wlroots, so this is how the interaction logic gets covered. */
/* pg_dispatch() renders after handling a batch of events; the shims do the
   same so they exercise the same path a real pointer event takes. */
void pg_test_motion(double x, double y){
    p_motion(NULL, NULL, 0, wl_fixed_from_double(x), wl_fixed_from_double(y));
    pg_tick();
    if(dpy) wl_display_flush(dpy);
}
void pg_test_button(int pressed){
    p_button(NULL, NULL, 0, 0, BTN_LEFT,
             pressed ? WL_POINTER_BUTTON_STATE_PRESSED
                     : WL_POINTER_BUTTON_STATE_RELEASED);
    pg_tick();
    if(dpy) wl_display_flush(dpy);
}
float pg_test_scroll(void){ return scroll; }
int   pg_test_dragging(void){ return dragging; }

/* Benchmark hook: drive the scroll the way the GTK harness drives its
   adjustment, so before/after are measured through the same path. */
void pg_scroll_by(float dv){
    set_scroll(scroll + dv);
    hit_test(); dirty = 1; pg_tick(); wl_display_flush(dpy);
}
float pg_scroll_max(void){ return scroll_max(); }
/* Geometry is derived from the GTK box model and moves when the styling
   changes, so tests read it from here rather than restating constants. */
void pg_geom(float *list_top, float *list_h, float *sbar_cx, float *row_x){
    if(list_top) *list_top = LIST_TOP;
    if(list_h)   *list_h   = LIST_H;
    if(sbar_cx)  *sbar_cx  = (SBAR_GRAB_L + SBAR_GRAB_R) / 2.0f;
    if(row_x)    *row_x    = SIDE_MARGIN + ROW_PAD_L;
}
