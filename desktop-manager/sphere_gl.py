#!/usr/bin/env python3
"""GPU renderer for the $mod+Tab sphere.

The cards are patches of a sphere's surface, and a sphere is a shape made
of a great many small pieces. Doing that on the CPU means cairo, which
has affine transforms only: a projective warp has to be faked with a grid
of little affine blits, and the grid has to stay coarse enough to afford —
which is exactly why it came out low-poly and why spinning cost ~20ms a
frame.

Here the sphere lives in a vertex shader. Every card is the same static
grid of vertices; what differs is a handful of uniforms. The curve is
evaluated per vertex, so making it smooth costs a few hundred more
vertices rather than a few hundred more draw calls, and the whole frame
is one pass of small triangles that the GPU does not notice.

What still comes from cairo is the *content* of a card — window tiles,
icons, borders — rendered flat, once, and uploaded as a texture. That is
the part that genuinely is a 2D drawing, and it changes only when the
workspace does.

Rust-port notes: this is a thin layer over GL. `Card` is a plain struct of
uniforms; the mesh is one interleaved VBO of (u, v); textures are
premultiplied BGRA, matching cairo's ARGB32 in memory on little-endian.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from OpenGL import GL

# A card is drawn as this many quads each way. On the GPU the cost is a
# few hundred vertices; it is what turns a faceted patch into a curve.
MESH_COLS = 20
MESH_ROWS = 14

CARD_VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec2 grid;      // 0..1 across the card's face

uniform vec2  viewport;
uniform vec2  centre;                   // sphere centre, pixels
uniform float radius;
uniform float view_distance;
uniform vec2  step_rad;                 // longitude, latitude per card
uniform vec2  half_rad;                 // the card's own angular half-size
uniform vec2  offset;                   // this card's (d_col, d_row)
uniform vec4  flat_rect;                // x, y, w, h of the un-curved card
uniform float curve;                    // 0 = flat rect, 1 = on the sphere

out vec2 uv;

void main() {
    uv = grid;

    float lon = offset.x * step_rad.x + (grid.x - 0.5) * 2.0 * half_rad.x;
    float lat = offset.y * step_rad.y + (grid.y - 0.5) * 2.0 * half_rad.y;
    float cos_lat = cos(lat);
    vec3 p = vec3(cos_lat * sin(lon), sin(lat), cos_lat * cos(lon));

    // Perspective from a camera view_distance radii out. The clamp keeps
    // geometry that has gone round the back from inverting through the
    // camera; it is culled by alpha long before this matters.
    float scale = (view_distance - 1.0) / (view_distance - max(p.z, -0.9));
    vec2 curved = centre + vec2(p.x, p.y) * scale * radius;
    vec2 flat_pos = flat_rect.xy + grid * flat_rect.zw;
    vec2 pos = mix(flat_pos, curved, curve);

    // Pixels to clip space, y downwards as every other coordinate here is.
    gl_Position = vec4((pos.x / viewport.x) * 2.0 - 1.0,
                       1.0 - (pos.y / viewport.y) * 2.0, 0.0, 1.0);
}
"""

CARD_FRAGMENT_SHADER = """
#version 330 core
in vec2 uv;
uniform sampler2D face;
uniform float alpha;
uniform vec4 tint;                      // rgba, premultiplied, alpha = mix
out vec4 colour;

void main() {
    vec4 texel = texture(face, uv);     // cairo gives us premultiplied
    colour = mix(texel, tint, tint.a) * alpha;
}
"""

QUAD_VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec2 grid;
uniform vec2 viewport;
uniform vec4 rect;                      // x, y, w, h in pixels
out vec2 uv;
void main() {
    uv = grid;
    vec2 pos = rect.xy + grid * rect.zw;
    gl_Position = vec4((pos.x / viewport.x) * 2.0 - 1.0,
                       1.0 - (pos.y / viewport.y) * 2.0, 0.0, 1.0);
}
"""

QUAD_FRAGMENT_SHADER = """
#version 330 core
in vec2 uv;
uniform sampler2D image;
uniform vec4 colour_in;
uniform int textured;
out vec4 colour;
void main() {
    colour = (textured == 1) ? texture(image, uv) * colour_in.a : colour_in;
}
"""


@dataclass
class Card:
    """One card's draw call: where it sits and what is on it."""
    texture: int
    d_col: float
    d_row: float
    flat_rect: tuple          # x, y, w, h — what it looks like un-curved
    alpha: float
    z: float                  # depth, for back-to-front ordering
    tint: tuple = (0.0, 0.0, 0.0, 0.0)


