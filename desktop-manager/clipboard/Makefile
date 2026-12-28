# Build outside the checkout, including when /opt/desktop-manager is read-only.
PROTOCOL := $(shell pkg-config --variable=pkgdatadir wayland-protocols)/staging/ext-data-control/ext-data-control-v1.xml
CFLAGS += -O2 -Wall -Wextra $(shell pkg-config --cflags wayland-client)
LDLIBS += $(shell pkg-config --libs wayland-client)

.PHONY: all
all:
	@set -eu; \
	out="$${BUILD_DIR:-$${XDG_DATA_HOME:-$$HOME/.local/share}/desktop-manager/clipboard}"; \
	mkdir -p "$$out"; \
	temp=$$(mktemp -d "$$out/.build.XXXXXXXX"); \
	trap 'rm -rf "$$temp"' EXIT; \
	wayland-scanner client-header "$(PROTOCOL)" "$$temp/data-control.h"; \
	wayland-scanner private-code "$(PROTOCOL)" "$$temp/data-control.c"; \
	$(CC) $(CFLAGS) -I"$$temp" -o "$$temp/offer-watch" offer_watch.c "$$temp/data-control.c" $(LDLIBS); \
	cmp -s "$$temp/offer-watch" "$$out/offer-watch" || mv "$$temp/offer-watch" "$$out/offer-watch"
