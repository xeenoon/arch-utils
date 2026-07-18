/* Shared renderer API — pure OpenGL ES 3.0, no platform calls.
 * This file and triangle.c are the code that compiles unchanged for
 * both Linux (mesa GLES) and iOS (OpenGLES.framework). */
#ifndef RENDERER_H
#define RENDERER_H

/* Background palette the app cycles through on click/space. */
#define RENDERER_NUM_BG 3
extern const float renderer_bg_palette[RENDERER_NUM_BG][3];
extern const char *renderer_bg_names[RENDERER_NUM_BG];

/* Returns 0 on success, nonzero if shader compilation/link failed. */
int renderer_init(void);
void renderer_draw(int width, int height, int bg_index);

#endif
