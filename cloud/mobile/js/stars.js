// The sky behind the page: stars all around the phone in 3D. The phone is a window into it: its orientation turns the
// view (the sky stays where it is in the room, so turning the phone looks around), and the whole field drifts slowly
// past, near stars faster than far ones, which is what gives the depth. Drawn at the screen's own pixel density.
// Without a gyroscope (a desktop browser, permission refused) the view turns by itself, very slowly.
// The pointer (a mouse, or a finger while it touches) reaches into the sky too: the eye moves a little after it, so near
// stars slide against far ones; around it the stars part and brighten; a click or a tap sends a wave through them.
// Under reduced motion the sky is drawn once and stays still.
// The graphics chip does all of it, in one call for all the stars: the page's own thread only says where the view is, so the
// sky keeps up with a screen of 120 Hz or 240 Hz and leaves the thread to the page. Where it is not shown it does not run.

const NEAR = 3200; // stars in a cube of side 2 around the viewer, which drifts past
const FAR = 9000; // stars at infinity: they only turn with the view; a third of them crowd into a band, the Milky Way
const DRIFT = 0.012; // cube units per second, along a horizontal direction of the room
const FOV = 1.15; // vertical field of view, radians
const EASE = 0.12; // how much of the way to the phone's orientation the view goes each frame
const SHIFT = 0.12; // how far the eye moves after the pointer, in cube units per half of the screen's short side
const LENS = 150; // CSS px: the radius in which stars part around the pointer
const WAVE_SPEED = 900; // CSS px per second
const WAVE_LIFE = 1.6; // seconds

const still = matchMedia("(prefers-reduced-motion: reduce)");

/** A random star: a position in the cube [-1, 1]^3, a size, a brightness and a slight colour. */
function star() {
  // Temperatures as seen: most stars white, some blue-white, a few warm.
  const tint = Math.random();
  const color = tint < 0.12 ? [255, 214, 170] : tint < 0.3 ? [190, 210, 255] : [255, 255, 255];
  const bright = Math.random() ** 3; // many faint, few bright
  return { x: rnd(), y: rnd(), z: rnd(), size: 0.35 + bright * 1.5, alpha: 0.25 + bright * 0.75, color, phase: Math.random() * 6.28 };
}

/** A star at infinity: a direction, small and mostly faint. */
function farStar(_, index) {
  // A band: z close to 0 (a great circle), spread like a bell curve.
  const band = index % 3 === 0;
  const z = band ? Math.max(-1, Math.min(1, (Math.random() + Math.random() + Math.random() - 1.5) * 0.18)) : rnd();
  const angle = Math.random() * 6.2832;
  const ring = Math.sqrt(1 - z * z);
  const s = star();
  return { ...s, x: ring * Math.cos(angle), y: ring * Math.sin(angle), z, size: 0.4 + Math.random() ** 4 * 1.3, alpha: (band ? 0.25 : 0.35) + Math.random() ** 3 * 0.65 };
}

function rnd() {
  return Math.random() * 2 - 1;
}

// -- orientation --------------------------------------------------------------------------------------------------------

/** Quaternion [w, x, y, z] of a device orientation (W3C alpha/beta/gamma, Z-X'-Y'' in degrees). */
export function quaternion(alpha, beta, gamma) {
  const d = Math.PI / 360;
  const [cx, cy, cz] = [Math.cos(beta * d), Math.cos(gamma * d), Math.cos(alpha * d)];
  const [sx, sy, sz] = [Math.sin(beta * d), Math.sin(gamma * d), Math.sin(alpha * d)];
  return [
    cx * cy * cz - sx * sy * sz,
    sx * cy * cz - cx * sy * sz,
    cx * sy * cz + sx * cy * sz,
    cx * cy * sz + sx * sy * cz,
  ];
}

function slerp(a, b, t) {
  let dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
  const sign = dot < 0 ? -1 : 1;
  dot *= sign;
  const out = a.map((v, i) => v + (b[i] * sign - v) * t);
  if (dot > 0.9995) return normalize(out);
  const theta = Math.acos(dot);
  const [wa, wb] = [Math.sin((1 - t) * theta) / Math.sin(theta), Math.sin(t * theta) / Math.sin(theta)];
  return a.map((v, i) => v * wa + b[i] * sign * wb);
}

function normalize(q) {
  const n = Math.hypot(...q) || 1;
  return q.map((v) => v / n);
}

/** The rotation matrix (rows) of the inverse of q: world -> device. */
function inverseMatrix([w, x, y, z]) {
  return [
    [1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)],
    [2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)],
    [2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)],
  ];
}

