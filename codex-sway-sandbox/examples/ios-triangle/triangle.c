#include "renderer.h"

#ifdef __APPLE__
#include <OpenGLES/ES3/gl.h>
#else
#include <GLES3/gl3.h>
#endif

#include <stdio.h>

const float renderer_bg_palette[RENDERER_NUM_BG][3] = {
    {0.12f, 0.12f, 0.18f}, /* slate */
    {0.00f, 0.50f, 0.50f}, /* teal */
    {0.85f, 0.45f, 0.05f}, /* orange */
};
const char *renderer_bg_names[RENDERER_NUM_BG] = {"slate", "teal", "orange"};

static const char *vert_src =
    "#version 300 es\n"
    "layout(location=0) in vec2 pos;\n"
    "layout(location=1) in vec3 color;\n"
    "out vec3 vcolor;\n"
    "void main() { gl_Position = vec4(pos, 0.0, 1.0); vcolor = color; }\n";

static const char *frag_src =
    "#version 300 es\n"
    "precision mediump float;\n"
    "in vec3 vcolor;\n"
    "out vec4 frag;\n"
    "void main() { frag = vec4(vcolor, 1.0); }\n";

/* x, y, r, g, b — centroid interpolates to (1/3, 1/3, 1/3). */
static const float verts[] = {
     0.0f,  0.6f,  1.0f, 0.0f, 0.0f,
    -0.6f, -0.5f,  0.0f, 1.0f, 0.0f,
     0.6f, -0.5f,  0.0f, 0.0f, 1.0f,
};

static GLuint program, vao;

static GLuint compile(GLenum type, const char *src)
{
    GLuint s = glCreateShader(type);
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[512];
        glGetShaderInfoLog(s, sizeof log, NULL, log);
        fprintf(stderr, "shader compile failed: %s\n", log);
        return 0;
    }
    return s;
}

int renderer_init(void)
{
    GLuint vs = compile(GL_VERTEX_SHADER, vert_src);
    GLuint fs = compile(GL_FRAGMENT_SHADER, frag_src);
    if (!vs || !fs)
        return 1;

    program = glCreateProgram();
    glAttachShader(program, vs);
    glAttachShader(program, fs);
    glLinkProgram(program);
    GLint ok = 0;
    glGetProgramiv(program, GL_LINK_STATUS, &ok);
    if (!ok) {
        char log[512];
        glGetProgramInfoLog(program, sizeof log, NULL, log);
        fprintf(stderr, "program link failed: %s\n", log);
        return 1;
    }
    glDeleteShader(vs);
    glDeleteShader(fs);

    GLuint vbo;
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glGenBuffers(1, &vbo);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, sizeof verts, verts, GL_STATIC_DRAW);
    glEnableVertexAttribArray(0);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 5 * sizeof(float), (void *)0);
    glEnableVertexAttribArray(1);
    glVertexAttribPointer(1, 3, GL_FLOAT, GL_FALSE, 5 * sizeof(float),
                          (void *)(2 * sizeof(float)));
    return 0;
}

void renderer_draw(int width, int height, int bg_index)
{
    const float *bg = renderer_bg_palette[bg_index % RENDERER_NUM_BG];
    glViewport(0, 0, width, height);
    glClearColor(bg[0], bg[1], bg[2], 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glUseProgram(program);
    glBindVertexArray(vao);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}