@dataclass
class Sphere:
    """The projection constants, shared by every card in a frame."""
    centre: tuple
    radius: float
    view_distance: float
    step_rad: tuple
    half_rad: tuple
    curve: float = 1.0


def compile_shader(source: str, kind) -> int:
    shader = GL.glCreateShader(kind)
    GL.glShaderSource(shader, source)
    GL.glCompileShader(shader)
    if not GL.glGetShaderiv(shader, GL.GL_COMPILE_STATUS):
        log = GL.glGetShaderInfoLog(shader).decode(errors="replace")
        GL.glDeleteShader(shader)
        raise RuntimeError(f"shader failed to compile: {log}")
    return shader


def link_program(vertex_source: str, fragment_source: str) -> int:
    vertex = compile_shader(vertex_source, GL.GL_VERTEX_SHADER)
    fragment = compile_shader(fragment_source, GL.GL_FRAGMENT_SHADER)
    program = GL.glCreateProgram()
    GL.glAttachShader(program, vertex)
    GL.glAttachShader(program, fragment)
    GL.glLinkProgram(program)
    GL.glDeleteShader(vertex)
    GL.glDeleteShader(fragment)
    if not GL.glGetProgramiv(program, GL.GL_LINK_STATUS):
        log = GL.glGetProgramInfoLog(program).decode(errors="replace")
        GL.glDeleteProgram(program)
        raise RuntimeError(f"program failed to link: {log}")
    return program


def grid_mesh(cols: int, rows: int) -> tuple:
    """A unit grid as a triangle strip per row, degenerate-joined.

    One mesh serves every card — the sphere is applied in the shader — so
    this is uploaded once and never touched again.
    """
    verts = []
    for row in range(rows):
        v0, v1 = row / rows, (row + 1) / rows
        if row:                                   # stitch to the last row
            verts += [0.0, v0]
        for col in range(cols + 1):
            u = col / cols
            verts += [u, v0, u, v1]
        if row + 1 < rows:
            verts += [1.0, v1]
    return verts, len(verts) // 2


