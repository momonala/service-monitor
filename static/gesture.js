// ui-motion gesture kit: framework-free drag and spring primitives.
// Copy into static/js/ and import as an ES module. No dependencies.

const reducedMotion = () =>
  typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

// duration (s) and bounce (0 = no overshoot) map to physics the same way SwiftUI's
// spring(duration:bounce:) does: duration is the perceived settle time.
export function spring(from, to, { duration = 0.5, bounce = 0, velocity = 0, onUpdate, onComplete } = {}) {
  if (reducedMotion()) {
    bounce = 0;
    velocity = 0;
    duration = Math.min(duration, 0.2);
  }
  const omega = (2 * Math.PI) / duration;
  const stiffness = omega * omega;
  const damping = 2 * (1 - bounce) * omega;

  let x = from;
  let v = velocity;
  let last = performance.now();
  let frame = 0;
  let done = false;

  const tick = (now) => {
    let dt = Math.min((now - last) / 1000, 0.064);
    last = now;
    while (dt > 0) {
      const h = Math.min(dt, 0.001);
      v += (-stiffness * (x - to) - damping * v) * h;
      x += v * h;
      dt -= h;
    }
    if (Math.abs(v) < 0.5 && Math.abs(x - to) < 0.5) {
      x = to;
      v = 0;
      done = true;
      onUpdate?.(x);
      onComplete?.();
      return;
    }
    onUpdate?.(x);
    frame = requestAnimationFrame(tick);
  };
  frame = requestAnimationFrame(tick);

  return {
    stop() {
      if (!done) cancelAnimationFrame(frame);
      done = true;
    },
    get value() { return x; },
    get velocity() { return v; },
    get done() { return done; },
  };
}

// Past a boundary, move a shrinking fraction of the overshoot (iOS formula).
export function rubberband(overshoot, dimension, k = 0.55) {
  const sign = Math.sign(overshoot);
  const d = Math.abs(overshoot);
  return sign * (1 - 1 / ((d * k) / dimension + 1)) * dimension;
}

// Velocity in px/s from the last 100ms of samples. A finger that stopped before
// lifting has no velocity, so a pause-then-release does not fling.
export function velocityTracker(windowMs = 100) {
  const samples = [];
  return {
    add(pos, t = performance.now()) {
      samples.push({ pos, t });
      while (samples.length > 2 && t - samples[0].t > windowMs) samples.shift();
    },
    velocity(now = performance.now()) {
      if (samples.length < 2) return 0;
      const first = samples[0];
      const last = samples[samples.length - 1];
      if (now - last.t > 50) return 0;
      const dt = (last.t - first.t) / 1000;
      return dt > 0 ? (last.pos - first.pos) / dt : 0;
    },
    reset() { samples.length = 0; },
  };
}

// 1:1 pointer tracking on one axis. Handlers receive the offset from the press
// point; the caller writes transform itself. Returns a cleanup function.
export function drag(el, { axis = "y", threshold = 3, onStart, onMove, onEnd } = {}) {
  const key = axis === "x" ? "clientX" : "clientY";
  const tracker = velocityTracker();
  let id = null;
  let origin = 0;
  let moved = false;

  const down = (e) => {
    if (id !== null || e.button > 0) return;
    if (e.target.closest("[data-gesture-ignore]")) return;
    id = e.pointerId;
    origin = e[key];
    moved = false;
    tracker.reset();
    tracker.add(origin, e.timeStamp);
  };

  const move = (e) => {
    if (e.pointerId !== id) return;
    const offset = e[key] - origin;
    if (!moved) {
      if (Math.abs(offset) < threshold) return;
      moved = true;
      el.setPointerCapture(id);
      el.dataset.dragging = "";
      onStart?.();
    }
    tracker.add(e[key], e.timeStamp);
    onMove?.(offset);
  };

  const up = (e) => {
    if (e.pointerId !== id) return;
    id = null;
    if (!moved) return;
    delete el.dataset.dragging;
    tracker.add(e[key], e.timeStamp);
    const offset = e[key] - origin;
    const velocity = e.type === "pointercancel" ? 0 : tracker.velocity(e.timeStamp);
    onEnd?.({ offset, velocity });
  };

  const swallowClick = (e) => {
    if (moved) {
      e.stopPropagation();
      e.preventDefault();
      moved = false;
    }
  };

  el.addEventListener("pointerdown", down);
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", up);
  el.addEventListener("pointercancel", up);
  el.addEventListener("click", swallowClick, true);
  return () => {
    el.removeEventListener("pointerdown", down);
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerup", up);
    el.removeEventListener("pointercancel", up);
    el.removeEventListener("click", swallowClick, true);
  };
}
