/*
 * wlpointer - inject pointer motion, clicks and scroll into a wlroots
 * compositor via the zwlr_virtual_pointer_manager_v1 protocol.
 *
 * This is the pointer counterpart to wtype (which drives the keyboard via
 * zwp_virtual_keyboard_manager_v1). It exists so a headless sway session -
 * one with a seat that has no real input devices - can still be driven
 * programmatically: moving the cursor and issuing real clicks that trigger
 * the compositor's click-to-focus logic (e.g. handing keyboard focus to a
 * layer-shell popup).
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <wayland-client.h>
#include <linux/input-event-codes.h>

#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"

struct state {
	struct wl_display *display;
	struct wl_registry *registry;
	struct wl_seat *seat;
	struct wl_output *output;
	struct zwlr_virtual_pointer_manager_v1 *manager;
	struct zwlr_virtual_pointer_v1 *pointer;
	char *want_output;    /* requested output name, or NULL for first */
	char *output_name;    /* name of the output we bound */
	bool output_matches;  /* bound output equals want_output */
	uint32_t width, height;
};

static uint32_t now_ms(void) {
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

/* ---- wl_output: learn its name and pixel extent ---- */
static void output_geometry(void *d, struct wl_output *o, int32_t x, int32_t y,
		int32_t pw, int32_t ph, int32_t sub, const char *make,
		const char *model, int32_t transform) {
	(void)d; (void)o; (void)x; (void)y; (void)pw; (void)ph; (void)sub;
	(void)make; (void)model; (void)transform;
}
static void output_mode(void *data, struct wl_output *o, uint32_t flags,
		int32_t w, int32_t h, int32_t refresh) {
	(void)o; (void)refresh;
	struct state *s = data;
	if (flags & WL_OUTPUT_MODE_CURRENT) {
		s->width = (uint32_t)w;
		s->height = (uint32_t)h;
	}
}
static void output_done(void *d, struct wl_output *o) { (void)d; (void)o; }
static void output_scale(void *d, struct wl_output *o, int32_t f) {
	(void)d; (void)o; (void)f;
}
static void output_name(void *data, struct wl_output *o, const char *name) {
	(void)o;
	struct state *s = data;
	free(s->output_name);
	s->output_name = strdup(name);
	if (s->want_output && strcmp(s->want_output, name) == 0)
		s->output_matches = true;
}
static void output_description(void *d, struct wl_output *o, const char *desc) {
	(void)d; (void)o; (void)desc;
}
static const struct wl_output_listener output_listener = {
	.geometry = output_geometry,
	.mode = output_mode,
	.done = output_done,
	.scale = output_scale,
	.name = output_name,
	.description = output_description,
};

/* ---- registry ---- */
static void reg_global(void *data, struct wl_registry *reg, uint32_t name,
		const char *iface, uint32_t version) {
	struct state *s = data;
	if (strcmp(iface, wl_seat_interface.name) == 0 && !s->seat) {
		s->seat = wl_registry_bind(reg, name, &wl_seat_interface,
				version < 7 ? version : 7);
	} else if (strcmp(iface, wl_output_interface.name) == 0) {
		/* Bind the first output, or keep looking for a named match. */
		if (s->output && s->output_matches)
			return;
		struct wl_output *o = wl_registry_bind(reg, name,
				&wl_output_interface, version < 4 ? version : 4);
		if (s->output) {
			/* Replace previous candidate only if we still need a
			 * specific name; the listener sets output_matches. */
			if (!s->want_output) {
				wl_output_destroy(o);
				return;
			}
			wl_output_destroy(s->output);
			s->output = NULL;
		}
		s->output = o;
		wl_output_add_listener(o, &output_listener, s);
	} else if (strcmp(iface, zwlr_virtual_pointer_manager_v1_interface.name) == 0) {
		s->manager = wl_registry_bind(reg, name,
				&zwlr_virtual_pointer_manager_v1_interface,
				version < 2 ? version : 2);
	}
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t n) {
	(void)d; (void)r; (void)n;
}
static const struct wl_registry_listener registry_listener = {
	.global = reg_global,
	.global_remove = reg_remove,
};

static uint32_t button_code(const char *name) {
	if (!name) return BTN_LEFT;
	if (strcmp(name, "left") == 0) return BTN_LEFT;
	if (strcmp(name, "right") == 0) return BTN_RIGHT;
	if (strcmp(name, "middle") == 0) return BTN_MIDDLE;
	char *end;
	long v = strtol(name, &end, 0);
	if (*end == '\0') return (uint32_t)v;
	fprintf(stderr, "wlpointer: unknown button '%s'\n", name);
	exit(2);
}

static void frame(struct state *s) {
	zwlr_virtual_pointer_v1_frame(s->pointer);
	wl_display_flush(s->display);
}

static void do_move(struct state *s, long x, long y) {
	if (x < 0) x = 0;
	if (y < 0) y = 0;
	zwlr_virtual_pointer_v1_motion_absolute(s->pointer, now_ms(),
			(uint32_t)x, (uint32_t)y, s->width, s->height);
	frame(s);
}

static void settle_pointer_focus(struct state *s) {
	struct timespec delay = {.tv_nsec = 200 * 1000 * 1000};

	/* A nested compositor needs a frame to forward motion before the click. */
	wl_display_roundtrip(s->display);
	while (nanosleep(&delay, &delay) < 0 && errno == EINTR) {
	}
}

static void do_button(struct state *s, uint32_t btn, bool pressed) {
	zwlr_virtual_pointer_v1_button(s->pointer, now_ms(), btn,
			pressed ? WL_POINTER_BUTTON_STATE_PRESSED
			        : WL_POINTER_BUTTON_STATE_RELEASED);
	frame(s);
}
static void do_scroll(struct state *s, double dx, double dy) {
	if (dy != 0.0) {
		zwlr_virtual_pointer_v1_axis(s->pointer, now_ms(),
				WL_POINTER_AXIS_VERTICAL_SCROLL,
				wl_fixed_from_double(dy));
	}
	if (dx != 0.0) {
		zwlr_virtual_pointer_v1_axis(s->pointer, now_ms(),
				WL_POINTER_AXIS_HORIZONTAL_SCROLL,
				wl_fixed_from_double(dx));
	}
	frame(s);
}

static void usage(FILE *f) {
	fprintf(f,
"usage: wlpointer [-o OUTPUT] COMMAND [ARGS]\n"
"\n"
"commands:\n"
"  move X Y                move cursor to absolute X,Y on the output\n"
"  click [BTN]             press+release BTN at the current position\n"
"  move-click X Y [BTN]    move to X,Y then click (the common case)\n"
"  down [BTN]              press BTN\n"
"  up [BTN]                release BTN\n"
"  drag X1 Y1 X2 Y2 [BTN] [STEPS]\n"
"                          press at X1,Y1, move in STEPS increments (12),\n"
"                          release at X2,Y2 - a real drag gesture. down/up\n"
"                          in separate invocations cannot drag: the button\n"
"                          is auto-released when the virtual pointer of an\n"
"                          exiting invocation is destroyed\n"
"  scroll DX DY            scroll by DX (horiz) and DY (vert) steps\n"
"\n"
"BTN is left (default), right, middle, or a numeric evdev code.\n"
"-o OUTPUT selects the output by name (default: first output).\n");
}

int main(int argc, char **argv) {
	struct state s = {0};
	int argi = 1;
	if (argi < argc && (strcmp(argv[argi], "-o") == 0 ||
			strcmp(argv[argi], "--output") == 0)) {
		if (argi + 1 >= argc) { usage(stderr); return 2; }
		s.want_output = argv[argi + 1];
		argi += 2;
	}
	if (argi >= argc) { usage(stderr); return 2; }
	const char *cmd = argv[argi++];
	if (strcmp(cmd, "-h") == 0 || strcmp(cmd, "--help") == 0) {
		usage(stdout);
		return 0;
	}

	s.display = wl_display_connect(NULL);
	if (!s.display) {
		fprintf(stderr, "wlpointer: cannot connect to Wayland display "
				"(WAYLAND_DISPLAY=%s)\n",
				getenv("WAYLAND_DISPLAY") ? getenv("WAYLAND_DISPLAY") : "");
		return 1;
	}
	s.registry = wl_display_get_registry(s.display);
	wl_registry_add_listener(s.registry, &registry_listener, &s);
	/* Two roundtrips: first to receive globals, second to receive the
	 * output's name/mode events emitted after we bind it. */
	wl_display_roundtrip(s.display);
	wl_display_roundtrip(s.display);

	if (!s.manager) {
		fprintf(stderr, "wlpointer: compositor does not expose "
				"zwlr_virtual_pointer_manager_v1\n");
		return 1;
	}
	if (s.want_output && !s.output_matches) {
		fprintf(stderr, "wlpointer: output '%s' not found\n", s.want_output);
		return 1;
	}
	if (s.width == 0 || s.height == 0) {
		/* No usable mode; fall back so absolute moves still resolve. */
		s.width = s.width ? s.width : 1;
		s.height = s.height ? s.height : 1;
	}

	if (s.output) {
		s.pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer_with_output(
				s.manager, s.seat, s.output);
	} else {
		s.pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(
				s.manager, s.seat);
	}
	wl_display_roundtrip(s.display);

	int rc = 0;
	if (strcmp(cmd, "move") == 0) {
		if (argc - argi < 2) { usage(stderr); rc = 2; goto out; }
		do_move(&s, atol(argv[argi]), atol(argv[argi + 1]));
	} else if (strcmp(cmd, "click") == 0) {
		uint32_t b = button_code(argi < argc ? argv[argi] : NULL);
		do_button(&s, b, true);
		do_button(&s, b, false);
	} else if (strcmp(cmd, "move-click") == 0) {
		if (argc - argi < 2) { usage(stderr); rc = 2; goto out; }
		do_move(&s, atol(argv[argi]), atol(argv[argi + 1]));
		settle_pointer_focus(&s);
		uint32_t b = button_code(argc - argi >= 3 ? argv[argi + 2] : NULL);
		do_button(&s, b, true);
		do_button(&s, b, false);
	} else if (strcmp(cmd, "down") == 0) {
		do_button(&s, button_code(argi < argc ? argv[argi] : NULL), true);
	} else if (strcmp(cmd, "up") == 0) {
		do_button(&s, button_code(argi < argc ? argv[argi] : NULL), false);
	} else if (strcmp(cmd, "drag") == 0) {
		if (argc - argi < 4) { usage(stderr); rc = 2; goto out; }
		long x1 = atol(argv[argi]), y1 = atol(argv[argi + 1]);
		long x2 = atol(argv[argi + 2]), y2 = atol(argv[argi + 3]);
		uint32_t b = button_code(argc - argi >= 5 ? argv[argi + 4] : NULL);
		long steps = argc - argi >= 6 ? atol(argv[argi + 5]) : 12;
		if (steps < 1) steps = 1;
		do_move(&s, x1, y1);
		settle_pointer_focus(&s);
		do_button(&s, b, true);
		struct timespec pace = {.tv_nsec = 20 * 1000 * 1000};
		for (long i = 1; i <= steps; i++) {
			while (nanosleep(&pace, &pace) < 0 && errno == EINTR) {
			}
			pace.tv_nsec = 20 * 1000 * 1000;
			do_move(&s, x1 + (x2 - x1) * i / steps,
					y1 + (y2 - y1) * i / steps);
			wl_display_roundtrip(s.display);
		}
		settle_pointer_focus(&s);
		do_button(&s, b, false);
	} else if (strcmp(cmd, "scroll") == 0) {
		if (argc - argi < 2) { usage(stderr); rc = 2; goto out; }
		do_scroll(&s, atof(argv[argi]), atof(argv[argi + 1]));
	} else {
		fprintf(stderr, "wlpointer: unknown command '%s'\n", cmd);
		usage(stderr);
		rc = 2;
		goto out;
	}
	/* Make sure every request reaches the compositor before we exit and
	 * the virtual pointer (and its events) are torn down. */
	wl_display_roundtrip(s.display);
out:
	if (s.pointer) zwlr_virtual_pointer_v1_destroy(s.pointer);
	if (s.manager) zwlr_virtual_pointer_manager_v1_destroy(s.manager);
	wl_display_roundtrip(s.display);
	wl_display_disconnect(s.display);
	free(s.output_name);
	return rc;
}