// iOS asks before it gives the page the gyroscope, and only from a touch; Android and other browsers just give it.
function askForMotion() {
  const ask = window.DeviceOrientationEvent?.requestPermission;
  if (typeof ask !== "function") return;
  const once = () => {
    window.removeEventListener("pointerup", once, true);
    ask.call(DeviceOrientationEvent).catch(() => {});
  };
  window.addEventListener("pointerup", once, true);
}

// -- the sky ------------------------------------------------------------------------------------------------------------

const MAX_WAVES = 4;
// A device that mostly draws the sky slower than this has no graphics chip to speak of: the sky then stands still
// instead of slowing the page down.
const SLOW_MS = 45;
const SLOW_FRAMES = 20;

// A star's place, size and light. `look` is size, alpha, phase and 1 for a star at infinity.
const STAR_VERTEX = `
attribute vec3 place; attribute vec4 look; attribute vec3 tint;
uniform mat3 view; uniform vec2 screen, shift, pointer; uniform vec4 waves[${MAX_WAVES}];
uniform float drift, focal, dpr, time, hover;
varying vec3 color; varying float light, radius, halo;
void main() {
  vec3 at = place;
  float size = look.x * 0.5, alpha = look.y;
  if (look.w < 0.5) {
    at.y = at.y - drift < -1.0 ? at.y - drift + 2.0 : at.y - drift;
  }
  vec3 seen = view * at;
  if (look.w < 0.5) {
    // Near stars are larger; each fades in at the far edge of the cube and out as it passes the viewer.
    seen.xy -= shift;
    float far = length(seen);
    alpha *= clamp(min((1.6 - far) * 3.0, far * 6.0), 0.0, 1.0);
    size *= 0.45 + min(1.0, 0.3 / far) * 1.4;
  }
  gl_Position = vec4(2.0, 2.0, 0.0, 1.0);
  gl_PointSize = 1.0;
  color = tint; light = 0.0; radius = 1.0; halo = 0.0;
  if (seen.z > -0.02) return;
  vec2 px = screen * 0.5 + vec2(seen.x / -seen.z, seen.y / seen.z) * focal;
  alpha *= 0.85 + 0.15 * sin(time * 1.7 + look.z);
  halo = size > 0.9 ? 1.0 : 0.0;
  float r = size * dpr;
  // Stars part around the pointer, as if it were a lens, and the ones it passes light up.
  vec2 away = px - pointer;
  float d = max(length(away), 1.0), lens = ${LENS}.0 * dpr;
  if (d < lens) {
    float k = (1.0 - d / lens) * (1.0 - d / lens) * hover;
    px += away / d * k * 22.0 * dpr;
    alpha = min(1.0, alpha * (1.0 + k * 2.5));
    r *= 1.0 + k * 0.8;
  }
  for (int i = 0; i < ${MAX_WAVES}; i++) {
    float k = max(0.0, 1.0 - abs(length(px - waves[i].xy) - waves[i].z) / (36.0 * dpr)) * waves[i].w;
    alpha = min(1.0, alpha * (1.0 + k * 3.0));
    r *= 1.0 + k * 0.9;
  }
  if (r < 1.2) { alpha *= max(r, 0.7); r = 0.75; }
  gl_Position = vec4(px.x / screen.x * 2.0 - 1.0, 1.0 - px.y / screen.y * 2.0, 0.0, 1.0);
  gl_PointSize = (halo > 0.5 ? r * 3.0 : r) * 2.0 + 2.0;
  light = alpha; radius = r;
}`;
const STAR_FRAGMENT = `
precision mediump float;
varying vec3 color; varying float light, radius, halo;
void main() {
  float reach = (halo > 0.5 ? radius * 3.0 : radius) + 1.0;
  float d = length(gl_PointCoord - 0.5) * 2.0 * reach;
  float a = clamp(radius + 0.5 - d, 0.0, 1.0);
  // A soft halo around the bright ones.
  if (halo > 0.5) a = max(a, 0.1 * clamp(radius * 3.0 + 0.5 - d, 0.0, 1.0));
  gl_FragColor = vec4(color * a * light, a * light);
}`;
// The pointer's faint light and the rings of the waves; drawn only while there are any.
const LIGHT_VERTEX = "attribute vec2 corner; void main() { gl_Position = vec4(corner, 0.0, 1.0); }";
const LIGHT_FRAGMENT = `
precision highp float;
uniform vec2 screen, pointer; uniform vec4 waves[${MAX_WAVES}]; uniform float dpr, hover;
void main() {
  vec2 px = vec2(gl_FragCoord.x, screen.y - gl_FragCoord.y);
  vec3 sum = vec3(0.667, 0.745, 1.0) * 0.07 * hover * max(0.0, 1.0 - length(px - pointer) / (${LENS}.0 * 1.3 * dpr));
  for (int i = 0; i < ${MAX_WAVES}; i++) {
    float edge = clamp(0.75 * dpr + 0.5 - abs(length(px - waves[i].xy) - waves[i].z), 0.0, 1.0);
    sum += vec3(0.745, 0.804, 1.0) * 0.09 * waves[i].w * waves[i].w * edge;
  }
  gl_FragColor = vec4(sum, 0.0);
}`;

