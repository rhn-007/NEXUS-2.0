"""OpenGL renderer for the NEXUS entity.

One EntityRenderer owns the GPU resources for one OpenGL context. It draws the
shared simulation (controller.EntityController) and knows nothing about Qt
widgets: the widget gives it a current context, a size and a snapshot.

Cost per frame is a few dozen draw calls and a handful of uniforms; all
particles, filaments and rings are animated by the vertex shaders. The only
per-frame uploads are the occasional re-formed lightning filament.
"""

import math
import threading

import numpy as np
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLVertexArrayObject,
    QOpenGLVersionFunctionsFactory,
    QOpenGLVersionProfile,
)

from desktop.entity import shaders
from desktop.entity.geometry import (
    BOLT_SEGMENTS,
    COUNTS,
    MOTE_TRAIL,
    SPARK_TRAIL,
    SPOKE_PIECES,
    Geometry,
    rotation_matrix,
)

# OpenGL constants (PySide6 does not export them under these names).
GL_POINTS, GL_TRIANGLES, GL_TRIANGLE_STRIP = 0x0000, 0x0004, 0x0005
GL_FLOAT, GL_BLEND, GL_ONE, GL_ZERO = 0x1406, 0x0BE2, 1, 0
GL_COLOR_BUFFER_BIT = 0x4000
GL_TEXTURE_2D, GL_TEXTURE0 = 0x0DE1, 0x84C0
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER = 0x2801, 0x2800
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T = 0x2802, 0x2803
GL_LINEAR, GL_CLAMP_TO_EDGE = 0x2601, 0x812F
GL_PROGRAM_POINT_SIZE, GL_DEPTH_TEST, GL_FRAMEBUFFER = 0x8642, 0x0B71, 0x8D40
GL_RGBA16F, GL_RGBA8 = 0x881A, 0x8058
GL_ARRAY_BUFFER = 0x8892

# Quality presets. `density` scales particle / filament counts, `levels` is the
# number of bloom levels, `bloom` the bloom strength.
QUALITY = {
    "low":       dict(density=0.38, levels=2, bloom=0.70, fps=30),
    "balanced":  dict(density=0.72, levels=4, bloom=0.62, fps=60),
    "high":      dict(density=1.00, levels=4, bloom=0.62, fps=60),
    "companion": dict(density=0.60, levels=3, bloom=0.66, fps=60),
}
import os
DEBUG = os.environ.get("NEXUS_ENTITY_DEBUG") == "1"
ONLY = set(filter(None, os.environ.get("NEXUS_ENTITY_ONLY", "").split(",")))
SPHERE = 0.60            # sphere radius as a share of half the viewport

_geometry = None
_geometry_lock = threading.Lock()


def geometry():
    """The shared static geometry (built once per process; safe to call from a thread)."""
    global _geometry
    with _geometry_lock:
        if _geometry is None:
            _geometry = Geometry()
        return _geometry


class RendererError(RuntimeError):
    """The OpenGL setup failed; the host should fall back to the CPU orb."""


class _Layer:
    """One VBO + VAO holding rows of 12 floats."""

    def __init__(self, gl, helper, data, instanced, corner_buffer=None):
        self.data = np.ascontiguousarray(data, dtype=np.float32)
        self.rows = len(self.data)
        self.instanced = instanced
        self.vao = QOpenGLVertexArrayObject()
        self.vao.create()
        self.vao.bind()
        self.vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.vbo.create()
        self.vbo.setUsagePattern(QOpenGLBuffer.UsagePattern.DynamicDraw)
        self.vbo.bind()
        self.vbo.allocate(self.data.tobytes(), self.data.nbytes)
        if instanced:
            corner_buffer.bind()
            helper.enableAttributeArray(0)
            helper.setAttributeBuffer(0, GL_FLOAT, 0, 2, 8)
            gl.glVertexAttribDivisor(0, 0)
            self.vbo.bind()
            first = 1
        else:
            first = 0
        for slot in range(3):
            index = first + slot
            helper.enableAttributeArray(index)
            helper.setAttributeBuffer(index, GL_FLOAT, slot * 16, 4, 48)
            gl.glVertexAttribDivisor(index, 1 if instanced else 0)
        self.vao.release()

    def write_rows(self, first_row, rows):
        rows = np.ascontiguousarray(rows, dtype=np.float32)
        self.data[first_row:first_row + len(rows)] = rows
        self.vbo.bind()
        self.vbo.write(first_row * 48, rows.tobytes(), rows.nbytes)
        self.vbo.release()

    def destroy(self):
        self.vbo.destroy()
        self.vao.destroy()


