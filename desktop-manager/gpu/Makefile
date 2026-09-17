# Generates the Wayland protocol glue, then builds libpopupgpu.so.
# Needs: wayland-protocols, wlr-protocols, freetype2, fontconfig, xkbcommon.
WL_PROTO := $(shell pkg-config --variable=pkgdatadir wayland-protocols)
WLR_PROTO := /usr/share/wlr-protocols
PKGS := wayland-client wayland-cursor wayland-egl egl glesv2 freetype2 fontconfig xkbcommon
CFLAGS := -O2 -fPIC -Wall $(shell pkg-config --cflags $(PKGS))
LDLIBS := $(shell pkg-config --libs $(PKGS)) -lm

GEN := gen/xdg-shell.c gen/layer.c gen/frac.c gen/vp.c
HDR := gen/xdg-shell-client-protocol.h gen/layer.h gen/frac.h gen/vp.h

all: libpopupgpu.so

gen:
	mkdir -p gen

gen/xdg-shell.c gen/xdg-shell-client-protocol.h: | gen
	wayland-scanner private-code  $(WL_PROTO)/stable/xdg-shell/xdg-shell.xml gen/xdg-shell.c
	wayland-scanner client-header $(WL_PROTO)/stable/xdg-shell/xdg-shell.xml gen/xdg-shell-client-protocol.h

gen/layer.c gen/layer.h: | gen
	wayland-scanner private-code  $(WLR_PROTO)/unstable/wlr-layer-shell-unstable-v1.xml gen/layer.c
	wayland-scanner client-header $(WLR_PROTO)/unstable/wlr-layer-shell-unstable-v1.xml gen/layer.h

gen/frac.c gen/frac.h: | gen
	wayland-scanner private-code  $(WL_PROTO)/staging/fractional-scale/fractional-scale-v1.xml gen/frac.c
	wayland-scanner client-header $(WL_PROTO)/staging/fractional-scale/fractional-scale-v1.xml gen/frac.h

gen/vp.c gen/vp.h: | gen
	wayland-scanner private-code  $(WL_PROTO)/stable/viewporter/viewporter.xml gen/vp.c
	wayland-scanner client-header $(WL_PROTO)/stable/viewporter/viewporter.xml gen/vp.h

SRC := src/popup_gpu.c src/pg_platform.c src/pg_renderer.c \
       src/pg_interaction.c src/pg_layout.c src/pg_model.c src/pg_font.c

libpopupgpu.so: $(SRC) $(GEN) $(HDR) popupgpu.map
	$(CC) $(CFLAGS) -Igen -Isrc -shared -o $@ $(SRC) $(GEN) \
	  -Wl,--version-script=popupgpu.map $(LDLIBS)

clean:
	rm -rf gen libpopupgpu.so
.PHONY: all clean