function program(gl, vertex, fragment) {
  const made = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(made, shader);
  }
  gl.linkProgram(made);
  const places = new Map();
  return { made, at: (name) => {
    if (!places.has(name)) places.set(name, gl.getUniformLocation(made, name));
    return places.get(name);
  } };
}

/** The stars as numbers, ten each: place, look, tint. They go to the graphics chip once. */
function starNumbers() {
  const row = (far) => (s) => [s.x, s.y, s.z, s.size, s.alpha, s.phase, far, ...s.color.map((c) => c / 255)];
  return new Float32Array([...Array.from({ length: FAR }, farStar).map(row(1)), ...Array.from({ length: NEAR }, star).map(row(0))].flat());
}

function makeSky(canvas, numbers) {
  const gl = canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, powerPreference: "low-power" });
  if (!gl) return null;
  const stars = program(gl, STAR_VERTEX, STAR_FRAGMENT);
  const lights = program(gl, LIGHT_VERTEX, LIGHT_FRAGMENT);
  const starBuffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, starBuffer);
  gl.bufferData(gl.ARRAY_BUFFER, numbers, gl.STATIC_DRAW);
  const cornerBuffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, cornerBuffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  gl.clearColor(0, 0, 0, 1);

  const attribute = (used, name, size, stride, from) => {
    const at = gl.getAttribLocation(used.made, name);
    gl.enableVertexAttribArray(at);
    gl.vertexAttribPointer(at, size, gl.FLOAT, false, stride * 4, from * 4);
  };
  const common = (used, f) => {
    gl.uniform2f(used.at("screen"), canvas.width, canvas.height);
    gl.uniform2f(used.at("pointer"), ...f.pointer);
    gl.uniform4fv(used.at("waves"), f.waves);
    gl.uniform1f(used.at("dpr"), f.dpr);
    gl.uniform1f(used.at("hover"), f.hover);
  };
  return (f) => {
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clear(gl.COLOR_BUFFER_BIT);
    if (f.lit) {
      gl.useProgram(lights.made);
      gl.bindBuffer(gl.ARRAY_BUFFER, cornerBuffer);
      attribute(lights, "corner", 2, 2, 0);
      common(lights, f);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    gl.useProgram(stars.made);
    gl.bindBuffer(gl.ARRAY_BUFFER, starBuffer);
    attribute(stars, "place", 3, 10, 0);
    attribute(stars, "look", 4, 10, 3);
    attribute(stars, "tint", 3, 10, 7);
    common(stars, f);
    gl.uniformMatrix3fv(stars.at("view"), false, f.view);
    gl.uniform2f(stars.at("shift"), ...f.shift);
    gl.uniform1f(stars.at("drift"), f.drift);
    gl.uniform1f(stars.at("focal"), f.focal);
    gl.uniform1f(stars.at("time"), f.time);
    gl.drawArrays(gl.POINTS, 0, numbers.length / 10);
  };
}

let wanted = true;
let resume = () => {};

/** Shows the sky or puts it away; away, it takes no time at all. */
export function showSky(on) {
  document.body.classList.toggle("no-sky", !on);
  if (wanted === on) return;
  wanted = on;
  resume();
}

