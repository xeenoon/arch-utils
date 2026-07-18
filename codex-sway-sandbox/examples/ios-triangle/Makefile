CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra
PKGS = sdl3 glesv2

triangle: main_sdl.c triangle.c renderer.h
	$(CC) $(CFLAGS) -o $@ main_sdl.c triangle.c \
		$(shell pkg-config --cflags --libs $(PKGS))

clean:
	rm -f triangle *.o *-ios *-ios.o

.PHONY: clean
