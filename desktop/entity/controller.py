"""The one shared simulation behind every NEXUS entity view (no Qt, no OpenGL).

The main interface, the start-up screen and the companion all draw *this*
simulation, so they always show the same entity in the same state. It is
stepped once per frame no matter how many views are visible.

Design rules (they come straight from the requirements):

* One controller. States are not separate animations: each state is just a set
  of target parameters, and every parameter eases toward its target.
* Nothing ever resets. All motion is driven by clocks that are *integrated*
  (clock += dt * speed), never computed as time * speed. Changing a speed
  therefore changes the velocity smoothly and never teleports a particle.
* Real inputs only: set_state() from the real assistant state, set_level() from
  the real microphone / Piper loudness, set_boot() from real start-up progress,
  success() / pulse() from real events.

States: idle, listening, thinking, researching, speaking, warning, error.
Events: success(), pulse(), converge(). Power: set_boot(), set_offline().
"""

import math
import random
import threading
import time

from desktop.entity.geometry import CLOCK_PERIOD

# Target parameters for every state.
#   energy     overall brightness and activity of the structure
#   spin       speed of the whole sphere
#   ringspin   speed of the orbital rings
#   core       brightness of the centre
#   flow       speed of travelling particles
#   crackle    how often the filaments re-form
#   inward     -1 particles stream out .. +1 stream into the core
#   warn       0..1 shift of the colour toward orange-red (error accent only)
#   layers     how strongly the orbital layers take turns lighting up
#   dim        share of the interior filaments that go quiet
#   flicker    unsteadiness of the core
#   attn       slow controlled amber pulse (warning)
#   converge   energy waves per second that run into the core
STATE_PARAMS = {
    "idle": dict(energy=0.30, spin=1.00, ringspin=1.00, core=0.60, flow=0.35,
                 crackle=0.70, inward=0.00, warn=0.0, layers=0.00, dim=0.00,
                 flicker=0.00, attn=0.0, converge=0.00),
    "listening": dict(energy=0.52, spin=1.20, ringspin=1.30, core=0.90, flow=0.70,
                      crackle=1.60, inward=0.90, warn=0.0, layers=0.25, dim=0.00,
                      flicker=0.00, attn=0.0, converge=0.00),
    "thinking": dict(energy=0.86, spin=1.45, ringspin=2.10, core=1.15, flow=1.15,
                     crackle=4.20, inward=0.60, warn=0.0, layers=1.00, dim=0.00,
                     flicker=0.00, attn=0.0, converge=0.75),
    "researching": dict(energy=0.78, spin=1.35, ringspin=1.85, core=1.00, flow=1.60,
                        crackle=2.60, inward=1.00, warn=0.0, layers=0.80, dim=0.00,
                        flicker=0.00, attn=0.0, converge=0.55),
    "speaking": dict(energy=0.60, spin=1.25, ringspin=1.40, core=0.95, flow=0.90,
                     crackle=2.20, inward=0.00, warn=0.0, layers=0.20, dim=0.00,
                     flicker=0.00, attn=0.0, converge=0.00),
    "warning": dict(energy=0.62, spin=1.10, ringspin=1.40, core=1.05, flow=0.60,
                    crackle=2.00, inward=0.00, warn=0.0, layers=0.70, dim=0.00,
                    flicker=0.00, attn=1.0, converge=0.00),
    "error": dict(energy=0.40, spin=0.55, ringspin=0.65, core=0.70, flow=0.30,
                  crackle=1.00, inward=0.00, warn=0.55, layers=0.00, dim=0.45,
                  flicker=0.35, attn=0.0, converge=0.00),
}
VALID_STATES = tuple(STATE_PARAMS)
PARAM_NAMES = tuple(STATE_PARAMS["idle"])

# Wave kinds
OUTWARD, INWARD = 1.0, -1.0
WAVE_SECONDS = {OUTWARD: 1.0, INWARD: 1.15}
MAX_WAVES = 6


def ramp(value, low, high):
    """0 below `low`, 1 above `high`, a smooth S-curve in between."""
    if high <= low:
        return 1.0 if value >= high else 0.0
    x = min(1.0, max(0.0, (value - low) / (high - low)))
    return x * x * (3.0 - 2.0 * x)


