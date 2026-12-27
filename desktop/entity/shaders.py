"""GLSL for the NEXUS entity (OpenGL 3.3 core).

Layout of the picture:

  1. Every layer adds light into one floating-point image (additive blending).
     Lines are drawn as instanced quads that are widened in screen space, with
     a smooth cross-section, so they stay crisp and anti-aliased at any size.
     Points are soft sprites. All animation happens here, from a few uniforms.
  2. A small dual-Kawase blur chain turns that image into a controlled bloom.
  3. The composite pass adds the sharp image, the bloom and the core glow,
     tone-maps, applies the amber colour ramp and writes premultiplied alpha.

The mode numbers (uMode for lines, uPMode for points) match the builders in
geometry.py; each branch says which attributes it reads.
"""

COMMON = """
#version 330 core
const float PI  = 3.14159265;
const float TAU = 6.28318531;

uniform vec2  uHalf;        // half of the viewport in device pixels
uniform float uRadius;      // sphere radius in device pixels (breathing included)
uniform float uDpr;
uniform float uGain;        // gain of this draw (layer gate included)
uniform float uLineW;       // line width in device pixels
uniform float uPointScale;  // point size scale
uniform mat3  uRotShell;
uniform mat3  uRotInner;
uniform mat3  uRotSpoke;
uniform mat3  uExtra;       // core ring / spiral arm orientation (inner space)
uniform vec4  uClk;         // clocks: t, flow, band, ring (all wrap seamlessly)
uniform vec4  uP1;          // energy, inward, level, dim
uniform vec4  uP2;          // ride clock, trail direction, core level, disperse
uniform vec4  uRingU[8];
uniform vec4  uRingV[8];
uniform float uRingBoost[8];
uniform vec4  uRingGeom[16];   // scale, flatten, brightness, ring id
uniform vec4  uRingDash[16];   // cycles, cycles/s, duty
uniform vec4  uRingBump[16];   // arc A, arc B, speed A, speed B
uniform vec4  uWave;           // radius, strength

vec3 ringPoint(int line, float theta, float dScale) {
    vec4 g = uRingGeom[line];
    int id = int(g.w + 0.5);
    float sc = g.x + dScale;
    return sc * cos(theta) * uRingU[id].xyz + sc * g.y * sin(theta) * uRingV[id].xyz;
}

float arcBump(float angle, float width) {
    float w = mod(angle + PI, TAU) - PI;
    return exp(-(w / width) * (w / width));
}

float ringWeight(int line, float theta) {
    vec4 g = uRingGeom[line];
    vec4 b = uRingBump[line];
    float a  = arcBump(theta - (b.x + b.z * uClk.w), 0.42);
    float bb = arcBump(theta - (b.y + b.w * uClk.w), 0.28);
    return 1.8 * g.z * (0.60 + 2.3 * a + 1.6 * bb) * (0.8 + 0.5 * uP1.z)
           * uRingBoost[int(g.w + 0.5)];
}

float ringGate(int line, float theta) {
    vec4 d = uRingDash[line];
    return step(fract(theta / TAU * d.x + uClk.w * d.y), d.z);
}

// Depth dims the far side; a limb term keeps the middle of the sphere see-through.
float depthWeight(float z, float limbFloor, float limbPow) {
    float depth = 0.40 + 0.60 * clamp((z + 1.0) * 0.5, 0.0, 1.0);
    float edge = pow(clamp(1.0 - z * z, 0.0, 1.0), limbPow);
    return depth * (limbFloor + (1.0 - limbFloor) * edge);
}

vec2 toPixels(vec3 p) {
    return p.xy * (uRadius / (1.0 - 0.12 * p.z));
}

float hash11(float x) {
    return fract(sin(x * 91.3458) * 47453.5453);
}
"""

