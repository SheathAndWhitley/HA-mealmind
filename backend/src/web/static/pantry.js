// Pantry: 3D kitchen built from /api/pantry. Click a cupboard to open it and manage what's inside.
// Plain ES module + vendored Three.js (static/vendor/three), no build step.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/OrbitControls.js';

const MM = 0.001;               // API is in millimetres, the scene in metres
const CARCASS = 0.018;          // panel thickness
const DOOR = 0.019;
const COLOR = {
  front: 0x5d5e5f, carcass: 0xf1eee8, shelf: 0xe6e0d4, worktop: 0xf3f3f0, plinth: 0x48494a,
  soffit: 0x5d5e5f, panel: 0x555657, wall: 0xf6f6f3, floor: 0xc99a62, sink: 0xa3a9ad,
  hob: 0x141414, appliance: 0x232425, label: '#d9d9d6', match: 0x2f6f4f,
  fridge: 0xf8fafb, glass: 0xcfe0e6,
};
const DOOR_OPEN = 1.85;         // radians (~105°)
const DRAWER_OPEN = 0.42;       // metres

const sceneEl = document.getElementById('scene');
const side = document.getElementById('side');
const tip = document.getElementById('tip');
const resetBtn = document.getElementById('reset');

// --------------------------------------------------------------------------- //
// Three.js setup
// --------------------------------------------------------------------------- //

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
sceneEl.prepend(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0xdfe3e0);
const camera = new THREE.PerspectiveCamera(48, 1, 0.03, 40);
const HOME = { pos: new THREE.Vector3(3.9, 2.15, 4.4), target: new THREE.Vector3(1.3, 1.05, 0.5) };
camera.position.copy(HOME.pos);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.copy(HOME.target);
controls.enableDamping = true;
controls.maxPolarAngle = Math.PI * 0.62;
controls.minDistance = 0.3;
controls.maxDistance = 7;

scene.add(new THREE.HemisphereLight(0xffffff, 0xb9a58a, 1.7));
const sun = new THREE.DirectionalLight(0xffffff, 1.4);
sun.position.set(2.5, 3.2, 4);
scene.add(sun);
const fill = new THREE.DirectionalLight(0xffffff, 0.5);
fill.position.set(4, 1.2, 0.5);
scene.add(fill);

function resize() {
  const { clientWidth: w, clientHeight: h } = sceneEl;
  renderer.setSize(w, h);
  camera.aspect = w / Math.max(h, 1);
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(sceneEl);

// Box from a min corner + size, in metres, added to `parent`.
const materials = {};
function mat(color) {
  return (materials[color] ??= new THREE.MeshStandardMaterial({ color, roughness: 0.85 }));
}
function box(parent, x, y, z, sx, sy, sz, material) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), material);
  mesh.position.set(x + sx / 2, y + sy / 2, z + sz / 2);
  parent.add(mesh);
  return mesh;
}

