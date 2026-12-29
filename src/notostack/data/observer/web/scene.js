// The 3D view: what stands where, and how it moves. It knows nothing of logs: app.js says who is there and what they do.

import * as THREE from "./three.module.min.js";

const { Vector3, Color } = THREE;
const TAU = Math.PI * 2;
const COLORS = { claude: "#8b5cf6", free: "#ec4899", local: "#4f7dff", other: "#b9b2dc" };
const LIGHT = { claude: "#e6dbff", free: "#ffd0e6", local: "#cfe0ff", other: "#ffffff" };
const FLOWS = 4200; // particles between bodies, at most
const HANDOFF_SECONDS = 2.4;
const HOME = { turn: .12, tilt: .2, zoom: 1 };

const clamp = (x, low = 0, high = 1) => Math.min(high, Math.max(low, x));
const smooth = (x) => { x = clamp(x); return x * x * (3 - 2 * x); };
const part = (x) => x - Math.floor(x);
const raw = (color) => new Color(color).convertLinearToSRGB(); // the shaders write colors as they are

const DOTS = `attribute float aS; attribute vec4 aC; varying vec4 vC; uniform float uP;
void main() { vC = aC; vec4 m = modelViewMatrix * vec4(position, 1.); gl_PointSize = aS * uP / -m.z; gl_Position = projectionMatrix * m; }`;
const DOT = `varying vec4 vC;
void main() { float a = pow(max(0., 1. - length(gl_PointCoord - .5) * 2.), 1.8) * vC.a; if (a < .004) discard; gl_FragColor = vec4(vC.rgb, a); }`;
// A body ripples as far as its agent is busy (uA). Its edge is brighter than its middle.
const BODY = `uniform float uT, uA, uP, uG, uSz; uniform vec3 uC, uD, uE; attribute float aR; attribute vec3 aN; varying vec4 vC;
uniform float uL;
float n(vec3 p) { return sin(p.x * 2.1 + uT * .7) * sin(p.y * 2.7 - uT * .5) * sin(p.z * 2.3 + uT * .6); }
void main() {
  vec3 d = normalize(position); float k = n(d * 1.6 + aR * .15) + .5 * n(d * 3.7);
  vec3 p = position * (1. + k * (.03 + .13 * uA)) + aN * (aR > .9 ? (aR - .9) * (1. + 6. * uA) * abs(k) : 0.);
  vec4 m = modelViewMatrix * vec4(p * uG, 1.); vec3 nn = normalize(normalMatrix * aN); float rim = pow(1. - abs(nn.z), 2.);
  vec3 base = fract(aR * 7.) < .5 ? uC : uE;
  vC = vec4(mix(base, uD, clamp(rim * .55 + k * .5, 0., 1.)), (.18 + .75 * rim) * (.45 + .55 * uA) * smoothstep(0., .3, uG) * uL);
  gl_PointSize = (uSz + rim * 1.6) * uP / -m.z * .05; gl_Position = projectionMatrix * m;
}`;

/** Claude: three shells inside each other. */
function shells(count) {
  const at = [], out = [], seed = [];
  for (let i = 0; i < count; i++) {
    const share = i / count, r = share < .62 ? 1 : share < .88 ? .64 : .3, lines = share < .62 ? 22 : share < .88 ? 14 : 7;
    let y = Math.random() * 2 - 1;
    y = Math.sin((Math.round((Math.asin(y) / Math.PI + .5) * lines) / lines - .5) * Math.PI * .98);
    const s = Math.sqrt(1 - y * y), h = Math.random() * TAU, a = Math.cos(h) * s, b = Math.sin(h) * s;
    const n = r === 1 ? [a, y, b] : r > .5 ? [y, a, b] : [a, b, y];
    at.push(...n.map((x) => x * r)); out.push(...n); seed.push(Math.random());
  }
  return [at, out, seed];
}