SEGMENT_VERTEX = COMMON + """
layout(location = 0) in vec2 aCorner;   // (0|1 along the line, -1|+1 across it)
layout(location = 1) in vec4 iA;
layout(location = 2) in vec4 iB;
layout(location = 3) in vec4 iP;
uniform int uMode;
out float vSide;
out float vW;

void main() {
    vec3 ra, rb;
    float wa = 0.0, wb = 0.0, widthMul = 1.0;
    float limbFloor = 1.0, limbPow = 1.0;
    float energy = uP1.x, inward = uP1.y, level = uP1.z, dim = uP1.w;

    if (uMode == 0) {                                   // circuit fragments on the shell
        ra = uRotShell * iA.xyz;  rb = uRotShell * iB.xyz;
        float blink = 0.5 + 0.5 * clamp(1.6 * sin(uClk.x * iP.z + iP.y), -1.0, 1.0);
        wa = wb = iP.x * (0.35 + 0.9 * blink);
        limbFloor = 0.22; limbPow = 1.1;
    } else if (uMode == 1) {                            // spokes: a pulse travels along each
        ra = uRotSpoke * iA.xyz;  rb = uRotSpoke * iB.xyz;
        float at = mod(uClk.y * iP.y + iP.z, 1.5) - 0.25;
        float alive = mix(0.12, 1.0, smoothstep(dim - 0.10, dim, iP.w));
        float pa = exp(-pow((iA.w - at) / 0.10, 2.0));
        float pb = exp(-pow((iB.w - at) / 0.10, 2.0));
        float boost = 0.6 + 0.8 * inward;
        wa = iP.x * (0.16 + 0.85 * pa * boost) * alive;
        wb = iP.x * (0.16 + 0.85 * pb * boost) * alive;
        widthMul = 0.7;
    } else if (uMode == 2) {                            // orbital rings (broken, dashed, arcs)
        int line = int(iA.x + 0.5);
        ra = uRotShell * ringPoint(line, iA.y, 0.0);
        rb = uRotShell * ringPoint(line, iB.y, 0.0);
        float gate = ringGate(line, 0.5 * (iA.y + iB.y));
        float dash = 0.12 + 0.62 * gate;
        wa = dash * ringWeight(line, iA.y);
        wb = dash * ringWeight(line, iB.y);
        widthMul = 1.5;
    } else if (uMode == 3) {                            // lightning filaments
        ra = uRotSpoke * iA.xyz;  rb = uRotSpoke * iB.xyz;
        float flick = 0.45 + 0.55 * pow(sin(uClk.x * iP.z + iP.y), 2.0);
        wa = wb = iP.x * flick * (0.5 + 0.6 * energy + 0.8 * level);
    } else if (uMode == 4) {                            // hollow reactor ring in the core
        ra = uRotInner * (uExtra * iA.xyz);  rb = uRotInner * (uExtra * iB.xyz);
        wa = wb = iP.x * (0.7 + 0.8 * uP2.z);
        widthMul = 1.2;
    } else if (uMode == 5) {                            // tick marks on the rings
        int line = int(iA.x + 0.5);
        ra = uRotShell * ringPoint(line, iA.y, iA.z);
        rb = uRotShell * ringPoint(line, iA.y, iA.w);
        wa = wb = iP.x * uRingBoost[int(uRingGeom[line].w + 0.5)];
    } else if (uMode == 6) {                            // data tiles sliding along rings
        int line = int(iA.x + 0.5);
        float centre = iA.y + iA.z * uClk.w;
        ra = uRotShell * ringPoint(line, centre - 0.5 * iA.w, 0.0);
        rb = uRotShell * ringPoint(line, centre + 0.5 * iA.w, 0.0);
        wa = wb = iP.x * uRingBoost[int(uRingGeom[line].w + 0.5)];
        widthMul = iP.y;
    } else if (uMode == 7) {                            // pulse ring from / to the core
        ra = vec3(iA.xy * uWave.x, 0.0);  rb = vec3(iB.xy * uWave.x, 0.0);
        wa = wb = uWave.y;
        widthMul = 1.0;
    } else {                                            // 8: spiral arms (thin line)
        ra = uRotInner * (uExtra * iA.xyz);  rb = uRotInner * (uExtra * iB.xyz);
        wa = wb = iP.x * (0.5 + 0.7 * uP2.z);
    }

    float da = (uMode == 7) ? 1.0 : depthWeight(ra.z, limbFloor, limbPow);
    float db = (uMode == 7) ? 1.0 : depthWeight(rb.z, limbFloor, limbPow);
    vec2 sa = toPixels(ra), sb = toPixels(rb);
    vec2 d = sb - sa;
    float len = length(d);
    vec2 dir = len > 1e-4 ? d / len : vec2(1.0, 0.0);
    vec2 nrm = vec2(-dir.y, dir.x);
    float hw = 0.5 * uLineW * widthMul + 0.75 * uDpr;      // half width plus the soft fringe
    vec2 pos = mix(sa, sb, aCorner.x) + dir * (aCorner.x * 2.0 - 1.0) * hw * 0.6
             + nrm * aCorner.y * hw;
    vSide = aCorner.y;
    vW = mix(wa * da, wb * db, aCorner.x) * uGain;
    gl_Position = vec4(pos / uHalf, 0.0, 1.0);
}
"""

SEGMENT_FRAGMENT = """
#version 330 core
in float vSide;
in float vW;
out vec4 o;
void main() {
    float k = 1.0 - vSide * vSide;
    o = vec4(vW * k * k, 0.0, 0.0, 1.0);
}
"""