def approach(current, target, dt, rate):
    """Frame-rate independent exponential approach."""
    return current + (target - current) * (1.0 - math.exp(-max(0.0, dt) * rate))


class EntityController:
    """Shared, thread-tolerant simulation state. Call advance() once per frame."""

    EASE = 3.0               # how fast parameters follow their state (per second)

    def __init__(self, clock=time.perf_counter, seed=2701):
        self._clock = clock
        self._lock = threading.RLock()
        self._rng = random.Random(seed)

        self.state = "idle"
        self.params = dict(STATE_PARAMS["idle"])

        # Audio: real loudness 0..1 (microphone while listening, Piper while speaking).
        self.level_target = 0.0
        self.level = 0.0
        self._level_prev = 0.0

        # Power-up. boot gates the layers one after another; power fades everything.
        self.boot = 1.0
        self.boot_target = 1.0
        self.power = 1.0
        self.power_target = 1.0

        # Start-up detail: extra emphasis from the real stage that is running.
        self.hint = dict(inward=0.0, crackle=0.0, core=0.0, ringspin=0.0, pulse=0.0)
        self._hint_target = dict(self.hint)

        # Events.
        self.waves = []                    # [birth_time, strength, kind]
        self.success_env = 0.0             # 1 when a success lands, decays to 0
        self._last_wave = -10.0
        self._next_idle_pulse = 6.0
        self._next_converge = 0.0
        self._last_converge_wave = -10.0

        # Integrated clocks. The clocks the GPU uses wrap seamlessly (see geometry.py).
        self.t = 0.0                       # raw seconds (twinkle, blink)
        self.clk_t = 0.0
        self.clk_flow = 0.0
        self.clk_band = 0.0
        self.clk_ring = 0.0
        self.clk_ride = 0.0                # 0..1, signed velocity: toward / away from the core
        self.yaw = 0.0
        self.swirl = 0.0
        self.core_spin = 0.0
        self.ring_angle = [0.0] * 8        # per ring, integrated on the CPU
        self.layer_clock = 0.0
        self.attn_clock = 0.0
        self.bolt_clock = 0.0
        self.bolt_log = []                 # [(sequence, 0..1 slot pick, seed)] of recent re-forms
        self._bolt_seq = 0

        self._last = None
        self._frame_id = 0
        self.ring_speed = [0.0] * 8        # filled from the geometry by the renderer

    # ------------------------------------------------------------------ inputs

    def set_state(self, state):
        state = str(state or "idle").lower()
        if state == "success":             # success is an event, not a resting state
            self.success()
            return
        with self._lock:
            self.state = state if state in STATE_PARAMS else "idle"

    def set_level(self, level):
        try:
            level = float(level)
        except (TypeError, ValueError):
            level = 0.0
        with self._lock:
            self.level_target = min(1.0, max(0.0, level))

    def set_boot(self, value, immediate=False):
        """Power-up level 0..1 (1 = the complete, running entity)."""
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = 1.0
        with self._lock:
            self.boot_target = min(1.0, max(0.0, value))
            if immediate:
                self.boot = self.boot_target

    def set_offline(self, offline=True):
        """Shutdown: structures dim first, the core fades last."""
        with self._lock:
            self.power_target = 0.0 if offline else 1.0
            if offline:
                self.boot_target = 0.0

    def set_hint(self, **values):
        """Start-up emphasis from the real step in progress (all values 0..1)."""
        with self._lock:
            for name in self._hint_target:
                if name in values:
                    self._hint_target[name] = min(1.0, max(0.0, float(values[name])))

    def clear_hint(self):
        self.set_hint(inward=0.0, crackle=0.0, core=0.0, ringspin=0.0, pulse=0.0)

    def pulse(self, strength=0.6, kind=OUTWARD):
        """Send one ring of light out of (or into) the core."""
        with self._lock:
            self.waves.append([self.t, min(1.0, max(0.0, float(strength))), kind])
            self.waves = self.waves[-MAX_WAVES:]

    def converge(self, strength=0.6):
        self.pulse(strength, INWARD)

    def success(self):
        """Task finished: a golden pulse leaves the core and the structure lights briefly."""
        with self._lock:
            self.success_env = 1.0
            self.pulse(0.95, OUTWARD)

    # ------------------------------------------------------------------ stepping

    def advance(self, now=None):
        """Step the simulation to `now` (once per frame; repeat calls in a frame are no-ops)."""
        with self._lock:
            now = self._clock() if now is None else now
            if self._last is None:
                self._last = now
                return False
            dt = now - self._last
            if dt < 0.0005:                # another view already stepped this frame
                return False
            self._last = now
            self._step(min(0.1, dt))
            self._frame_id += 1
            return True

    @property
    def frame_id(self):
        return self._frame_id

    def _step(self, dt):
        self.t += dt
        p = self.params
        target = STATE_PARAMS[self.state]

        # Power and boot.
        self.boot = approach(self.boot, self.boot_target, dt, 2.5)
        self.power = approach(self.power, self.power_target, dt, 1.1 if self.power_target < 0.5 else 2.0)
        motion = 0.25 + 0.75 * ramp(self.boot, 0.4, 0.95)

        for name, hint_target in self._hint_target.items():
            self.hint[name] = approach(self.hint[name], hint_target, dt, 3.0)

        for name in PARAM_NAMES:
            goal = target[name]
            if name in ("spin", "ringspin", "flow"):
                goal *= motion
            if name == "inward":
                goal = max(goal, self.hint["inward"])
            elif name == "crackle":
                goal += 3.0 * self.hint["crackle"]
            elif name == "core":
                goal += 0.45 * self.hint["core"]
            elif name == "ringspin":
                goal *= 1.0 + 1.2 * self.hint["ringspin"]
            p[name] = approach(p[name], goal, dt, self.EASE)

        # Audio level: fast attack, slower release, so speech looks smooth, not flashing.
        rate = 24.0 if self.level_target > self.level else 7.0
        self.level = approach(self.level, self.level_target, dt, rate)
        rise = self.level_target - self._level_prev
        self._level_prev = self.level_target
        if rise > 0.12 and self.level_target > 0.25 and self.t - self._last_wave > 0.16:
            self.pulse(min(0.85, self.level_target * 0.9), OUTWARD)
            self._last_wave = self.t

        # Success glow decays on its own.
        self.success_env = approach(self.success_env, 0.0, dt, 1.6)

        # Automatic pulses: occasional while idle, converging while the entity is working.
        if self.boot > 0.9 and self.power > 0.5:
            if self.state == "idle" and self.t >= self._next_idle_pulse:
                self.pulse(0.30, OUTWARD)
                self._next_idle_pulse = self.t + self._rng.uniform(7.0, 12.0)
            rate = p["converge"]
            if rate > 0.05 and self.t - self._last_converge_wave > 1.0 / rate:
                self.pulse(0.5, INWARD)
                self._last_converge_wave = self.t
            if self.hint["pulse"] > 0.5 and self.t - self._last_converge_wave > 1.4:
                self.pulse(0.45, OUTWARD)
                self._last_converge_wave = self.t
        lifetime = max(WAVE_SECONDS.values())
        self.waves = [w for w in self.waves if self.t - w[0] < lifetime][-MAX_WAVES:]

        # Integrated clocks. The GPU clocks wrap seamlessly at CLOCK_PERIOD.
        flow = 0.25 + p["flow"]
        self.clk_t = (self.clk_t + dt) % CLOCK_PERIOD
        self.clk_flow = (self.clk_flow + dt * flow) % CLOCK_PERIOD
        self.clk_band = (self.clk_band + dt * (0.6 + p["flow"])) % CLOCK_PERIOD
        self.clk_ring = (self.clk_ring + dt * p["ringspin"]) % CLOCK_PERIOD
        # Particles on the spokes: velocity runs from "out" (-1) through rest to "in" (+1).
        self.clk_ride = (self.clk_ride + dt * 0.35 * flow * (2.0 * p["inward"] - 1.0)) % 1.0
        self.yaw = (self.yaw + dt * 0.13 * p["spin"]) % math.tau
        self.swirl = (self.swirl + dt * (0.6 + 0.9 * p["ringspin"])) % math.tau
        self.core_spin = (self.core_spin + dt * 0.5 * p["ringspin"]) % math.tau
        for i in range(8):
            self.ring_angle[i] = (self.ring_angle[i] + dt * self.ring_speed[i] * p["ringspin"]) % math.tau
        self.layer_clock = (self.layer_clock + dt * (1.9 + 0.8 * p["layers"])) % math.tau
        self.attn_clock = (self.attn_clock + dt * 5.0) % math.tau

        # Lightning filaments re-form at random, faster when NEXUS is busy.
        self.bolt_clock += dt * p["crackle"] * 3.0
        while self.bolt_clock >= 1.0:
            self.bolt_clock -= 1.0
            self._bolt_seq += 1
            self.bolt_log.append((self._bolt_seq, self._rng.random(), self._rng.randrange(1 << 30)))
        self.bolt_log = self.bolt_log[-48:]
        self.bolt_clock = min(self.bolt_clock, 1.0)

    # ------------------------------------------------------------------ derived values

    def gates(self):
        """Per-layer visibility 0..1. Layers come on in a fixed order as boot rises."""
        b = self.boot
        return dict(
            core=(0.12 + 0.88 * ramp(b, 0.0, 0.35)) * self.power ** 0.6,   # fades last
            spokes=ramp(b, 0.20, 0.50) * self.power,
            shell=ramp(b, 0.42, 0.72) * self.power,
            dust=ramp(b, 0.52, 0.82) * self.power,
            rings=ramp(b, 0.66, 0.92) * self.power,
            live=ramp(b, 0.85, 1.0) * self.power,
        )

    def ring_boost(self, index):
        """Brightness multiplier of ring `index`: layers take turns lighting up while busy."""
        p = self.params
        wave = max(0.0, math.sin(self.layer_clock - index * 0.85)) ** 2
        boost = 1.0 + p["layers"] * 1.5 * wave
        if p["attn"] > 0.01:       # warning: selected rings give a controlled amber pulse
            slow = max(0.0, math.sin(self.attn_clock * 0.5 - index * 0.5)) ** 3
            boost += p["attn"] * 1.1 * slow * (1.0 if index % 2 == 0 else 0.5)
        return boost

    def core_level(self):
        """Core brightness including audio, warning pulse and the error flicker."""
        p = self.params
        core = p["core"] + 1.1 * self.level + 0.55 * self.success_env
        if p["attn"] > 0.01:
            core += p["attn"] * 0.30 * (0.5 + 0.5 * math.sin(self.attn_clock))
        if p["flicker"] > 0.01:
            wobble = 0.5 * math.sin(self.t * 7.3) + 0.5 * math.sin(self.t * 11.9 + 1.3)
            core *= 1.0 + p["flicker"] * 0.35 * wobble
        return max(0.0, core)

    def energy(self):
        return self.params["energy"] + 0.55 * self.level + 0.35 * self.success_env

    def snapshot(self):
        """Everything the renderer needs this frame, as plain Python values."""
        with self._lock:
            p = self.params
            return dict(
                t=self.t, state=self.state, params=dict(p),
                clk=(self.clk_t, self.clk_flow, self.clk_band, self.clk_ring),
                ride=self.clk_ride, yaw=self.yaw, swirl=self.swirl, core_spin=self.core_spin,
                ring_angle=list(self.ring_angle),
                ring_boost=[self.ring_boost(i) for i in range(8)],
                level=self.level, energy=self.energy(), core=self.core_level(),
                gates=self.gates(), waves=[tuple(w) for w in self.waves],
                success=self.success_env, power=self.power, boot=self.boot,
                warn=p["warn"], dim=p["dim"], bolt_log=list(self.bolt_log),
            )


_shared = None
_shared_lock = threading.Lock()


def shared():
    """The process-wide controller every view draws."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = EntityController()
        return _shared