/** Hermes: two strands around each other, after the snakes on its staff. */
function helix(count) {
  const at = [], out = [], seed = [];
  for (let i = 0; i < count; i++) {
    const y = (Math.random() * 2 - 1) * 1.25, h = y * 3.1 + (i % 2) * Math.PI, r = .66 * Math.cos(y * 1.02) + .06;
    const c = Math.random() * TAU, w = .19 * Math.sqrt(clamp(1.35 - Math.abs(y)));
    const n = [Math.cos(h) * Math.cos(c), Math.sin(c), Math.sin(h) * Math.cos(c)];
    at.push(Math.cos(h) * r + n[0] * w, y + n[1] * w, Math.sin(h) * r + n[2] * w); out.push(...n); seed.push(Math.random());
  }
  return [at, out, seed];
}

function geometry([at, out, seed]) {
  const made = new THREE.BufferGeometry();
  made.setAttribute("position", new THREE.Float32BufferAttribute(at, 3));
  made.setAttribute("aN", new THREE.Float32BufferAttribute(out, 3));
  made.setAttribute("aR", new THREE.Float32BufferAttribute(seed, 1));
  return made;
}

function halo() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const context = canvas.getContext("2d"), light = context.createRadialGradient(64, 64, 0, 64, 64, 64);
  for (const [stop, color] of [[0, "#fff"], [.25, "#ffffff70"], [.6, "#ffffff18"], [1, "#fff0"]]) light.addColorStop(stop, color);
  context.fillStyle = light;
  context.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(canvas);
}

/** Where up to six lead bodies stand, and how far they reach. */
function places(count, isTall) {
  if (isTall) return { spots: Array.from({ length: count }, (_, i) => [0, count === 1 ? 1 : 4 - i * 5.4, 0]), wide: 3.4, high: 7 + Math.max(0, count - 2) * 3 };
  if (count <= 3) return { spots: Array.from({ length: count }, (_, i) => [(i - (count - 1) / 2) * 7.2, .6, 0]), wide: count === 3 ? 12 : 11, high: 6.6 };
  const top = Math.ceil(count / 2);
  return { spots: Array.from({ length: count }, (_, i) => {
    const row = i < top ? 0 : 1, inRow = row ? count - top : top, column = row ? i - top : i;
    return [(column - (inRow - 1) / 2) * 7.2, row ? -.4 : 5.2, 0];
  }), wide: top === 3 ? 12 : 11, high: 9 };
}

/**
 * `labels` is an element that the scene fills with one button for each body and one for each source.
 * `onPick(id | null)` tells what the person clicked. Throws when the browser has no WebGL.
 */