POINT_VERTEX = COMMON + """
layout(location = 0) in vec4 aA;
layout(location = 1) in vec4 aB;
layout(location = 2) in vec4 aC;
uniform int uPMode;
out float vW;
out float vKind;           // 0 sharp, 1 soft out-of-focus, 2 hot

void main() {
    vec3 r;
    float w = 0.0, size = 2.0, limbFloor = 1.0, limbPow = 1.0, kind = 0.0;
    float energy = uP1.x, level = uP1.z;
    float disperse = uP2.w;

    if (uPMode == 0) {                                  // shell dust
        float spread = 1.0 + disperse * (0.05 + 0.10 * hash11(aB.x));
        r = uRotShell * (aA.xyz * spread);
        w = aA.w * (0.7 + 0.3 * sin(uClk.x * aB.y + aB.x));
        limbFloor = 0.16; limbPow = 1.3;
        size = 1.5 + 1.2 * min(w, 2.5);
    } else if (uPMode == 1) {                           // inner cloud
        r = uRotInner * aA.xyz;
        w = aA.w * (0.6 + 0.8 * energy) * (0.6 + 0.4 * sin(uClk.x * 1.28125 + aB.x));
        size = 2.0 + 1.55 * min(w, 2.0);
    } else if (uPMode == 2) {                           // tilted bands of dust
        vec3 axis = aA.xyz, u = aC.xyz;
        vec3 v = cross(axis, u);
        float psi = aB.y + aB.z * uClk.z;
        vec3 ring = cos(psi) * u + sin(psi) * v;
        r = uRotShell * ((cos(aB.x) * axis + sin(aB.x) * ring) * aB.w);
        w = aA.w * 1.5;
        limbFloor = 0.55;
        size = 1.5 + 1.0 * min(w, 2.0);
    } else if (uPMode == 3) {                           // particles riding the rings
        int line = int(aA.x + 0.5);
        float theta = aA.y + aA.z * uClk.y - aA.w * 0.022 * sign(aA.z);
        r = uRotShell * ringPoint(line, theta, 0.0);
        w = 2.6 * pow(1.0 - aA.w / 7.0, 1.6);
        size = 2.2 + 1.4 * (1.0 - aA.w / 7.0);
    } else if (uPMode == 4) {                           // particles riding spokes toward the core
        float pos = fract(aB.w + uP2.x);
        float behind = aA.w * 0.018 * uP2.y;
        float s = clamp(pos - behind, 0.0, 1.0);
        r = uRotSpoke * (aA.xyz + (aB.xyz - aA.xyz) * s);
        w = 2.4 * pow(1.0 - aA.w / 7.0, 1.6);
        size = 2.2 + 1.4 * (1.0 - aA.w / 7.0);
    } else if (uPMode == 5) {                           // sparks thrown off the surface
        float awake = clamp(0.18 + 0.55 * energy + 1.1 * level, 0.0, 1.0);
        float alive = clamp((awake - aA.w) * 10.0, 0.0, 1.0);
        float life = fract(uClk.x * aB.w + aC.x - aC.y * 0.035);
        vec3 p = aA.xyz * (1.0 + (0.42 + 0.35 * disperse) * life) + aB.xyz * (0.16 * life * life);
        r = uRotShell * p;
        w = pow(1.0 - life, 1.3) * (1.0 - aC.y / 6.0) * 2.4 * alive;
        size = 2.0 + 1.6 * (1.0 - life);
    } else if (uPMode == 6) {                           // soft out-of-focus lights
        r = uRotShell * aA.xyz;
        w = aA.w * 0.30 * (0.55 + 0.45 * sin(uClk.x * 0.59375 + aB.x));
        size = 0.075 * uRadius / uDpr * (0.6 + aA.w);
        kind = 1.0;
    } else if (uPMode == 7) {                           // the white-hot centre
        r = uRotInner * aA.xyz;
        w = aA.w * 0.6 * (0.5 + uP2.z);
        size = 0.020 * uRadius / uDpr;
        kind = 2.0;
    } else {                                            // 8: sparkles along the spiral arms
        r = uRotInner * (uExtra * aA.xyz);
        w = aA.w * (0.5 + 0.7 * uP2.z);
        size = 1.5 + 1.0 * min(w, 2.0);
    }

    float depth = depthWeight(r.z, limbFloor, limbPow);
    vec2 px = toPixels(r);
    vW = w * depth * uGain;
    vKind = kind;
    gl_PointSize = max(1.0, size * uPointScale * uDpr);
    gl_Position = vec4(px / uHalf, 0.0, 1.0);
}
"""

