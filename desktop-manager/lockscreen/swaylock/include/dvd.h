#ifndef _SWAYLOCK_DVD_H
#define _SWAYLOCK_DVD_H
#include <stdbool.h>
#include <stdint.h>
#include <wayland-client.h>
#include "cairo.h"
#include "pool-buffer.h"

struct swaylock_state;
struct swaylock_surface;

#define DVD_HEAD_COUNT 2

// One bouncing head. Each gets its own wl_subsurface holding a fixed buffer,
// so a frame costs two wl_subsurface_set_position calls and a parent commit --
// no repainting and no damage tracking.
struct dvd_head {
	struct wl_surface *surface;
	struct wl_subsurface *subsurface;
	struct pool_buffer buffer;
	double x, y;    // top-left, surface-local (logical) coordinates
	double vx, vy;  // logical px per second
	double w, h;    // logical size
	double radius;  // collision radius about the centre
};

// Per-output animation state.
struct dvd_anim {
	struct dvd_head heads[DVD_HEAD_COUNT];
	uint32_t last_time;  // frame callback timestamp, ms
	bool started;
};

// Loaded once for the whole process; the art is shared across outputs even
// though each output rasterises it at its own scale.
bool dvd_load_art(struct swaylock_state *state);
void dvd_destroy_art(struct swaylock_state *state);

// Build the per-output subsurfaces and buffers. Safe to call repeatedly; it
// rebuilds when the output size or scale changes.
void dvd_init_surface(struct swaylock_surface *surface);
void dvd_destroy_surface(struct swaylock_surface *surface);

// Advance one frame and push the new positions. Call from the frame callback.
void dvd_step(struct swaylock_surface *surface, uint32_t time);

#endif
