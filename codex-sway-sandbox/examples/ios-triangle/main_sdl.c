/* SDL3 platform layer. On Linux this opens a Wayland window; the same file
 * is what an SDL-for-iOS build would use (SDL provides the UIKit lifecycle).
 * State is mirrored into the window title so compositor-level tests
 * (ui wait --window) can assert on it without AT-SPI. */
#include <SDL3/SDL.h>
#include <stdio.h>

#include "renderer.h"

static void update_title(SDL_Window *win, int clicks, int bg_index)
{
    char title[128];
    snprintf(title, sizeof title, "ios-triangle clicks=%d bg=%s",
             clicks, renderer_bg_names[bg_index]);
    SDL_SetWindowTitle(win, title);
}

int main(void)
{
    if (!SDL_Init(SDL_INIT_VIDEO)) {
        fprintf(stderr, "SDL_Init: %s\n", SDL_GetError());
        return 1;
    }

    SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 3);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);

    SDL_Window *win = SDL_CreateWindow("ios-triangle", 640, 480,
                                       SDL_WINDOW_OPENGL | SDL_WINDOW_RESIZABLE);
    if (!win) {
        fprintf(stderr, "SDL_CreateWindow: %s\n", SDL_GetError());
        return 1;
    }
    SDL_GLContext ctx = SDL_GL_CreateContext(win);
    if (!ctx) {
        fprintf(stderr, "SDL_GL_CreateContext: %s\n", SDL_GetError());
        return 1;
    }
    if (renderer_init() != 0)
        return 1;

    int clicks = 0, bg_index = 0, running = 1;
    update_title(win, clicks, bg_index);

    while (running) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            switch (ev.type) {
            case SDL_EVENT_QUIT:
                running = 0;
                break;
            case SDL_EVENT_KEY_DOWN:
                if (ev.key.key == SDLK_ESCAPE || ev.key.key == SDLK_Q)
                    running = 0;
                else if (ev.key.key == SDLK_SPACE) {
                    clicks++;
                    bg_index = clicks % RENDERER_NUM_BG;
                    update_title(win, clicks, bg_index);
                }
                break;
            case SDL_EVENT_MOUSE_BUTTON_DOWN:
                clicks++;
                bg_index = clicks % RENDERER_NUM_BG;
                update_title(win, clicks, bg_index);
                break;
            }
        }
        int w, h;
        SDL_GetWindowSizeInPixels(win, &w, &h);
        renderer_draw(w, h, bg_index);
        SDL_GL_SwapWindow(win);
        SDL_Delay(16);
    }

    SDL_GL_DestroyContext(ctx);
    SDL_DestroyWindow(win);
    SDL_Quit();
    return 0;
}