export function createScene(canvas, labels, onPick) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  const isStill = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(42, 1, .1, 300);
  const blending = THREE.AdditiveBlending, glow = halo();
  const shapes = {
    "claude-code": [geometry(shells(5600)), geometry(shells(1100))],
    hermes: [geometry(helix(5600)), geometry(helix(1100))],
  };
  const ringLine = new THREE.BufferGeometry().setFromPoints(Array.from({ length: 161 }, (_, i) => {
    const h = i / 160 * TAU;
    return new Vector3(Math.cos(h) * 2.7, Math.sin(h) * 1.94, Math.sin(h + 1) * 1.49);
  }));
  const palette = Object.fromEntries(Object.entries(COLORS).map(([name, color]) => [name, raw(color)]));
  const white = raw("#ffffff");
  const random = Float32Array.from({ length: 4096 }, Math.random);
  const bodies = new Map(), wells = new Map(), handoffs = [];
  let covered = { top: 0, bottom: 0, left: 0, right: 0 }, wall = 8, width = 1, height = 1, isTall = false, followed = null, extent = places(1, false), eye = { ...HOME }, distance = 20;
  const target = new Vector3(0, -.7, 0), a = new Vector3(), b = new Vector3(), v = new Vector3();

  function dots(count) {
    const made = new THREE.BufferGeometry();
    for (const [name, size] of [["position", 3], ["aS", 1], ["aC", 4]]) made.setAttribute(name, new THREE.BufferAttribute(new Float32Array(count * size), size));
    const points = new THREE.Points(made, dotMaterial);
    points.frustumCulled = false;
    scene.add(points);
    return points;
  }
  const dotMaterial = new THREE.ShaderMaterial({ vertexShader: DOTS, fragmentShader: DOT, uniforms: { uP: { value: 1 } }, transparent: true, depthWrite: false, blending });
  const flow = dots(FLOWS), stars = dots(900);
  {
    const { position, aS, aC } = stars.geometry.attributes;
    for (let i = 0; i < 900; i++) {
      const h = Math.random() * TAU, r = 9 + Math.random() * 26, c = raw(["#8b5cf6", "#ec4899", "#5b7be0", "#edeafb"][i % 4]);
      position.setXYZ(i, Math.cos(h) * r, (Math.random() - .5) * 26, Math.sin(h) * r - 6);
      aS.setX(i, .05 + Math.random() * .09);
      aC.setXYZW(i, c.r, c.g, c.b, .35 + Math.random() * .4);
    }
  }

  const light = (color) => {
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: glow, color, transparent: true, depthWrite: false, blending }));
    scene.add(sprite);
    return sprite;
  };
  const label = (kind, id) => {
    const node = document.createElement(id ? "button" : "div");
    node.className = kind;
    if (id) { node.type = "button"; node.addEventListener("click", () => onPick(id)); }
    node.append(document.createElement("b"), document.createElement("small"));
    if (id) { const tag = document.createElement("em"); tag.className = "tag"; node.firstChild.after(tag); }
    labels.append(node);
    return node;
  };
  const write = (node, name, small) => {
    if (node.firstChild.textContent !== name) node.firstChild.textContent = name;
    if (node.lastChild.textContent !== small) node.lastChild.textContent = small;
  };

  function makeBody(item) {
    const isLead = item.isLead, material = new THREE.ShaderMaterial({
      vertexShader: BODY, fragmentShader: DOT, transparent: true, depthWrite: false, blending,
      uniforms: { uT: { value: 0 }, uA: { value: 0 }, uP: { value: 1 }, uG: { value: 1 }, uSz: { value: isLead ? 1.35 : 1.1 }, uL: { value: 1 },
        uC: { value: new Color() }, uD: { value: new Color() }, uE: { value: new Color() } },
    });
    const points = new THREE.Points((shapes[item.tool] ?? shapes.hermes)[isLead ? 0 : 1], material);
    points.frustumCulled = false;
    points.rotation.z = .3;
    scene.add(points);
    const body = { points, material, glow: light("#fff"), at: new Vector3(), size: 0, busy: 0, over: 0, isNew: true, label: label(isLead ? "lead" : "kid", item.id) };
    if (isLead) {
      body.ring = new THREE.Line(ringLine, new THREE.LineBasicMaterial({ transparent: true, depthWrite: false, blending }));
      scene.add(body.ring);
    }
    bodies.set(item.id, body);
    return body;
  }

  function dropBody(id, body) {
    scene.remove(body.points, body.glow);
    body.material.dispose();
    body.glow.material.dispose();
    if (body.ring) { scene.remove(body.ring); body.ring.material.dispose(); }
    body.label.remove();
    bodies.delete(id);
  }

  /**
   * items: [{ id, parent, tool, isLead, sources: ["claude"], state, isBusy, name, small }], leads in the order in which they stand.
   * sources: [{ kind, name, small }]. selected: an id.
   */
  function show(items, sources, selected) {
    const leads = items.filter((item) => item.isLead);
    extent = places(Math.max(1, leads.length), isTall);
    const there = new Set(items.map((item) => item.id)), children = new Map();
    for (const item of items) {
      if (!item.isLead) children.set(item.parent, [...(children.get(item.parent) ?? []), item.id]);
      let body = bodies.get(item.id);
      if (body && Boolean(body.ring) !== item.isLead) { dropBody(item.id, body); body = null; }
      body ??= makeBody(item);
      body.item = item;
      body.spot = item.isLead ? extent.spots[leads.indexOf(item)] : null;
      const [first, second = first] = item.sources, u = body.material.uniforms;
      u.uC.value.copy(palette[first]);
      u.uE.value.copy(palette[second]);
      u.uD.value.copy(raw(LIGHT[first]));
      body.glow.material.color.set(COLORS[first]);
      write(body.label, item.name, item.small);
      const tag = body.label.children[1];
      if (tag.textContent !== item.tag) tag.textContent = item.tag;
      body.label.classList.toggle("on", item.id === selected);
      body.label.dataset.state = item.state;
    }
    for (const [id, body] of bodies) {
      body.isLeaving = !there.has(id);
      const group = children.get(body.item.parent) ?? [];
      if (!body.item.isLead && !body.isLeaving) [body.turn, body.among] = [group.indexOf(id), group.length];
    }
    const shown = new Set(sources.map((source) => source.kind));
    sources.forEach((source, i) => {
      let well = wells.get(source.kind);
      if (!well) {
        well = { glow: light(COLORS[source.kind]), at: new Vector3(), label: label("source") };
        well.label.dataset.source = source.kind;
        well.glow.scale.setScalar(2.6);
        wells.set(source.kind, well);
      }
      const share = sources.length === 1 ? 0 : i / (sources.length - 1) * 2 - 1;
      well.at.set(share * (isTall ? 3 : 7), -extent.high + (isTall ? .6 : 1.9), isTall ? 0 : -2);
      well.glow.position.copy(well.at);
      write(well.label, source.name, source.small);
    });
    for (const [kind, well] of wells) well.glow.visible = well.isShown = shown.has(kind);
  }

  /** A stream of light from one agent to another. */
  function send(from, to) {
    if (!isStill && bodies.has(from) && bodies.has(to) && handoffs.length < 6) handoffs.push({ from, to, start: wall });
  }

  function move(seconds) {
    const pace = isStill ? 1 : 1 - Math.exp(-seconds * 3.5);
    for (const [id, body] of bodies) {
      const { item } = body;
      body.size += ((body.isLeaving ? 0 : 1) - body.size) * pace;
      body.busy += ((item.isBusy ? 1 : 0) - body.busy) * pace;
      body.over += ((["working", "waiting"].includes(item.state) ? 0 : 1) - body.over) * pace;
      if (body.isLeaving && body.size < .02) dropBody(id, body);
    }
    const ordered = [...bodies.values()].sort((x, y) => y.item.isLead - x.item.isLead || depth(x) - depth(y));
    for (const body of ordered) {
      const { item } = body;
      if (item.isLead) v.set(...body.spot);
      else {
        const parent = bodies.get(item.parent);
        if (parent) body.around = parent;
        const h = (body.turn ?? 0) / (body.among ?? 1) * TAU + wall * .16 + (item.parent.length % 7), r = (parent?.ring ? 2.7 : 1.3) * body.size;
        v.copy(body.around?.at ?? v.set(0, 0, 0)).add(a.set(Math.cos(h) * r, Math.sin(h) * r * .72, Math.sin(h + 1) * r * .55));
      }
      if (body.isNew || !item.isLead) body.at.copy(v); else body.at.lerp(v, pace);
      body.isNew = false;
    }
  }
  const depth = (body) => { let steps = 0; for (let x = body; x && !x.item.isLead && steps < 9; steps++) x = bodies.get(x.item.parent); return steps; };

  function drawFlows() {
    const { position, aS, aC } = flow.geometry.attributes, p = position.array, s = aS.array, c = aC.array;
    let i = 0;
    const put = (at, size, color, alpha) => {
      if (i >= FLOWS) return;
      p.set([at.x, at.y, at.z], i * 3);
      s[i] = size;
      c.set([color.r, color.g, color.b, alpha], i * 4);
      i++;
    };
    const along = (from, to, u, lift) => { v.lerpVectors(from, to, u); v.y += Math.sin(u * Math.PI) * lift; v.z += Math.sin(u * Math.PI) * lift * .4; };
    const pick = (n) => random[n & 4095];
    for (const body of bodies.values()) {
      const strength = body.busy * body.size;
      if (strength < .02) continue;
      const from = body.item.sources.map((kind) => wells.get(kind)).filter(Boolean), count = body.item.isLead ? 130 : 100;
      if (!from.length) continue;
      for (let j = 0; j < count; j++) { // two sources take turns, for a blend of pink and blue would look like violet
        const turn = j % from.length, r = pick(j * 3 + 7), r2 = pick(j * 3 + 8), u = part(j / count + wall * (.07 + r * .05)), w = .42 * Math.sin(u * Math.PI) + .05;
        along(from[turn].at, body.at, u, -1.2);
        v.x += (r - .5) * w; v.y += (r2 - .5) * w; v.z += (r - .5) * w;
        put(v, .1 + r2 * .13, palette[body.item.sources[turn]], strength * (.35 + .65 * Math.sin(u * Math.PI)));
      }
    }
    for (let n = handoffs.length - 1; n >= 0; n--) {
      const { from, to, start } = handoffs[n], e = (wall - start) / HANDOFF_SECONDS, x = bodies.get(from), y = bodies.get(to);
      if (e > 1.45 || !x || !y) { handoffs.splice(n, 1); continue; }
      const isBig = x.item.isLead && y.item.isLead, count = isBig ? 420 : 140;
      for (let j = 0; j < count; j++) {
        const r2 = pick(j * 3 + 1), u = e - pick(j * 3) * .42;
        if (u < 0 || u > 1) continue;
        const w = .5 * Math.sin(u * Math.PI) + .08;
        along(x.at, y.at, smooth(u), isBig ? 3 : .8);
        v.x += (r2 - .5) * w; v.y += (pick(j * 3 + 2) - .5) * w; v.z += (r2 - .5) * w;
        put(v, (isBig ? .14 : .1) + r2 * (isBig ? .24 : .12), j % 9 ? palette[x.item.sources[j % x.item.sources.length]] : white, .6);
      }
    }
    flow.geometry.setDrawRange(0, i);
    for (const attribute of [position, aS, aC]) attribute.needsUpdate = true;
  }

  function placeLabels() {
    const boxes = [];
    const put = (node, at, below, isShown) => {
      v.copy(at);
      v.y -= below;
      v.project(camera);
      const x = (v.x + 1) / 2 * width, y = (1 - v.y) / 2 * height + 6;
      const w = node.offsetWidth, h = node.offsetHeight, box = [x - w / 2, y, x + w / 2, y + h];
      const isFree = !boxes.some((o) => box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1]);
      const isClear = y > (isTall ? 0 : 64) && x > covered.left && x < width - covered.right; // not under the panels
      const isOn = isShown && v.z < 1 && isFree && isClear;
      if (isOn) boxes.push(box);
      node.classList.toggle("off", !isOn);
      node.style.transform = `translate(${(x - w / 2).toFixed(1)}px, ${y.toFixed(1)}px)`;
    };
    const rank = (body) => (body.label.classList.contains("on") ? 0 : body.item.isLead ? 1 : 2);
    for (const body of [...bodies.values()].sort((x, y) => rank(x) - rank(y))) put(body.label, body.at, (body.item.isLead ? 1.5 : .62) * 1.12, body.size > .4);
    for (const well of wells.values()) put(well.label, well.at, .35, well.isShown);
  }

  function resize() {
    [width, height] = [canvas.clientWidth || 1, canvas.clientHeight || 1];
    isTall = width < height * .8;
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.setViewOffset(width, height, (covered.right - covered.left) / 2, (covered.bottom - covered.top) / 2, width, height);
    camera.updateProjectionMatrix();
  }

  function draw(seconds) {
    if (!isStill) wall += seconds;
    move(seconds);
    const pixels = height * renderer.getPixelRatio() / (2 * Math.tan(camera.fov * Math.PI / 360));
    dotMaterial.uniforms.uP.value = pixels;
    for (const { points, material, glow: shine, ring, at, size, busy, over, item } of bodies.values()) {
      const r = item.isLead ? 1.5 : .62, u = material.uniforms;
      u.uT.value = wall; u.uP.value = pixels; u.uG.value = r * size;
      u.uA.value = busy; u.uL.value = 1 - .6 * over;
      points.position.copy(at);
      points.rotation.y = wall * (item.tool === "claude-code" ? .12 : .35);
      shine.position.copy(at);
      shine.scale.setScalar(Math.max(.001, r * 4.2 * size));
      shine.material.opacity = (.12 + .38 * busy) * (1 - .6 * over);
      if (!ring) continue;
      ring.position.copy(at);
      ring.scale.setScalar(Math.max(.001, size));
      ring.material.color.set(COLORS[item.sources[0]]);
      ring.material.opacity = size * .3 * (1 - .6 * over);
    }
    if (!isStill) stars.rotation.y = wall * .008;
    drawFlows();
    const focus = followed && bodies.get(followed), pace = isStill ? 1 : 1 - Math.exp(-seconds * 3.5);
    if (focus && !focus.isLeaving) v.copy(focus.at); else v.set(0, isTall ? 0 : extent.high > 7 ? .8 : -.7, 0);
    target.lerp(v, pace);
    const half = Math.tan(camera.fov * Math.PI / 360), margin = isTall ? 1.15 : 1.16;
    const high = height / Math.max(200, height - covered.top - covered.bottom), wide = width / Math.max(200, width - covered.left - covered.right);
    const far = Math.max(extent.high * margin / half * high, extent.wide / (half * camera.aspect) * wide);
    distance += ((focus ? Math.min(11, far) : far) * eye.zoom - distance) * pace;
    const turn = eye.turn + (isStill ? 0 : Math.sin(wall * .07) * .22), { tilt } = eye;
    camera.position.set(target.x + Math.sin(turn) * Math.cos(tilt) * distance, target.y + Math.sin(tilt) * distance, target.z + Math.cos(turn) * Math.cos(tilt) * distance);
    camera.lookAt(target);
    camera.updateMatrixWorld();
    renderer.render(scene, camera);
    placeLabels();
  }

  // ---- hands ----
  const fingers = new Map();
  let drag = null, pinch = 0;
  const zoom = (by) => { eye.zoom = clamp(eye.zoom * by, .4, 1.8); };
  canvas.addEventListener("pointerdown", (event) => {
    canvas.setPointerCapture(event.pointerId);
    fingers.set(event.pointerId, [event.clientX, event.clientY]);
    drag = { x: event.clientX, y: event.clientY, way: 0 };
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!fingers.has(event.pointerId)) return;
    fingers.set(event.pointerId, [event.clientX, event.clientY]);
    if (fingers.size > 1) {
      const [p, q] = [...fingers.values()], apart = Math.hypot(p[0] - q[0], p[1] - q[1]);
      if (pinch) zoom(pinch / apart);
      pinch = apart;
      drag.way = 99;
      return;
    }
    const [dx, dy] = [event.clientX - drag.x, event.clientY - drag.y];
    eye.turn -= dx * .005;
    eye.tilt = clamp(eye.tilt + dy * .004, -.15, 1.2);
    drag = { x: event.clientX, y: event.clientY, way: drag.way + Math.hypot(dx, dy) };
  });
  const letGo = (event) => {
    if (!fingers.delete(event.pointerId)) return;
    pinch = 0;
    if (event.type === "pointercancel" || !drag || drag.way > 6 || fingers.size) return;
    const box = canvas.getBoundingClientRect();
    let best = null, nearest = 70;
    for (const [id, body] of bodies) {
      if (body.size < .4) continue;
      v.copy(body.at).project(camera);
      const away = Math.hypot((v.x + 1) / 2 * width - event.clientX + box.left, (1 - v.y) / 2 * height - event.clientY + box.top);
      if (away < nearest) [best, nearest] = [id, away];
    }
    onPick(best);
  };
  canvas.addEventListener("pointerup", letGo);
  canvas.addEventListener("pointercancel", letGo);
  canvas.addEventListener("wheel", (event) => { event.preventDefault(); zoom(1 + event.deltaY * .001); }, { passive: false });

  new ResizeObserver(resize).observe(canvas);
  resize();
  return {
    show, send, draw,
    /** The camera goes to this agent, or back to everyone with null. */
    follow(id) { followed = id; if (!id) eye.zoom = 1; },
    /** How many pixels the panels cover on each side; the agents stay between them. */
    cover(sides) { if (Object.keys(sides).some((side) => sides[side] !== covered[side])) { covered = sides; resize(); } },
    get isTall() { return isTall; },
    /** Whether an agent is still coming or leaving, so that the picture must not stand still yet. */
    get isSettling() { return [...bodies.values()].some((body) => body.isLeaving || body.size < .98); },
  };
}
