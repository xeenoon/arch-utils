/* libpopupgpu - GPU-rendered popup surfaces for desktop-manager.
 *
 * Direct Wayland + wlr-layer-shell + EGL/GLES2, replacing GTK3 rendering for
 * the popups whose scrolling was CPU-bound. Popup *logic* stays in Python
 * (see popup_gpu.py); only rendering and input live here, so these popups
 * coexist with the GTK3 ones instead of forcing a daemon split.
 *
 * Rendering is damage-driven: an open, untouched popup submits no frames.
 *
 * Layering, and the direction dependencies are allowed to point:
 *
 *     popup_gpu.c          coordinator and public API
 *        |
 *        +-- pg_platform   Wayland, EGL, input devices
 *        +-- pg_interaction  scrolling, hover, hit-testing
 *        +-- pg_renderer   GLES batching and drawing
 *        |     `-- pg_font   FreeType atlas and metrics
 *        +-- pg_layout     box model -> coordinates (pure)
 *        +-- pg_model      the rows
 *        `-- pg_theme      colours and fixed dimensions
 *
 * The renderer does not know Wayland, interaction does not know wl_pointer,
 * layout does not know GLES and fonts do not know rows.
 */
#ifndef POPUP_GPU_H
#define POPUP_GPU_H

#include <stdbool.h>
#include <stdint.h>

#include "pg_interaction.h"
#include "pg_layout.h"
#include "pg_model.h"
#include "pg_platform.h"
#include "pg_renderer.h"
#include "pg_theme.h"

typedef struct PgContext {
    PgLayoutConfig config;
    PgGeometry     geom;
    PgModel        model;
    PgInteraction  input;
    PgPlatform     platform;
    PgRenderer     renderer;
    const PgTheme *theme;

    char header_title[24], header_value[16], header_meta[16];

    void (*click_cb)(int id, void *user);
    void *click_user;

    bool running;
    bool dirty;
    bool frame_pending;
    long frames;
} PgContext;

/* Recomputes geometry after config changes, and re-derives the scroll view. */
void pg_layout_rebuild(PgContext *ctx);
/* Submits a frame if one is due and none is in flight. */
void pg_request_frame(PgContext *ctx);
/* A gathered read-only view, for the interaction layer. */
PgView pg_context_view(const PgContext *ctx);

/* Re-lays the rows around the pinned one and re-tests the hover. */
void pg_settle_rows(PgContext *ctx);
/* Called by the platform layer when an event changed something visible. */
void pg_on_damage(PgContext *ctx);
void pg_on_click(PgContext *ctx, int row_id);

#endif /* POPUP_GPU_H */