function labelTexture(text) {
  const c = document.createElement('canvas');
  c.width = 128; c.height = 72;
  const g = c.getContext('2d');
  g.fillStyle = COLOR.label;
  g.font = '600 56px system-ui, sans-serif';
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(text, 64, 38);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function hashColor(key) {
  let h = 0;
  for (const ch of key) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return new THREE.Color().setHSL((h % 360) / 360, 0.55, 0.55);
}

// --------------------------------------------------------------------------- //
// Kitchen model
// --------------------------------------------------------------------------- //

let data = null;               // last /api/pantry response
const units = new Map();       // cupboard_id -> { c, group, frontMat, doors, drawers, slots }
const pickables = [];          // meshes the pointer can hit (userData.cupboardId / itemId)
let selected = null;           // cupboard_id
let selectedShelf = null;      // shelf_id
let selectedItem = null;       // item_id
let query = '';

function buildRoom(room, decor) {
  const W = room.back_wall_mm * MM, S = room.side_wall_mm * MM, C = room.ceiling_mm * MM;
  box(scene, -0.6, -0.02, -0.1, W + 1.6, 0.02, S + 2.4, mat(COLOR.floor));
  box(scene, -0.1, 0, -0.1, W + 0.1, C, 0.1, mat(COLOR.wall));        // back wall
  box(scene, -0.1, 0, 0, 0.1, C, S, mat(COLOR.wall));                 // side wall
  for (const d of decor) {
    const m = mat(COLOR[d.kind] ?? COLOR.panel);
    box(scene, d.x * MM, d.y * MM, d.z * MM, d.sx * MM, d.sy * MM, d.sz * MM, m);
  }
}

// Each unit is built in a local frame: x along the front (left to right as you face it),
// y up, z from the wall out to the front. Then it's rotated into place.
function localFrame(c) {
  const [x, y, z] = [c.x_mm * MM, c.y_mm * MM, c.z_mm * MM];
  const [sx, sy, sz] = [c.size_x_mm * MM, c.size_y_mm * MM, c.size_z_mm * MM];
  const group = new THREE.Group();
  if (c.facing === '+x') {
    group.position.set(x, y, z + sz);
    group.rotation.y = Math.PI / 2;
    return { group, W: sz, H: sy, D: sx, normal: new THREE.Vector3(1, 0, 0) };
  }
  group.position.set(x, y, z);
  return { group, W: sx, H: sy, D: sz, normal: new THREE.Vector3(0, 0, 1) };
}

function buildUnit(c) {
  const { group, W, H, D, normal } = localFrame(c);
  const tag = (mesh) => { mesh.userData.cupboardId = c.cupboard_id; pickables.push(mesh); return mesh; };
  const frontMat = new THREE.MeshStandardMaterial({ color: COLOR.front, roughness: 0.7 });
  const unit = { c, group, W, H, D, normal, frontMat, doors: [], drawers: new Map(), slots: new Map() };
  const Dc = D - DOOR - 0.002;   // carcass depth behind the doors
  const front = c.front || {};

  if (c.kind === 'appliance') {
    const steel = mat(0x9a9fa3);
    if (c.code === 'OM') {
      // Integrated dishwasher: cupboard-style front with a steel control strip and handle.
      tag(box(group, 0, 0, 0, W, H, D - DOOR, mat(COLOR.appliance)));
      tag(box(group, 0.002, 0, D - DOOR, W - 0.004, H - 0.06, DOOR, frontMat));
      tag(box(group, 0.002, H - 0.058, D - DOOR, W - 0.004, 0.056, DOOR, mat(0x2b2c2d)));
      box(group, 0.15, H - 0.04, D, W - 0.3, 0.016, 0.012, steel);
      box(group, W - 0.11, H - 0.038, D, 0.012, 0.012, 0.004, mat(0x3fbf6f));  // status light
    } else if (c.code === 'MW') {
      // Built-in microwave: black glass front, steel control column on the right.
      tag(box(group, 0, 0, 0, W, H, D, mat(COLOR.appliance)));
      box(group, 0.03, 0.04, D, W * 0.68, H - 0.08, 0.003, mat(0x050505));
      box(group, W * 0.76, 0.03, D, W * 0.21, H - 0.06, 0.004, steel);
      box(group, W * 0.84, H * 0.55, D + 0.004, 0.05, 0.05, 0.01, mat(0x1a1a1a));
    } else {
      tag(box(group, 0, 0, 0, W, H, D, mat(COLOR.appliance)));
      if (c.code === '5') {   // oven window
        box(group, 0.07, 0.12, D, W - 0.14, H * 0.55, 0.003, mat(0x050505));
        box(group, 0.06, H - 0.1, D, W - 0.12, 0.05, 0.004, steel);
      }
    }
    scene.add(group);
    units.set(c.cupboard_id, unit);
    return;
  }

  const fridge = c.kind === 'fridge';
  const carcass = mat(fridge ? COLOR.fridge : COLOR.carcass);
  const shelfMat = mat(fridge ? COLOR.glass : COLOR.shelf);
  tag(box(group, 0, 0, 0, W, H, CARCASS, carcass));                         // back
  tag(box(group, 0, 0, 0, CARCASS, H, Dc, carcass));                        // left
  tag(box(group, W - CARCASS, 0, 0, CARCASS, H, Dc, carcass));              // right
  tag(box(group, 0, 0, 0, W, CARCASS, Dc, carcass));                        // bottom
  tag(box(group, 0, H - CARCASS, 0, W, CARCASS, Dc, carcass));              // top
  const inner = { x0: CARCASS + 0.01, x1: W - CARCASS - 0.01, depth: Dc - CARCASS - 0.02 };

  for (const s of c.shelves) {
    const level = s.level_mm * MM, height = s.height_mm * MM;
    if (s.kind === 'drawer') {
      // Drawer: a tray that slides out, with its own front. Items live in the tray.
      const dg = new THREE.Group();
      group.add(dg);
      const dm = mat(0xdcd7cc);
      const trayH = Math.max(height - 0.06, 0.06), y0 = level + 0.03;
      tag(box(dg, inner.x0, y0, CARCASS, inner.x1 - inner.x0, 0.012, inner.depth, dm));
      tag(box(dg, inner.x0, y0, CARCASS, 0.012, trayH, inner.depth, dm));
      tag(box(dg, inner.x1 - 0.012, y0, CARCASS, 0.012, trayH, inner.depth, dm));
      tag(box(dg, inner.x0, y0, CARCASS, inner.x1 - inner.x0, trayH, 0.012, dm));
      const f = tag(box(dg, 0.002, level + 0.002, Dc, W - 0.004, height - 0.004, DOOR, frontMat));
      f.userData.shelfId = s.shelf_id;
      unit.drawers.set(s.shelf_id, { group: dg, z: 0 });
      unit.slots.set(s.shelf_id, { parent: dg, y: y0 + 0.012, maxH: trayH, ...inner, z0: CARCASS + 0.02 });
    } else {
      if (level > 0.001) box(group, CARCASS, level, CARCASS, W - 2 * CARCASS, 0.016, Dc - CARCASS - 0.01, shelfMat);
      const y = level > 0.001 ? level + 0.016 : CARCASS;
      unit.slots.set(s.shelf_id, { parent: group, y, maxH: height - 0.03, ...inner, z0: CARCASS + 0.02 });
    }
  }

  // Doors: hinged panels on a pivot at the hinge edge. `from`/`to` limit them to part of the front
  // (blind corners); the rest is a fixed panel.
  const from = (front.from ?? 0) * MM, to = (front.to != null ? front.to * MM : W);
  if (from > 0) tag(box(group, 0, 0, Dc, from, H, DOOR, frontMat));
  if (to < W - 0.001) tag(box(group, to, 0, Dc, W - to, H, DOOR, frontMat));
  const addDoor = (x0, x1, y0, y1, hinge) => {
    const pivot = new THREE.Group();
    pivot.position.set(hinge === 'left' ? x0 : x1, 0, Dc + DOOR / 2);
    const w = x1 - x0 - 0.003;
    const panel = tag(box(pivot, hinge === 'left' ? 0.0015 : -w - 0.0015, y0 + 0.0015, -DOOR / 2,
                          w, y1 - y0 - 0.003, DOOR, frontMat));
    group.add(pivot);
    unit.doors.push({ pivot, sign: hinge === 'left' ? -1 : 1, angle: 0, panel });
  };
  const n = front.doors ?? 0;
  if (n === 2 && front.layout === 'stack') {
    const split = front.split * MM;
    addDoor(from, to, 0, split, front.hinge || 'left');
    addDoor(from, to, split, H, front.hinge || 'left');
  } else if (n === 2) {
    const mid = (from + to) / 2;
    addDoor(from, mid, 0, H, 'left');
    addDoor(mid, to, 0, H, 'right');
  } else if (n === 1) {
    addDoor(from, to, 0, H, front.hinge || 'left');
  }

  // Code label from the drawing, on the first door / top drawer front.
  const label = new THREE.Mesh(new THREE.PlaneGeometry(0.12, 0.0675),
    new THREE.MeshBasicMaterial({ map: labelTexture(c.code), transparent: true }));
  if (unit.doors.length) {
    const d = unit.doors[0];
    const cx = d.sign < 0 ? 0.07 : -0.07;
    label.position.set(cx, (unit.doors.length > 1 && front.layout === 'stack') ? 0.6 * H : H * 0.82, DOOR / 2 + 0.001);
    d.pivot.add(label);
  } else if (unit.drawers.size) {
    label.position.set(W / 2, H - 0.06, D + 0.002);
    const top = [...unit.drawers.values()].at(-1);
    top.group.add(label);
  }
  scene.add(group);
  units.set(c.cupboard_id, unit);
}

// Items: simple coloured boxes in rows on their shelf, front row first.
const itemMeshes = [];
function buildItems() {
  for (const m of itemMeshes.splice(0)) {
    m.parent.remove(m);
    m.geometry.dispose();
    pickables.splice(pickables.indexOf(m), 1);
  }
  for (const c of data.cupboards) {
    const unit = units.get(c.cupboard_id);
    for (const s of c.shelves) {
      const slot = unit.slots.get(s.shelf_id);
      if (!slot) continue;
      let x = slot.x0, row = 0;
      for (const item of s.items) {
        const h0 = item.ingredient_key.length;
        const w = 0.06 + (h0 % 4) * 0.012, d = 0.065;
        const h = Math.min(slot.maxH, 0.07 + (h0 * 7 % 9) * 0.017);
        if (x + w > slot.x1) { x = slot.x0; row++; }
        const zFront = slot.z0 + slot.depth - d - row * (d + 0.015);
        if (zFront < slot.z0) break;   // shelf is full: the rest is only in the list
        const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d),
          new THREE.MeshStandardMaterial({ color: hashColor(item.ingredient_key), roughness: 0.6 }));
        m.position.set(x + w / 2, slot.y + h / 2, zFront + d / 2);
        m.userData = { cupboardId: c.cupboard_id, itemId: item.item_id, item };
        slot.parent.add(m);
        itemMeshes.push(m);
        pickables.push(m);
        x += w + 0.012;
      }
    }
  }
  applyHighlights();
}

