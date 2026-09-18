#include <assert.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "background-image.h"
#include "cairo.h"
#include "dvd.h"
#include "log.h"
#include "pool-buffer.h"
#include "swaylock.h"

// Tallest head occupies this fraction of the output height.
#define DVD_HEIGHT_FRACTION 0.18
// Travel speed as a fraction of output height per second.
#define DVD_SPEED_FRACTION 0.16
// Collision circle as a fraction of the head's shorter side. The heads are
// round but the art has whiskers sticking out, so keep it inside the bitmap.
#define DVD_RADIUS_FRACTION 0.42
// Longest frame step we integrate. Anything larger is a stall (an output that
// was powered off, a resume) and is dropped rather than teleporting the heads.
#define DVD_MAX_DT 0.05

static const char *const dvd_art_files[DVD_HEAD_COUNT] = {
	"head_orange.png",
	"head_blue.png",
};

bool dvd_load_art(struct swaylock_state *state) {
	const char *dir = getenv("SWAYLOCK_DVD_ASSET_DIR");
	if (!dir) {
		dir = DVD_ASSET_DIR;
	}
	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		char path[4096];
		snprintf(path, sizeof(path), "%s/%s", dir, dvd_art_files[i]);
		state->dvd_art[i] = load_background_image(path);
		if (!state->dvd_art[i]) {
			swaylock_log(LOG_ERROR, "Failed to load head art: %s", path);
			return false;
		}
	}
	return true;
}

void dvd_destroy_art(struct swaylock_state *state) {
	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		if (state->dvd_art[i]) {
			cairo_surface_destroy(state->dvd_art[i]);
			state->dvd_art[i] = NULL;
		}
	}
}

static void destroy_head(struct dvd_head *head) {
	if (head->subsurface) {
		wl_subsurface_destroy(head->subsurface);
		head->subsurface = NULL;
	}
	if (head->surface) {
		wl_surface_destroy(head->surface);
		head->surface = NULL;
	}
	destroy_buffer(&head->buffer);
	memset(&head->buffer, 0, sizeof(head->buffer));
}

void dvd_destroy_surface(struct swaylock_surface *surface) {
	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		destroy_head(&surface->dvd.heads[i]);
	}
	surface->dvd.started = false;
}

// Paint one head's art into its own buffer at the output's device scale, so
// the art is rasterised sharp on a fractional-scale panel rather than being
// upscaled from a logical-size bitmap.
static bool build_head_buffer(struct swaylock_surface *surface,
		struct dvd_head *head, cairo_surface_t *art, double scale_factor) {
	struct swaylock_state *state = surface->state;

	double art_w = cairo_image_surface_get_width(art);
	double art_h = cairo_image_surface_get_height(art);

	// wl_surface_set_buffer_scale requires the buffer to be an exact multiple
	// of the scale, so settle on a whole logical size first and derive the
	// buffer from it -- rounding the buffer instead is a protocol error.
	int logical_w = (int)ceil(art_w * scale_factor);
	int logical_h = (int)ceil(art_h * scale_factor);
	if (logical_w <= 0 || logical_h <= 0) {
		return false;
	}
	head->w = logical_w;
	head->h = logical_h;
	head->radius = DVD_RADIUS_FRACTION * (head->w < head->h ? head->w : head->h);

	int buf_w = logical_w * surface->scale;
	int buf_h = logical_h * surface->scale;

	if (!create_buffer(state->shm, &head->buffer, buf_w, buf_h,
			WL_SHM_FORMAT_ARGB8888)) {
		swaylock_log(LOG_ERROR, "Failed to create buffer for a bouncing head");
		return false;
	}

	cairo_t *cairo = head->buffer.cairo;
	cairo_save(cairo);
	// Start fully transparent: the lock background must show through.
	cairo_set_operator(cairo, CAIRO_OPERATOR_SOURCE);
	cairo_set_source_rgba(cairo, 0, 0, 0, 0);
	cairo_paint(cairo);
	cairo_restore(cairo);

	cairo_set_antialias(cairo, CAIRO_ANTIALIAS_BEST);
	cairo_scale(cairo, buf_w / art_w, buf_h / art_h);
	cairo_set_source_surface(cairo, art, 0, 0);
	cairo_pattern_set_filter(cairo_get_source(cairo), CAIRO_FILTER_BEST);
	cairo_paint(cairo);
	cairo_identity_matrix(cairo);
	cairo_surface_flush(head->buffer.surface);

	wl_surface_set_buffer_scale(head->surface, surface->scale);
	wl_surface_attach(head->surface, head->buffer.buffer, 0, 0);
	wl_surface_damage_buffer(head->surface, 0, 0, INT32_MAX, INT32_MAX);
	wl_surface_commit(head->surface);
	return true;
}

static double frand(void) {
	return (double)rand() / (double)RAND_MAX;
}