class EntityRenderer:
    """Draws the entity into the currently bound framebuffer. Needs a current GL 3.3 context."""

    def __init__(self, context):
        self.context = context
        fmt = context.format()
        if (fmt.majorVersion(), fmt.minorVersion()) < (3, 3):
            raise RendererError(f"OpenGL 3.3 is required (got {fmt.majorVersion()}.{fmt.minorVersion()})")
        self.gl = QOpenGLVersionFunctionsFactory.get(QOpenGLVersionProfile(fmt), context)
        if self.gl is None:
            raise RendererError("OpenGL 3.3 core functions are not available")
        gl = self.gl
        gl.initializeOpenGLFunctions()

        self.geo = geometry()
        self.size = (0, 0)
        self._targets = []
        self._targets_hdr = os.environ.get("NEXUS_ENTITY_LDR") != "1"
        self._bolt_seq = 0

        self.seg_program = self._program(shaders.SEGMENT_VERTEX, shaders.SEGMENT_FRAGMENT)
        self.pt_program = self._program(shaders.POINT_VERTEX, shaders.POINT_FRAGMENT)
        self.down_program = self._program(shaders.FULLSCREEN_VERTEX, shaders.DOWN_FRAGMENT)
        self.up_program = self._program(shaders.FULLSCREEN_VERTEX, shaders.UP_FRAGMENT)
        self.comp_program = self._program(shaders.FULLSCREEN_VERTEX, shaders.COMPOSITE_FRAGMENT)

        self.corner = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.corner.create()
        self.corner.bind()
        corners = np.array([0, -1, 0, 1, 1, -1, 1, 1], dtype=np.float32)
        self.corner.allocate(corners.tobytes(), corners.nbytes)
        self.corner.release()

        self.empty_vao = QOpenGLVertexArrayObject()
        self.empty_vao.create()

        geo = self.geo
        seg = geo.segments
        pts = geo.points
        self.layers = {name: _Layer(gl, self.seg_program, data, True, self.corner) for name, data in seg.items()}
        self.layers.update({name: _Layer(gl, self.seg_program, data, False) for name, data in pts.items()})

        self._locations = {}
        self.ring_angle0 = np.array([geo.ring_u0, geo.ring_v0])      # (2, 8, 3)

    # ------------------------------------------------------------------ setup helpers

    def _program(self, vertex, fragment):
        program = QOpenGLShaderProgram()
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vertex.lstrip()):
            raise RendererError("vertex shader: " + program.log())
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fragment.lstrip()):
            raise RendererError("fragment shader: " + program.log())
        if not program.link():
            raise RendererError("shader link: " + program.log())
        return program

    def _loc(self, program, name):
        key = (id(program), name)
        loc = self._locations.get(key)
        if loc is None:
            loc = program.uniformLocation(name)
            self._locations[key] = loc
        return loc

    def _u1(self, program, name, value):
        self.gl.glUniform1f(self._loc(program, name), float(value))

    def _u1i(self, program, name, value):
        self.gl.glUniform1i(self._loc(program, name), int(value))

    def _u2(self, program, name, a, b):
        self.gl.glUniform2f(self._loc(program, name), float(a), float(b))

    def _u4(self, program, name, a, b, c, d):
        self.gl.glUniform4f(self._loc(program, name), float(a), float(b), float(c), float(d))

    def _u4v(self, program, name, array):
        array = np.ascontiguousarray(array, dtype=np.float32)
        self.gl.glUniform4fv(self._loc(program, name), len(array), array.reshape(-1))

    def _u1v(self, program, name, array):
        array = np.ascontiguousarray(array, dtype=np.float32)
        self.gl.glUniform1fv(self._loc(program, name), len(array), array)

    def _mat3(self, program, name, matrix):
        flat = np.ascontiguousarray(np.asarray(matrix, dtype=np.float32).T).reshape(-1)
        self.gl.glUniformMatrix3fv(self._loc(program, name), 1, 0, flat)

    # ------------------------------------------------------------------ targets

    def resize(self, width, height, levels):
        """(Re)create the render targets for a viewport of width x height device pixels."""
        self._free_targets()
        self.size = (int(width), int(height))
        self.levels = max(1, int(levels))
        self._targets = []
        w, h = self.size
        for level in range(self.levels + 1):           # 0 = full size scene, then halves
            tw, th = max(2, w >> level), max(2, h >> level)
            target = self._make_target(tw, th)
            self._targets.append((target, tw, th))

    def _make_target(self, width, height):
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setInternalTextureFormat(GL_RGBA16F if self._targets_hdr else GL_RGBA8)
        target = QOpenGLFramebufferObject(width, height, fmt)
        if not target.isValid() and self._targets_hdr:
            self._targets_hdr = False                  # drivers without float targets
            return self._make_target(width, height)
        if not target.isValid():
            raise RendererError("could not create an off-screen render target")
        gl = self.gl
        gl.glBindTexture(GL_TEXTURE_2D, target.texture())
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        return target

    def _free_targets(self):
        self._targets = []

    # ------------------------------------------------------------------ frame

    def render(self, snap, quality, density_scale, levels, default_fbo, dpr, bloom_scale=1.0):
        """Draw one frame of `snap` (a controller snapshot) into `default_fbo`."""
        gl = self.gl
        width, height = self.size
        if width < 4 or height < 4 or not self._targets:
            return
        q = QUALITY.get(quality, QUALITY["balanced"])
        density = max(0.15, min(1.0, q["density"] * density_scale))

        self._apply_bolts(snap["bolt_log"])
        self._draw_scene(snap, density, dpr)
        self._blur(min(levels, self.levels))
        self._composite(snap, default_fbo, q["bloom"] * bloom_scale, min(levels, self.levels))

    # -- scene -------------------------------------------------------------------

    def _apply_bolts(self, log):
        bolts = self.layers["bolts"]
        for seq, pick, seed in log:
            if seq <= self._bolt_seq:
                continue
            self._bolt_seq = seq
            slot = int(pick * COUNTS["bolts"]) % COUNTS["bolts"]
            bolts.write_rows(slot * BOLT_SEGMENTS, self.geo.make_bolt(slot, seed))

    def _common_uniforms(self, program, snap, radius, dpr, side, disperse=0.0):
        gl = self.gl
        width, height = self.size
        p = snap["params"]
        t = snap["t"]
        yaw = snap["yaw"]
        pitch = 0.40 + 0.06 * math.sin(0.21 * t)
        roll = 0.10 * math.sin(0.13 * t)
        shell = rotation_matrix(yaw, pitch, roll)
        inner = rotation_matrix(-yaw * 1.6 + 0.8, pitch * 0.6 - 0.2, roll * 2.0)
        spoke = rotation_matrix(yaw * 0.55 + 2.0, pitch + 0.3, -roll)
        self._mat3(program, "uRotShell", shell)
        self._mat3(program, "uRotInner", inner)
        self._mat3(program, "uRotSpoke", spoke)
        self._u2(program, "uHalf", width / 2.0, height / 2.0)
        self._u1(program, "uRadius", radius)
        self._u1(program, "uDpr", dpr)
        self._u1(program, "uLineW", 1.25 * dpr * min(1.6, max(0.85, side / 760.0)))
        self._u1(program, "uPointScale", min(1.7, max(0.75, side / 640.0)))
        self._u4(program, "uClk", *snap["clk"])
        inward = 2.0 * p["inward"] - 1.0
        self._u4(program, "uP1", snap["energy"], p["inward"], snap["level"], snap["dim"])
        self._u4(program, "uP2", snap["ride"], max(-1.0, min(1.0, inward * 2.0)),
                 snap["core"] * snap["gates"]["core"], disperse)

        # Ring bases follow each ring's own integrated angle.
        u0, v0 = self.geo.ring_u0, self.geo.ring_v0
        ang = np.array(snap["ring_angle"])
        c, s = np.cos(ang)[:, None], np.sin(ang)[:, None]
        u = c * u0 + s * v0
        v = -s * u0 + c * v0
        pad = np.zeros((8, 1))
        self._u4v(program, "uRingU", np.hstack((u, pad)))
        self._u4v(program, "uRingV", np.hstack((v, pad)))
        self._u1v(program, "uRingBoost", np.array(snap["ring_boost"]))
        self._u4v(program, "uRingGeom", self.geo.ring_geom)
        self._u4v(program, "uRingDash", self.geo.ring_dash)
        self._u4v(program, "uRingBump", self.geo.ring_bump)

    def _draw_scene(self, snap, density, dpr):
        gl = self.gl
        target, width, height = self._targets[0]
        target.bind()
        gl.glViewport(0, 0, width, height)
        gl.glDisable(GL_DEPTH_TEST)
        gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        gl.glClear(GL_COLOR_BUFFER_BIT)
        gl.glEnable(GL_BLEND)
        gl.glBlendFunc(GL_ONE, GL_ONE)
        gl.glEnable(GL_PROGRAM_POINT_SIZE)

        side = float(min(width, height)) / dpr
        breath = 1.0 + 0.022 * math.sin(math.tau * 0.21 * snap["t"]) + 0.07 * snap["level"] \
            + 0.04 * snap["success"]
        radius = min(width, height) * 0.5 * SPHERE * breath

        p = snap["params"]
        g = snap["gates"]
        gain = 0.58 + 0.50 * snap["energy"]
        geo = self.geo
        disperse = snap["success"] * snap["success"]
        count = lambda total, unit=1: max(unit, int(total * density) // unit * unit)

        # --- lines
        prog = self.seg_program
        prog.bind()
        self._common_uniforms(prog, snap, radius, dpr, side, disperse)

        rows = self.layers["frags"].rows
        arc_start = geo.frag_arc_start
        self._instanced(prog, "frags", 0, gain * g["shell"], 0, count(arc_start))
        self._instanced(prog, "frags", 0, gain * g["shell"], arc_start, count(rows - arc_start))
        self._instanced(prog, "rings", 2, gain * g["rings"] * 1.0, 0, None)
        if density > 0.45:
            self._instanced(prog, "ticks", 5, gain * g["rings"], 0, None)
        self._instanced(prog, "tiles", 6, gain * g["rings"], 0, None)
        self._instanced(prog, "spokes", 1, gain * g["spokes"] * 0.8, 0,
                        count(self.layers["spokes"].rows, SPOKE_PIECES))
        self._instanced(prog, "bolts", 3, gain * g["live"] * 0.9, 0,
                        count(self.layers["bolts"].rows, BOLT_SEGMENTS))

        # core: reactor ring (tilted, turning) and spiral arms
        spin = snap["core_spin"]
        ring_rot = rotation_matrix(spin, 0.55 + 0.2 * math.sin(snap["t"] * 0.4), 0.3)
        self._mat3(prog, "uExtra", ring_rot)
        self._instanced(prog, "corering", 4, gain * g["core"] * 1.7, 0, None)
        swirl = rotation_matrix(0.0, 0.0, -snap["swirl"])
        tilt1 = rotation_matrix(0.0, 0.9, 0.0)
        self._mat3(prog, "uExtra", tilt1 @ swirl)
        self._instanced(prog, "arms", 8, gain * g["core"] * 0.35, 0, None)
        tilt2 = rotation_matrix(0.9, -0.5, 0.0)
        self._mat3(prog, "uExtra", tilt2 @ swirl * 0.8)
        self._instanced(prog, "arms", 8, gain * g["core"] * 0.22, 0, None)

        # pulse rings leaving (or entering) the core
        for born, strength, kind in snap["waves"]:
            life = 1.0 if kind > 0 else 1.15
            age = (snap["t"] - born) / life
            if not 0.0 <= age < 1.0:
                continue
            reach = 0.18 + 1.25 * age if kind > 0 else 1.35 - 1.17 * age
            fade = (1.0 - age) ** 1.5 if kind > 0 else math.sin(math.pi * min(1.0, age * 1.0)) ** 1.2
            self._u4(prog, "uWave", reach, strength * fade * 1.4 * g["live"] + 0.0, 0.0, 0.0)
            self._instanced(prog, "wave", 7, gain, 0, None)
        prog.release()

        # --- points
        prog = self.pt_program
        prog.bind()
        self._common_uniforms(prog, snap, radius, dpr, side, disperse)
        self._mat3(prog, "uExtra", tilt1 @ swirl)
        self._points(prog, "dust", 0, gain * g["dust"], count(COUNTS["dust"]))
        self._points(prog, "bands", 2, gain * g["shell"], count(self.layers["bands"].rows))
        self._points(prog, "cloud", 1, gain * g["core"] * 0.4, count(COUNTS["cloud"]))
        self._points(prog, "arms", 8, gain * g["core"] * 0.7, None)
        self._mat3(prog, "uExtra", tilt2 @ swirl * 0.8)
        self._points(prog, "arms", 8, gain * g["core"] * 0.7, None)
        motes = count(COUNTS["motes"], 1)
        self._points(prog, "motes_ring", 3, gain * g["rings"], self._trail_prefix("motes_ring", motes, MOTE_TRAIL))
        self._points(prog, "motes_spoke", 4, gain * g["rings"], self._trail_prefix("motes_spoke", motes, MOTE_TRAIL))
        self._points(prog, "sparks", 5, gain * g["live"], count(COUNTS["sparks"] * SPARK_TRAIL, SPARK_TRAIL))
        self._points(prog, "bokeh", 6, gain * g["shell"], None)
        self._points(prog, "hot", 7, gain * g["core"], None)
        prog.release()
        gl.glDisable(GL_BLEND)
        if DEBUG and not getattr(self, "_dumped", False):
            self._dumped = True
            img = target.toImage()
            import numpy as _np
            ptr = img.constBits()
            arr = _np.frombuffer(ptr, dtype=_np.uint8).reshape(img.height(), img.width(), -1)
            print("scene readback max", int(arr.max()), "nonzero", int((arr[..., :3].max(axis=2) > 0).sum()), img.format())
        target.release()

    def _trail_prefix(self, name, motes, trail):
        rows = self.layers[name].rows
        return min(rows, max(trail, int(motes * rows / max(1, COUNTS["motes"])) // trail * trail))

    def _instanced(self, prog, name, mode, gain, first, count):
        layer = self.layers[name]
        if ONLY and name not in ONLY:
            return
        total = layer.rows if count is None else count
        if total <= 0 or gain <= 0.001:
            return
        self._u1i(prog, "uMode", mode)
        self._u1(prog, "uGain", gain)
        layer.vao.bind()
        self.gl.glDrawArraysInstanced(GL_TRIANGLE_STRIP, 0, 4, total) if first == 0 \
            else self._draw_from(layer, first, total)
        layer.vao.release()
        self._check("lines " + name)

    def _draw_from(self, layer, first, total):
        """Instanced draw starting at row `first`: re-point the instance attributes."""
        gl = self.gl
        layer.vbo.bind()
        for slot in range(3):
            self.seg_program.setAttributeBuffer(1 + slot, GL_FLOAT, first * 48 + slot * 16, 4, 48)
        gl.glDrawArraysInstanced(GL_TRIANGLE_STRIP, 0, 4, total)
        for slot in range(3):                    # restore for the next draw
            self.seg_program.setAttributeBuffer(1 + slot, GL_FLOAT, slot * 16, 4, 48)

    def _check(self, what):
        if DEBUG:
            err = self.gl.glGetError()
            if err:
                print(f"GL error 0x{err:x} after {what}")

    def _points(self, prog, name, mode, gain, count):
        layer = self.layers[name]
        if ONLY and name not in ONLY:
            return
        total = layer.rows if count is None else min(count, layer.rows)
        if total <= 0 or gain <= 0.001:
            return
        self._u1i(prog, "uPMode", mode)
        self._u1(prog, "uGain", gain)
        layer.vao.bind()
        self.gl.glDrawArrays(GL_POINTS, 0, total)
        layer.vao.release()
        self._check("points " + name)

    # -- bloom ---------------------------------------------------------------------

    def _fullscreen(self):
        self.empty_vao.bind()
        self.gl.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.empty_vao.release()

    def _bind_texture(self, target, unit=0):
        self.gl.glActiveTexture(GL_TEXTURE0 + unit)
        self.gl.glBindTexture(GL_TEXTURE_2D, target.texture())

    def _blur(self, levels):
        gl = self.gl
        gl.glDisable(GL_BLEND)
        prog = self.down_program
        prog.bind()
        self._u1i(prog, "uTex", 0)
        for level in range(1, levels + 1):
            src, sw, sh = self._targets[level - 1]
            dst, dw, dh = self._targets[level]
            dst.bind()
            gl.glViewport(0, 0, dw, dh)
            self._bind_texture(src)
            self._u2(prog, "uTexel", 1.0 / sw, 1.0 / sh)
            self._fullscreen()
        prog.release()

        prog = self.up_program
        prog.bind()
        self._u1i(prog, "uTex", 0)
        gl.glEnable(GL_BLEND)
        gl.glBlendFunc(GL_ONE, GL_ONE)
        for level in range(levels, 1, -1):
            src, sw, sh = self._targets[level]
            dst, dw, dh = self._targets[level - 1]
            dst.bind()
            gl.glViewport(0, 0, dw, dh)
            self._bind_texture(src)
            self._u2(prog, "uTexel", 1.0 / sw, 1.0 / sh)
            self._fullscreen()
        gl.glDisable(GL_BLEND)
        prog.release()

    def _composite(self, snap, default_fbo, bloom_gain, levels):
        gl = self.gl
        width, height = self.size
        gl.glBindFramebuffer(GL_FRAMEBUFFER, default_fbo)
        gl.glViewport(0, 0, width, height)
        gl.glDisable(GL_BLEND)
        gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        gl.glClear(GL_COLOR_BUFFER_BIT)
        prog = self.comp_program
        prog.bind()
        scene = self._targets[0][0]
        bloom = self._targets[1][0] if levels >= 1 else self._targets[0][0]
        self._bind_texture(scene, 0)
        self._bind_texture(bloom, 1)
        self._u1i(prog, "uScene", 0)
        self._u1i(prog, "uBloom", 1)
        radius = min(width, height) * 0.5 * SPHERE
        g = snap["gates"]
        core = snap["core"] * g["core"]
        self._u1(prog, "uBloomGain", bloom_gain * 1.6)
        self._u2(prog, "uCenter", width / 2.0, height / 2.0)
        self._u1(prog, "uGlow", 0.0 if os.environ.get("NEXUS_NOGLOW") else 0.11 * core)
        self._u1(prog, "uSigma", radius * 0.34)
        self._u1(prog, "uWarn", snap["warn"])
        self._fullscreen()
        prog.release()
        gl.glActiveTexture(GL_TEXTURE0)

    # ------------------------------------------------------------------ cleanup

    def destroy(self):
        for layer in self.layers.values():
            layer.destroy()
        self.layers = {}
        self._targets = []