function matchesQuery(item) {
  return query && item.ingredient_key.includes(query.toLowerCase());
}

function applyHighlights() {
  for (const unit of units.values()) {
    const hit = unit.c.shelves.some((s) => s.items.some(matchesQuery));
    unit.frontMat.emissive.setHex(hit && unit.c.cupboard_id !== selected ? COLOR.match : 0x000000);
    unit.frontMat.emissiveIntensity = 0.55;
  }
  for (const m of itemMeshes) {
    const on = m.userData.itemId === selectedItem || matchesQuery(m.userData.item);
    m.material.emissive.setHex(on ? 0x444444 : 0x000000);
    m.scale.setScalar(m.userData.itemId === selectedItem ? 1.12 : 1);
  }
}

// --------------------------------------------------------------------------- //
// Selection, camera and animation
// --------------------------------------------------------------------------- //

let camTween = null;
function flyTo(pos, target) {
  camTween = { pos: pos.clone(), target: target.clone() };
}
controls.addEventListener('start', () => { camTween = null; });

function unitView(unit, shelfId) {
  const c = unit.c;
  const center = new THREE.Vector3(c.x_mm + c.size_x_mm / 2, c.y_mm + c.size_y_mm / 2,
                                    c.z_mm + c.size_z_mm / 2).multiplyScalar(MM);
  const shelf = c.shelves.find((s) => s.shelf_id === shelfId);
  if (shelf?.kind === 'drawer') {
    // Look down into the pulled-out drawer from above the worktop.
    const target = center.clone().addScaledVector(unit.normal, DRAWER_OPEN * 0.8);
    target.y = (c.y_mm + shelf.level_mm) * MM;
    const pos = target.clone().addScaledVector(unit.normal, 0.75);
    pos.y += 0.95;
    return { pos, target };
  }
  const dist = 0.55 + Math.max(unit.W, unit.H) * 1.25;
  const pos = center.clone().addScaledVector(unit.normal, dist);
  pos.y += c.y_mm > 1200 ? -0.15 : 0.25;   // look slightly up into wall-cupboards, down into base ones
  return { pos, target: center };
}