void dvd_init_surface(struct swaylock_surface *surface) {
	struct swaylock_state *state = surface->state;
	struct dvd_anim *anim = &surface->dvd;

	if (surface->width == 0 || surface->height == 0) {
		return; // not configured yet
	}
	if (anim->started) {
		return;
	}
	if (!state->dvd_art[0]) {
		return; // art failed to load; lock still works, just without heads
	}

	double art_max_h = 0;
	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		double h = cairo_image_surface_get_height(state->dvd_art[i]);
		if (h > art_max_h) {
			art_max_h = h;
		}
	}
	// One shared factor, so the two heads keep their relative sizes.
	double scale_factor = DVD_HEIGHT_FRACTION * surface->height / art_max_h;
	double speed = DVD_SPEED_FRACTION * surface->height;

	srand((unsigned int)(time(NULL) ^ (uintptr_t)surface));

	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		struct dvd_head *head = &anim->heads[i];

		head->surface = wl_compositor_create_surface(state->compositor);
		assert(head->surface);
		head->subsurface = wl_subcompositor_get_subsurface(state->subcompositor,
			head->surface, surface->surface);
		assert(head->subsurface);
		wl_subsurface_set_sync(head->subsurface);
		// Keep the password indicator above the animation.
		wl_subsurface_place_below(head->subsurface, surface->child);

		if (!build_head_buffer(surface, head, state->dvd_art[i], scale_factor)) {
			dvd_destroy_surface(surface);
			return;
		}

		// Start apart, away from the edges, on an angle that is not axis
		// aligned and not the same for both heads.
		double margin_x = surface->width - head->w;
		double margin_y = surface->height - head->h;
		head->x = margin_x * (i == 0 ? 0.18 : 0.62);
		head->y = margin_y * (i == 0 ? 0.22 : 0.68);

		double angle = (i == 0 ? 0.6435 : 2.2143) + (frand() - 0.5) * 0.4;
		head->vx = speed * cos(angle);
		head->vy = speed * sin(angle);
	}

	anim->last_time = 0;
	anim->started = true;
}

// Rescale a velocity back to the constant travel speed. Bounces and the
// head-on-head impulse both perturb the magnitude slightly; without this the
// heads would drift faster or slower over time and could stall out.
static void renormalise(double *vx, double *vy, double speed) {
	double mag = sqrt((*vx) * (*vx) + (*vy) * (*vy));
	if (mag < 1e-6) {
		*vx = speed;
		*vy = 0;
		return;
	}
	*vx = *vx / mag * speed;
	*vy = *vy / mag * speed;
}

static void bounce_walls(struct dvd_head *head, double width, double height) {
	double max_x = width - head->w;
	double max_y = height - head->h;

	if (head->x < 0) {
		head->x = -head->x;
		head->vx = fabs(head->vx);
	} else if (head->x > max_x) {
		head->x = 2 * max_x - head->x;
		head->vx = -fabs(head->vx);
	}
	if (head->y < 0) {
		head->y = -head->y;
		head->vy = fabs(head->vy);
	} else if (head->y > max_y) {
		head->y = 2 * max_y - head->y;
		head->vy = -fabs(head->vy);
	}

	// A head larger than the output would otherwise ping between the two
	// reflections forever.
	if (max_x < 0) {
		head->x = 0;
	}
	if (max_y < 0) {
		head->y = 0;
	}
}

// Equal-mass elastic collision: separate the overlap, then exchange the
// components of velocity along the line of centres.
static void collide_heads(struct dvd_head *a, struct dvd_head *b) {
	double ax = a->x + a->w / 2, ay = a->y + a->h / 2;
	double bx = b->x + b->w / 2, by = b->y + b->h / 2;
	double dx = bx - ax, dy = by - ay;
	double dist = sqrt(dx * dx + dy * dy);
	double min_dist = a->radius + b->radius;

	if (dist >= min_dist) {
		return;
	}
	if (dist < 1e-6) {
		// Exactly concentric: pick an arbitrary axis to separate along.
		dx = 1;
		dy = 0;
		dist = 1;
	}

	double nx = dx / dist, ny = dy / dist;
	double overlap = min_dist - dist;
	a->x -= nx * overlap / 2;
	a->y -= ny * overlap / 2;
	b->x += nx * overlap / 2;
	b->y += ny * overlap / 2;

	double rel = (a->vx - b->vx) * nx + (a->vy - b->vy) * ny;
	if (rel <= 0) {
		return; // already separating; the pushout was enough
	}
	a->vx -= rel * nx;
	a->vy -= rel * ny;
	b->vx += rel * nx;
	b->vy += rel * ny;
}

void dvd_step(struct swaylock_surface *surface, uint32_t time) {
	struct dvd_anim *anim = &surface->dvd;
	if (!anim->started) {
		return;
	}

	double dt = 0;
	if (anim->last_time != 0 && time > anim->last_time) {
		dt = (time - anim->last_time) / 1000.0;
	}
	anim->last_time = time;
	if (dt > DVD_MAX_DT) {
		dt = 0; // stall or resume; hold position for one frame
	}

	double speed = DVD_SPEED_FRACTION * surface->height;

	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		struct dvd_head *head = &anim->heads[i];
		head->x += head->vx * dt;
		head->y += head->vy * dt;
		bounce_walls(head, surface->width, surface->height);
	}

	collide_heads(&anim->heads[0], &anim->heads[1]);

	for (int i = 0; i < DVD_HEAD_COUNT; ++i) {
		struct dvd_head *head = &anim->heads[i];
		// The impulse can push a head back through a wall in the same frame.
		bounce_walls(head, surface->width, surface->height);
		renormalise(&head->vx, &head->vy, speed);
		wl_subsurface_set_position(head->subsurface,
			(int32_t)lround(head->x), (int32_t)lround(head->y));
	}
}