class SphereRenderer:
    """Owns the GL objects. Created once the GL context is live."""

    def __init__(self):
        self.card_program = link_program(CARD_VERTEX_SHADER,
                                         CARD_FRAGMENT_SHADER)
        self.quad_program = link_program(QUAD_VERTEX_SHADER,
                                         QUAD_FRAGMENT_SHADER)
        self.mesh_vao, self.mesh_count = self._upload(*grid_mesh(MESH_COLS,
                                                                MESH_ROWS))
        quad = [0.0, 0.0, 0.0, 1.0, 1.0, 0.0, 1.0, 1.0]
        self.quad_vao, self.quad_count = self._upload(quad, 4)
        self._uniforms = {}

    def _upload(self, verts: list, count: int) -> tuple:
        import array
        vao = GL.glGenVertexArrays(1)
        GL.glBindVertexArray(vao)
        vbo = GL.glGenBuffers(1)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
        data = array.array("f", verts)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, data.itemsize * len(data),
                        data.tobytes(), GL.GL_STATIC_DRAW)
        GL.glEnableVertexAttribArray(0)
        GL.glVertexAttribPointer(0, 2, GL.GL_FLOAT, GL.GL_FALSE, 0, None)
        GL.glBindVertexArray(0)
        return vao, count

    def uniform(self, program: int, name: str) -> int:
        key = (program, name)
        if key not in self._uniforms:
            self._uniforms[key] = GL.glGetUniformLocation(program, name)
        return self._uniforms[key]

    # -- frame -----------------------------------------------------------

    def begin(self, width: int, height: int) -> None:
        GL.glViewport(0, 0, width, height)
        GL.glClearColor(0.0, 0.0, 0.0, 0.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_BLEND)
        # Premultiplied alpha: cairo hands us premultiplied pixels and the
        # cards are composited back-to-front, so this is the correct pair.
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)

    def fill(self, width: int, height: int, rect: tuple, colour: tuple) -> None:
        """A flat rectangle — the scrim, and anything else untextured."""
        GL.glUseProgram(self.quad_program)
        GL.glUniform2f(self.uniform(self.quad_program, "viewport"),
                       float(width), float(height))
        GL.glUniform4f(self.uniform(self.quad_program, "rect"), *rect)
        red, green, blue, alpha = colour
        GL.glUniform4f(self.uniform(self.quad_program, "colour_in"),
                       red * alpha, green * alpha, blue * alpha, alpha)
        GL.glUniform1i(self.uniform(self.quad_program, "textured"), 0)
        GL.glBindVertexArray(self.quad_vao)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, self.quad_count)

    def blit(self, width: int, height: int, rect: tuple, texture: int,
             alpha: float = 1.0) -> None:
        """A textured rectangle in screen space — labels and header text."""
        GL.glUseProgram(self.quad_program)
        GL.glUniform2f(self.uniform(self.quad_program, "viewport"),
                       float(width), float(height))
        GL.glUniform4f(self.uniform(self.quad_program, "rect"), *rect)
        GL.glUniform4f(self.uniform(self.quad_program, "colour_in"),
                       0.0, 0.0, 0.0, alpha)
        GL.glUniform1i(self.uniform(self.quad_program, "textured"), 1)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, texture)
        GL.glUniform1i(self.uniform(self.quad_program, "image"), 0)
        GL.glBindVertexArray(self.quad_vao)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, self.quad_count)

    def draw_cards(self, width: int, height: int, sphere: Sphere,
                   cards: list) -> None:
        """Every card, furthest first so nearer ones composite over them."""
        program = self.card_program
        GL.glUseProgram(program)
        GL.glUniform2f(self.uniform(program, "viewport"),
                       float(width), float(height))
        GL.glUniform2f(self.uniform(program, "centre"), *sphere.centre)
        GL.glUniform1f(self.uniform(program, "radius"), sphere.radius)
        GL.glUniform1f(self.uniform(program, "view_distance"),
                       sphere.view_distance)
        GL.glUniform2f(self.uniform(program, "step_rad"), *sphere.step_rad)
        GL.glUniform2f(self.uniform(program, "half_rad"), *sphere.half_rad)
        GL.glUniform1f(self.uniform(program, "curve"), sphere.curve)
        GL.glUniform1i(self.uniform(program, "face"), 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindVertexArray(self.mesh_vao)

        offset = self.uniform(program, "offset")
        flat_rect = self.uniform(program, "flat_rect")
        alpha = self.uniform(program, "alpha")
        tint = self.uniform(program, "tint")
        for card in sorted(cards, key=lambda c: c.z):
            if card.texture is None:
                continue
            GL.glUniform2f(offset, card.d_col, card.d_row)
            GL.glUniform4f(flat_rect, *card.flat_rect)
            GL.glUniform1f(alpha, card.alpha)
            GL.glUniform4f(tint, *card.tint)
            GL.glBindTexture(GL.GL_TEXTURE_2D, card.texture)
            GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, self.mesh_count)


def max_anisotropy() -> float:
    """Anisotropic filtering level the driver offers, 1.0 if none.

    Worth having here because every card except the facing one is a
    tilted surface: its texture is compressed hard along one axis and
    barely at all along the other. Isotropic mipmapping has to pick one
    level for both, so it blurs the axis that did not need it.
    """
    try:
        return float(GL.glGetFloatv(0x84FF))      # MAX_TEXTURE_MAX_ANISOTROPY
    except Exception:
        return 1.0


def upload_surface(surface, texture: int = None, mipmap: bool = True) -> int:
    """Turn a cairo ImageSurface into a texture.

    Cairo's ARGB32 is premultiplied and, on a little-endian machine, laid
    out as BGRA in memory — which GL will take directly, so there is no
    per-pixel conversion on the way to the GPU.
    """
    surface.flush()
    width, height = surface.get_width(), surface.get_height()
    if width < 1 or height < 1:
        return None
    if texture is None:
        texture = GL.glGenTextures(1)
    GL.glBindTexture(GL.GL_TEXTURE_2D, texture)
    GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 4)
    GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, surface.get_stride() // 4)
    GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, width, height, 0,
                    GL.GL_BGRA, GL.GL_UNSIGNED_BYTE, bytes(surface.get_data()))
    GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, 0)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER,
                       GL.GL_LINEAR_MIPMAP_LINEAR if mipmap else GL.GL_LINEAR)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S,
                       GL.GL_CLAMP_TO_EDGE)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T,
                       GL.GL_CLAMP_TO_EDGE)
    if mipmap:
        # Minified hard when a card is edge-on; mipmaps keep that from
        # turning into aliasing fizz.
        GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        level = max_anisotropy()
        if level > 1.0:
            GL.glTexParameterf(GL.GL_TEXTURE_2D, 0x84FE,   # MAX_ANISOTROPY
                               min(16.0, level))
    return texture