function select(cupboardId, shelfId = null) {
  const unit = units.get(cupboardId);
  if (!unit || !unit.c.is_storage) return;
  selected = cupboardId;
  const drawerShelves = unit.c.shelves.filter((s) => s.kind === 'drawer');
  selectedShelf = shelfId ?? (drawerShelves.at(-1)?.shelf_id ?? null);
  const v = unitView(unit, selectedShelf);
  flyTo(v.pos, v.target);
  resetBtn.hidden = false;
  document.getElementById('hint').hidden = true;
  renderSide();
  applyHighlights();
}

function deselect() {
  selected = selectedShelf = selectedItem = null;
  flyTo(HOME.pos, HOME.target);
  resetBtn.hidden = true;
  renderSide();
  applyHighlights();
}
resetBtn.addEventListener('click', deselect);
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && selected && !/INPUT|SELECT/.test(document.activeElement?.tagName)) deselect();
});

const clock = new THREE.Clock();
function animate() {
  const dt = Math.min(clock.getDelta(), 0.1);
  const k = 1 - Math.exp(-dt * 7);
  for (const unit of units.values()) {
    const open = unit.c.cupboard_id === selected;
    for (const d of unit.doors) {
      d.angle += ((open ? DOOR_OPEN : 0) - d.angle) * k;
      d.pivot.rotation.y = d.sign * d.angle;
    }
    for (const [shelfId, dr] of unit.drawers) {
      dr.z += ((open && shelfId === selectedShelf ? DRAWER_OPEN : 0) - dr.z) * k;
      dr.group.position.z = dr.z;
    }
  }
  if (camTween) {
    camera.position.lerp(camTween.pos, k);
    controls.target.lerp(camTween.target, k);
    if (camera.position.distanceTo(camTween.pos) < 0.005) camTween = null;
  }
  controls.update();
  renderer.render(scene, camera);
}
renderer.setAnimationLoop(animate);