POINT_FRAGMENT = """
#version 330 core
in float vW;
in float vKind;
out vec4 o;
void main() {
    vec2 c = gl_PointCoord * 2.0 - 1.0;
    float d2 = dot(c, c);
    if (d2 > 1.0) discard;
    float k;
    if (vKind < 0.5)      k = (1.0 - d2) * (1.0 - d2);
    else if (vKind < 1.5) k = exp(-d2 * 3.2) * (1.0 - d2);
    else                  k = 0.55 * exp(-d2 * 9.0) + 0.45 * (1.0 - d2) * (1.0 - d2);
    o = vec4(vW * k, 0.0, 0.0, 1.0);
}
"""

FULLSCREEN_VERTEX = """
#version 330 core
out vec2 vUv;
void main() {
    vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
    vUv = p;
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""

DOWN_FRAGMENT = """
#version 330 core
in vec2 vUv;
uniform sampler2D uTex;
uniform vec2 uTexel;          // size of one texel of the source
out vec4 o;
void main() {
    vec4 s = texture(uTex, vUv) * 4.0;
    s += texture(uTex, vUv + vec2(-uTexel.x, -uTexel.y));
    s += texture(uTex, vUv + vec2( uTexel.x, -uTexel.y));
    s += texture(uTex, vUv + vec2(-uTexel.x,  uTexel.y));
    s += texture(uTex, vUv + vec2( uTexel.x,  uTexel.y));
    o = s / 8.0;
}
"""

UP_FRAGMENT = """
#version 330 core
in vec2 vUv;
uniform sampler2D uTex;
uniform vec2 uTexel;          // size of one texel of the (smaller) source
out vec4 o;
void main() {
    vec2 h = uTexel * 0.5;
    vec4 s = texture(uTex, vUv + vec2(-2.0 * h.x, 0.0));
    s += texture(uTex, vUv + vec2(-h.x,  h.y)) * 2.0;
    s += texture(uTex, vUv + vec2(0.0,  2.0 * h.y));
    s += texture(uTex, vUv + vec2( h.x,  h.y)) * 2.0;
    s += texture(uTex, vUv + vec2( 2.0 * h.x, 0.0));
    s += texture(uTex, vUv + vec2( h.x, -h.y)) * 2.0;
    s += texture(uTex, vUv + vec2(0.0, -2.0 * h.y));
    s += texture(uTex, vUv + vec2(-h.x, -h.y)) * 2.0;
    o = s / 12.0;
}
"""

COMPOSITE_FRAGMENT = """
#version 330 core
in vec2 vUv;
uniform sampler2D uScene;
uniform sampler2D uBloom;
uniform float uBloomGain;
uniform vec2  uCenter;        // sphere centre in device pixels (origin bottom-left)
uniform float uGlow;          // core glow amplitude
uniform float uSigma;         // core glow radius in device pixels
uniform float uWarn;          // 0..1 shift toward the error accent
out vec4 o;

const float P[8] = float[8](0.00, 0.05, 0.16, 0.34, 0.56, 0.76, 0.91, 1.00);
const vec3 N[8] = vec3[8](vec3(0.0), vec3(20.0, 6.0, 1.0), vec3(74.0, 22.0, 2.0),
    vec3(182.0, 76.0, 6.0), vec3(252.0, 140.0, 24.0), vec3(255.0, 196.0, 86.0),
    vec3(255.0, 234.0, 160.0), vec3(255.0, 250.0, 226.0));
const vec3 W[8] = vec3[8](vec3(0.0), vec3(22.0, 5.0, 1.0), vec3(80.0, 16.0, 3.0),
    vec3(190.0, 50.0, 8.0), vec3(250.0, 104.0, 18.0), vec3(255.0, 166.0, 70.0),
    vec3(255.0, 214.0, 148.0), vec3(255.0, 244.0, 218.0));

vec3 colourRamp(float v, float warn) {
    for (int i = 0; i < 7; i++) {
        if (v <= P[i + 1]) {
            float t = (v - P[i]) / (P[i + 1] - P[i]);
            vec3 a = mix(N[i], W[i], warn), b = mix(N[i + 1], W[i + 1], warn);
            return mix(a, b, t) / 255.0;
        }
    }
    return mix(N[7], W[7], warn) / 255.0;
}

void main() {
    float sharp = texture(uScene, vUv).r;
    float bloom = texture(uBloom, vUv).r;
    vec2 d = gl_FragCoord.xy - uCenter;
    float glow = uGlow * exp(-dot(d, d) / (2.0 * uSigma * uSigma));
    float total = sharp * 0.85 + bloom * uBloomGain + glow;
    float v = 1.0 - exp(-total * 1.05);
    float noise = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
    v = clamp(v + (noise - 0.5) * (1.5 / 255.0), 0.0, 1.0);
    vec3 col = colourRamp(v, uWarn);
    o = vec4(col, max(col.r, max(col.g, col.b)));      // premultiplied alpha
}
"""