export function startStars() {
  const canvas = document.createElement("canvas");
  canvas.id = "stars";
  canvas.setAttribute("aria-hidden", "true");
  document.body.prepend(canvas);
  const numbers = starNumbers();
  let sky = makeSky(canvas, numbers);
  // Without WebGL the start screen is simply black: nothing on it depends on the sky.
  if (!sky) return;

  let [width, height, dpr, focal] = [0, 0, 1, 1];
  const resize = () => {
    // Crop the sky as the keyboard rises instead of zooming it and reallocating the canvas every frame.
    if (width === window.innerWidth && height >= window.innerHeight) return;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.style.height = `${height}px`;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    focal = (Math.max(width, height) / 2 / Math.tan(FOV / 2)) * dpr;
  };
  resize();
  window.addEventListener("resize", resize);

  // The phone held upright in front of the face looks at the horizon: beta 90 is the starting view.
  let target = quaternion(0, 90, 0);
  let view = target;
  let gyro = false;
  window.addEventListener("deviceorientation", (event) => {
    if (event.alpha === null || event.beta === null) return;
    gyro = true;
    target = quaternion(event.alpha, event.beta, event.gamma ?? 0);
  });
  askForMotion();

  // The pointer in CSS px; `hover` eases to `present` (1 while a mouse is over the page or a finger is down).
  const pointer = { x: 0, y: 0, sx: 0, sy: 0, present: 0, hover: 0 };
  const waves = [];
  const place = (event) => {
    if (!pointer.hover) [pointer.sx, pointer.sy] = [event.clientX, event.clientY];
    [pointer.x, pointer.y] = [event.clientX, event.clientY];
  };
  window.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch" && !event.isPrimary) return;
    place(event);
    if (event.pointerType === "mouse") pointer.present = 1;
  }, { passive: true });
  window.addEventListener("pointerdown", (event) => {
    place(event);
    pointer.present = 1;
    waves.push({ x: event.clientX, y: event.clientY, born: performance.now() / 1000 });
  }, { passive: true });
  const lift = (event) => {
    if (event.pointerType !== "mouse") pointer.present = 0;
  };
  window.addEventListener("pointerup", lift, { passive: true });
  window.addEventListener("pointercancel", lift, { passive: true });
  document.documentElement.addEventListener("pointerleave", () => (pointer.present = 0));
  window.addEventListener("blur", () => (pointer.present = 0));

  let offset = 0;
  let last = performance.now();
  let frame = 0;

  let slow = 0;
  const draw = (now) => {
    // A quick frame now and then does not clear the count: it only takes one back.
    slow = Math.max(0, slow + (now - last > SLOW_MS ? 1 : -1));
    const dt = Math.min((now - last) / 1000, 0.1);
    last = now;
    if (!still.matches) {
      offset = (offset + DRIFT * dt) % 2;
      if (!gyro) target = quaternion((now / 1000) * 1.2, 90, 0);
      view = slerp(view, target, gyro ? 1 - (1 - EASE) ** (dt * 60) : 1);
      const follow = 1 - 0.9 ** (dt * 60);
      pointer.sx += (pointer.x - pointer.sx) * follow;
      pointer.sy += (pointer.y - pointer.sy) * follow;
      pointer.hover += (pointer.present - pointer.hover) * (1 - 0.94 ** (dt * 60));
      while (waves.length && now / 1000 - waves[0].born > WAVE_LIFE) waves.shift();
    }
    render(now / 1000);
    if (!still.matches && slow < SLOW_FRAMES) frame = requestAnimationFrame(draw);
  };

  const waveNumbers = new Float32Array(MAX_WAVES * 4);
  const render = (seconds) => {
    // The screen's own axes in the device frame: x right, y up, the camera looks along -z (out of the back).
    const m = inverseMatrix(view);
    waveNumbers.fill(0);
    // A click lands between frames: its wave can be born after this frame's clock.
    waves.slice(-MAX_WAVES).forEach((wave, index) => {
      const age = Math.max(0, seconds - wave.born);
      waveNumbers.set([wave.x * dpr, wave.y * dpr, age * WAVE_SPEED * dpr, 1 - age / WAVE_LIFE], index * 4);
    });
    // The eye moves after the pointer: near stars slide against the far ones, which stay put.
    const half = Math.min(width, height) / 2;
    sky({
      view: [m[0][0], m[1][0], m[2][0], m[0][1], m[1][1], m[2][1], m[0][2], m[1][2], m[2][2]],
      pointer: [pointer.sx * dpr, pointer.sy * dpr], hover: pointer.hover, waves: waveNumbers, lit: waves.length > 0 || pointer.hover > 0.01,
      shift: [((pointer.sx - width / 2) / half) * SHIFT * pointer.hover, ((height / 2 - pointer.sy) / half) * SHIFT * pointer.hover],
      drift: offset, focal, dpr, time: seconds % 10_000,
    });
  };

  let lost = false;
  resume = () => {
    cancelAnimationFrame(frame);
    last = performance.now();
    if (document.hidden || !wanted || lost || slow >= SLOW_FRAMES) return;
    frame = requestAnimationFrame(draw);
  };
  // The phone may take the graphics memory back while the app is away.
  canvas.addEventListener("webglcontextlost", (event) => {
    event.preventDefault();
    lost = true;
    resume();
  });
  canvas.addEventListener("webglcontextrestored", () => {
    sky = makeSky(canvas, numbers);
    lost = false;
    resume();
  });
  document.addEventListener("visibilitychange", resume);
  still.addEventListener("change", resume);
  window.addEventListener("resize", () => still.matches && render(performance.now() / 1000));
  resume();
}