// Pointer: hover tooltip for items, click (not drag) to select.
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
function pick(e) {
  const r = renderer.domElement.getBoundingClientRect();
  pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(pointer, camera);
  return raycaster.intersectObjects(pickables, false)[0]?.object ?? null;
}

let down = null;
renderer.domElement.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener('pointerup', (e) => {
  if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
  const hit = pick(e);
  if (!hit) return;
  const { cupboardId, itemId, shelfId, item } = hit.userData;
  if (itemId) {
    selectedItem = itemId;
    select(cupboardId, item.shelf_id);
  } else if (cupboardId !== selected || shelfId) {
    selectedItem = null;
    select(cupboardId, shelfId ?? null);
  }
});
renderer.domElement.addEventListener('pointermove', (e) => {
  const hit = pick(e);
  const unit = hit && units.get(hit.userData.cupboardId);
  renderer.domElement.style.cursor = unit?.c.is_storage ? 'pointer' : '';
  if (hit?.userData.item) {
    const it = hit.userData.item;
    tip.textContent = it.name + (it.quantity != null ? ` · ${fmtQty(it)}` : '');
    const r = sceneEl.getBoundingClientRect();
    tip.style.left = `${e.clientX - r.left}px`;
    tip.style.top = `${e.clientY - r.top}px`;
    tip.hidden = false;
  } else if (unit && unit.c.cupboard_id !== selected) {
    const n = unit.c.shelves.reduce((a, s) => a + s.items.length, 0);
    tip.textContent = unit.c.is_storage ? `${unit.c.code} · ${unit.c.name} · ${n} item${n === 1 ? '' : 's'}`
                                        : unit.c.name;
    const r = sceneEl.getBoundingClientRect();
    tip.style.left = `${e.clientX - r.left}px`;
    tip.style.top = `${e.clientY - r.top}px`;
    tip.hidden = false;
  } else {
    tip.hidden = true;
  }
});
renderer.domElement.addEventListener('pointerleave', () => { tip.hidden = true; });

// --------------------------------------------------------------------------- //
// Side panel (DOM built with textContent only, so names can't inject HTML)
// --------------------------------------------------------------------------- //

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k === 'class') node.className = v;
    else if (v !== undefined && v !== null && v !== false) node[k] = v;
  }
  for (const ch of children.flat()) if (ch != null) node.append(ch);
  return node;
}

function fmtQty(it) {
  if (it.quantity == null) return it.unit || '';
  const q = Number.isInteger(it.quantity) ? it.quantity : +it.quantity.toFixed(2);
  return `${q}${it.unit ? ' ' + it.unit : ''}`;
}

const today = () => new Date().toISOString().slice(0, 10);
function daysLeft(bb) {
  return Math.round((new Date(bb) - new Date(today())) / 86400000);
}

function shelfLabel(c, s) { return `${c.code} · ${c.name} — ${s.name}`; }

function allItems() {
  const out = [];
  for (const c of data.cupboards) for (const s of c.shelves) for (const it of s.items) out.push({ it, c, s });
  return out;
}

function itemRow(it, c, s, showWhere) {
  const sub = [];
  if (it.quantity != null || it.unit) sub.push(fmtQty(it));
  let old = false;
  if (it.best_before) {
    const d = daysLeft(it.best_before);
    old = d <= 3;
    sub.push(d < 0 ? `expired ${it.best_before}` : `best before ${it.best_before}`);
  }
  if (showWhere) sub.push(`${c.code} ${s.name.toLowerCase()}`);

  const move = el('select', { title: 'Move to…', onchange: (e) => e.target.value && api('PATCH', `/api/pantry/items/${it.item_id}`, { shelf_id: +e.target.value }) },
    el('option', { value: '', textContent: 'Move…' }),
    data.cupboards.filter((cc) => cc.is_storage).map((cc) => el('optgroup', { label: `${cc.code} · ${cc.name}` },
      cc.shelves.filter((ss) => ss.shelf_id !== s.shelf_id).map((ss) => el('option', { value: ss.shelf_id, textContent: ss.name })))));

  return el('li', { class: it.item_id === selectedItem ? 'on' : '',
                    onclick: (e) => { if (e.target.tagName === 'LI' || e.target.closest('.name')) { selectedItem = it.item_id; select(c.cupboard_id, s.shelf_id); } } },
    el('span', { class: 'swatch', style: `background:#${hashColor(it.ingredient_key).getHexString()}` }),
    el('span', { class: 'name', textContent: it.name },
       sub.length ? el('span', { class: 'sub' + (old ? ' old' : ''), textContent: sub.join(' · ') }) : null),
    move,
    el('button', { class: 'icon-btn', type: 'button', title: 'Remove', textContent: '✕',
                   onclick: () => api('DELETE', `/api/pantry/items/${it.item_id}`) }));
}

function renderSide() {
  side.replaceChildren(selected ? cupboardPanel() : overviewPanel());
}

function overviewPanel() {
  const items = allItems();
  const search = el('input', { type: 'search', placeholder: 'Where is…? (e.g. pasta)', value: query,
    oninput: (e) => { query = e.target.value.trim(); applyHighlights(); results.replaceChildren(...resultsList()); } });
  const results = el('div', {}, ...resultsList());
  function resultsList() {
    if (query) {
      const hits = items.filter(({ it }) => matchesQuery(it));
      return [el('h3', { textContent: `${hits.length} found` }),
              el('ul', { class: 'stock' }, hits.map(({ it, c, s }) => itemRow(it, c, s, true)))];
    }
    const soon = items.filter(({ it }) => it.best_before && daysLeft(it.best_before) <= 7)
                      .sort((a, b) => a.it.best_before.localeCompare(b.it.best_before));
    return [
      soon.length ? el('h3', { textContent: 'Use soon' }) : null,
      soon.length ? el('ul', { class: 'stock' }, soon.map(({ it, c, s }) => itemRow(it, c, s, true))) : null,
      el('h3', { textContent: 'Cupboards' }),
      el('ul', { class: 'cupboard-list' }, data.cupboards.filter((c) => c.is_storage).map((c) => {
        const n = c.shelves.reduce((a, s) => a + s.items.length, 0);
        return el('li', { onclick: () => select(c.cupboard_id) },
          el('span', { textContent: `${c.code} · ${c.name}` }), el('span', { class: 'muted', textContent: n }));
      })),
    ];
  }
  return el('div', {},
    el('h2', { textContent: 'Pantry' }),
    el('p', { class: 'muted', textContent: `${items.length} item${items.length === 1 ? '' : 's'} in ${data.cupboards.filter((c) => c.is_storage).length} cupboards` }),
    search, results);
}

function cupboardPanel() {
  const c = data.cupboards.find((x) => x.cupboard_id === selected);
  const shelves = [...c.shelves].reverse();   // top first, like you'd read it
  const sections = shelves.map((s) => el('section', {},
    el('h3', { class: s.shelf_id === selectedShelf ? 'on' : '', onclick: () => select(c.cupboard_id, s.shelf_id) },
      el('span', { textContent: s.name }), el('span', { textContent: s.items.length })),
    el('ul', { class: 'stock' }, s.items.length ? s.items.map((it) => itemRow(it, c, s, false))
                                               : el('li', { class: 'empty-shelf', textContent: 'Empty' }))));

  const err = el('p', { class: 'form-error' });
  const shelfSel = el('select', { name: 'shelf_id' },
    shelves.map((s) => el('option', { value: s.shelf_id, textContent: s.name, selected: s.shelf_id === selectedShelf })));
  shelfSel.addEventListener('change', () => { selectedShelf = +shelfSel.value; });
  const form = el('form', {
    onsubmit: async (e) => {
      e.preventDefault();
      const f = new FormData(form);
      const body = Object.fromEntries(f.entries());
      body.shelf_id = +body.shelf_id;
      err.textContent = '';
      const res = await api('POST', '/api/pantry/items', body);
      if (res?.error) { err.textContent = res.error; return; }
      selectedShelf = body.shelf_id;
      selectedItem = res?.item_id ?? null;
      renderSide();
      side.querySelector('input[name=name]')?.focus();
    } },
    el('h3', { textContent: 'Add item' }),
    el('input', { name: 'name', placeholder: 'What? (e.g. spaghetti)', required: true, maxLength: 100, autocomplete: 'off' }),
    el('div', { class: 'row' },
      el('input', { name: 'quantity', type: 'number', step: 'any', min: 0, placeholder: 'Qty' }),
      el('input', { name: 'unit', placeholder: 'Unit (g, pack…)', maxLength: 20 })),
    el('label', {}, el('small', { textContent: 'Best before (optional)' }), el('input', { name: 'best_before', type: 'date' })),
    shelfSel, err,
    el('button', { type: 'submit', textContent: 'Add' }));

  return el('div', {},
    el('h2', { textContent: `${c.code} · ${c.name}` }),
    c.notes ? el('p', { class: 'muted', textContent: c.notes }) : null,
    sections, form);
}

// --------------------------------------------------------------------------- //
// Data
// --------------------------------------------------------------------------- //

async function api(method, url, body) {
  const res = await fetch(url, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const out = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) return out?.error ? out : { error: `Request failed (${res.status})` };
  await reload();
  return out;
}

async function reload() {
  data = await (await fetch('/api/pantry')).json();
  for (const c of data.cupboards) {
    const unit = units.get(c.cupboard_id);
    if (unit) unit.c = c;
  }
  buildItems();
  renderSide();
}

async function init() {
  data = await (await fetch('/api/pantry')).json();
  buildRoom(data.room, data.decor);
  for (const c of data.cupboards) buildUnit(c);
  resize();
  buildItems();
  renderSide();
}
init().catch((e) => { side.textContent = `Could not load the pantry: ${e.message}`; });
