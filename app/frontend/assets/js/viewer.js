"use strict";
/* Small software 3D viewer for the assisted page: 2D canvas, orthographic, painter's algorithm, Z up, orbit + zoom, click to pick.
   No WebGL and no external library, so it works offline and in any browser. It draws a *picture* (thinned meshes); it is not a measurement.
   Scene format: see app/services/assisted/geometry.py. Coordinates are millimetres. */

class SoftViewer {
  constructor(canvas, onPick) {
    this.c = canvas; this.ctx = canvas.getContext("2d"); this.onPick = onPick || (() => {});
    this.az = 0.65; this.el = 0.5; this.zoom = 1; this.center = [0, 0, 0]; this.radius = 100;
    this.objects = new Map(); this.instances = []; this.plate = null;
    this.selected = new Set(); this.colours = new Map(); this.hover = null; this.world = []; this.proj = null;
    this.joints = []; this.focusJoint = null; this.pose = new Map(); this.jointParent = new Map(); this.assembly = new Map();
    this._bind();
  }

  setScene(scene) {
    this.objects = new Map(scene.objects.map((o) => [o.object_id, { ...o, tris: SoftViewer.decode(o.tris_b64) }]));
    this.instances = scene.instances;
    this.setPlate(scene.plates[0] ?? null);
  }

  static decode(b64) {
    const bin = atob(b64), bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Float32Array(bytes.buffer);
  }

  setPlate(plate) {
    this.plate = plate;
    const { lo, hi } = this._buildWorld(true);
    this.bounds = { lo, hi };
    this.center = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
    this.radius = Math.max(1, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2);
    this.zoom = 1; this.draw();
  }

  /* Movement preview (slice 3b): `matrices` is {partId: [12 numbers]} for ONE object, a row-major 3x4 in the object's own space (rest pose to posed);
     `jointParents` is {jointId: partId} so each joint marker can follow the part it is attached to. Parts are only moved when the viewer holds
     per-part triangle ranges for the object (not when a model was too big to keep them); the camera does not move. */
  setPose(objectId, matrices, jointParents) {
    if (matrices) this.pose.set(objectId, new Map(Object.entries(matrices).map(([k, v]) => [Number(k), v])));
    else this.pose.delete(objectId);
    this.jointParent = new Map(Object.entries(jointParents || {}).map(([k, v]) => [Number(k), v]));
    this._buildWorld(false); this.draw();
  }
  clearPose() { this.pose.clear(); this.jointParent = new Map(); this._buildWorld(false); this.draw(); }
  canPose(objectId) { const o = this.objects.get(objectId); return !!(o && this._ranges(o)); }

  // per-part triangle ranges [{pid, start, count}] if they cover every drawn triangle, else null
  _ranges(o) {
    const parts = (o.parts || []).filter((p) => !p.ignored && p.shown_count > 0);
    if (!parts.length || parts.reduce((s, p) => s + p.shown_count, 0) !== o.tris.length / 9) return null;
    return parts.map((p) => ({ pid: p.part_id, start: p.shown_start, count: p.shown_count }));
  }

  static mul(a, b) {   // 3x4 row-major times 3x4 row-major (both affine)
    const r = new Array(12);
    for (let i = 0; i < 3; i++) for (let j = 0; j < 4; j++) {
      r[i * 4 + j] = a[i * 4] * b[j] + a[i * 4 + 1] * b[4 + j] + a[i * 4 + 2] * b[8 + j] + (j === 3 ? a[i * 4 + 3] : 0);
    }
    return r;
  }

  _partMatrix(inst, partId) {
    const pm = this.pose.get(inst.object_id !== undefined ? inst.object_id : inst.id), m = pm && pm.get(partId);
    return m ? SoftViewer.mul(this._instMatrix(inst), m) : this._instMatrix(inst);
  }

  /* Objects joined by a ball and socket (D71): `matrix` is a row-major 3x4 in PLATE space, put in front of the object's own plate matrix, so a socket piece that
     is printed apart can be shown sitting on its ball and turned. Passing null puts the object back where the plate has it. */
  _instMatrix(inst) {
    const a = this.assembly && this.assembly.get(inst.object_id);
    return a ? SoftViewer.mul(a, inst.matrix) : inst.matrix;
  }
  setAssembly(objectId, matrix) { if (matrix) this.assembly.set(objectId, matrix); else this.assembly.delete(objectId); this._buildWorld(false); this.draw(); }
  clearAssembly() { this.assembly.clear(); this._buildWorld(false); this.draw(); }

  _buildWorld(wantBounds) {
    this.world = [];
    let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    const plate = this.plate;
    for (const inst of this.instances) {
      if (plate !== null && inst.plate !== plate) continue;
      const o = this.objects.get(inst.object_id); if (!o) continue;
      const src = o.tris, out = new Float32Array(src.length), posed = this.pose.has(inst.object_id) ? this._ranges(o) : null;
      const runs = posed ? posed.map((r) => ({ s: r.start, n: r.count, m: this._partMatrix(inst, r.pid) })) : [{ s: 0, n: src.length / 9, m: this._instMatrix(inst) }];
      for (const run of runs) {
        const m = run.m;
        for (let i = run.s * 3; i < (run.s + run.n) * 3; i++) {
          const x = src[i * 3], y = src[i * 3 + 1], z = src[i * 3 + 2];
          const X = m[0] * x + m[1] * y + m[2] * z + m[3], Y = m[4] * x + m[5] * y + m[6] * z + m[7], Z = m[8] * x + m[9] * y + m[10] * z + m[11];
          out[i * 3] = X; out[i * 3 + 1] = Y; out[i * 3 + 2] = Z;
          if (wantBounds) {
            if (X < lo[0]) lo[0] = X; if (Y < lo[1]) lo[1] = Y; if (Z < lo[2]) lo[2] = Z;
            if (X > hi[0]) hi[0] = X; if (Y > hi[1]) hi[1] = Y; if (Z > hi[2]) hi[2] = Z;
          }
        }
      }
      this.world.push({ id: inst.object_id, iid: inst.instance_id, v: out });
    }
    if (!isFinite(lo[0])) { lo = [0, 0, 0]; hi = [1, 1, 1]; }
    return { lo, hi };
  }

  setSelection(ids) { this.selected = new Set(ids); this.draw(); }
  setColours(map) { this.colours = new Map(map); this.draw(); }
  /* Joint markers: `joints` are the API's joint dicts (centre, axis, overlay points in OBJECT space, mm). They are drawn on top of the model
     (no depth test), at the first instance of their object on the current plate. `focus` is the joint id to emphasise. */
  setJoints(joints, focus) { this.joints = joints || []; this.focusJoint = focus ?? null; this.draw(); }

  _bind() {
    let down = null, moved = false;
    this.c.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY, az: this.az, el: this.el }; moved = false; this.c.setPointerCapture(e.pointerId); });
    this.c.addEventListener("pointermove", (e) => {
      if (down) {
        const dx = e.clientX - down.x, dy = e.clientY - down.y;
        if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
        if (moved) { this.az = down.az - dx * 0.01; this.el = Math.max(-1.5, Math.min(1.5, down.el + dy * 0.01)); this.draw(); }
      } else {
        const h = this.pick(e); if (h !== this.hover) { this.hover = h; this.draw(); }
      }
    });
    this.c.addEventListener("pointerup", (e) => { if (down && !moved) { const h = this.pick(e); if (h !== null) this.onPick(h); } down = null; });
    this.c.addEventListener("pointerleave", () => { this.hover = null; });
    this.c.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom = Math.max(0.2, Math.min(12, this.zoom * (e.deltaY < 0 ? 1.12 : 1 / 1.12))); this.draw(); }, { passive: false });
    new ResizeObserver(() => this.draw()).observe(this.c);
  }

  _size() {
    const r = this.c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
    const w = Math.max(50, Math.round(r.width * dpr)), h = Math.max(50, Math.round(r.height * dpr));
    if (this.c.width !== w || this.c.height !== h) { this.c.width = w; this.c.height = h; }
    return { w, h, dpr };
  }


  draw() {
    const { w, h } = this._size(), ctx = this.ctx;
    ctx.clearRect(0, 0, w, h);
    const scale = (Math.min(w, h) / (this.radius * 2.6)) * this.zoom, cx = w / 2, cy = h / 2;
    const ca = Math.cos(this.az), sa = Math.sin(this.az), ce = Math.cos(this.el), se = Math.sin(this.el);
    const px = (X, Y, Z) => {
      const x = X - this.center[0], y = Y - this.center[1], z = Z - this.center[2];
      const x1 = ca * x - sa * y, y1 = sa * x + ca * y;
      return [cx + x1 * scale, cy - (ce * z + se * y1) * scale, ce * y1 - se * z];
    };
    // bed: a grid on z = plate floor, fitted to what is on the plate
    const { lo, hi } = this.bounds || { lo: [0, 0, 0], hi: [1, 1, 1] };
    const pad = Math.max(10, this.radius * 0.25), x0 = lo[0] - pad, x1 = hi[0] + pad, y0 = lo[1] - pad, y1 = hi[1] + pad, zf = lo[2];
    const corner = [px(x0, y0, zf), px(x1, y0, zf), px(x1, y1, zf), px(x0, y1, zf)];
    ctx.fillStyle = getComputedStyle(document.body).getPropertyValue("--bg") || "#222"; ctx.strokeStyle = "rgba(128,128,128,.35)"; ctx.lineWidth = 1;
    ctx.beginPath(); corner.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]))); ctx.closePath(); ctx.fill(); ctx.stroke();
    const step = this._gridStep(Math.max(x1 - x0, y1 - y0));
    ctx.beginPath();
    for (let gx = Math.ceil(x0 / step) * step; gx <= x1; gx += step) { const a = px(gx, y0, zf), b = px(gx, y1, zf); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); }
    for (let gy = Math.ceil(y0 / step) * step; gy <= y1; gy += step) { const a = px(x0, gy, zf), b = px(x1, gy, zf); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); }
    ctx.globalAlpha = 0.5; ctx.stroke(); ctx.globalAlpha = 1;

    // triangles
    const light = [0.35, -0.45, 0.82];
    const tris = [];
    this.world.forEach((inst, k) => {
      const v = inst.v, n = v.length / 9;
      for (let i = 0; i < n; i++) {
        const o = i * 9;
        const a = px(v[o], v[o + 1], v[o + 2]), b = px(v[o + 3], v[o + 4], v[o + 5]), c = px(v[o + 6], v[o + 7], v[o + 8]);
        const ux = v[o + 3] - v[o], uy = v[o + 4] - v[o + 1], uz = v[o + 5] - v[o + 2], wx = v[o + 6] - v[o], wy = v[o + 7] - v[o + 1], wz = v[o + 8] - v[o + 2];
        let nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx; const l = Math.hypot(nx, ny, nz) || 1; nx /= l; ny /= l; nz /= l;
        tris.push({ a, b, c, d: (a[2] + b[2] + c[2]) / 3, s: Math.abs(nx * light[0] + ny * light[1] + nz * light[2]), k });
      }
    });
    tris.sort((p, q) => p.d - q.d);
    this.proj = tris;
    for (const t of tris) {
      const inst = this.world[t.k], base = this._colour(inst.id);
      const sh = 0.45 + 0.55 * t.s;
      ctx.fillStyle = `rgb(${Math.round(base[0] * sh)},${Math.round(base[1] * sh)},${Math.round(base[2] * sh)})`;
      ctx.strokeStyle = ctx.fillStyle; ctx.lineWidth = 0.6;
      ctx.beginPath(); ctx.moveTo(t.a[0], t.a[1]); ctx.lineTo(t.b[0], t.b[1]); ctx.lineTo(t.c[0], t.c[1]); ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    this._drawJoints(px, scale);
  }

  _drawJoints(px, scale) {
    if (!this.joints.length) return;
    const ctx = this.ctx, dpr = window.devicePixelRatio || 1;
    const colourOf = (j) => (j.status === "confirmed" ? "#2fb36b" : j.status === "rejected" ? "#8a8a92" : "#f0a020");
    // the focused joint is drawn last so it sits on top
    const order = [...this.joints].sort((a, b) => (a.id === this.focusJoint) - (b.id === this.focusJoint));
    for (const j of order) {
      const inst = this.instances.find((i) => i.object_id === j.object_id && (this.plate === null || i.plate === this.plate));
      if (!inst || !j.centre) continue;
      const pp = this.jointParent.get(j.id), m = pp !== undefined && this.pose.has(j.object_id) ? this._partMatrix(inst, pp) : this._instMatrix(inst), tf = (p) => px(m[0] * p[0] + m[1] * p[1] + m[2] * p[2] + m[3], m[4] * p[0] + m[5] * p[1] + m[6] * p[2] + m[7], m[8] * p[0] + m[9] * p[1] + m[10] * p[2] + m[11]);
      const focus = j.id === this.focusJoint, col = colourOf(j);
      ctx.globalAlpha = j.status === "rejected" && !focus ? 0.35 : 1;
      ctx.fillStyle = col; ctx.strokeStyle = col; ctx.lineWidth = (focus ? 3 : 1.5) * dpr;
      for (const p of j.overlay || []) { const q = tf(p); ctx.beginPath(); ctx.arc(q[0], q[1], (focus ? 2.2 : 1.4) * dpr, 0, 7); ctx.fill(); }
      if (j.axis && j.effective_kind === "revolute") {
        const half = Math.max(4, (j.radius_a_mm || 2) * 2.5), a = tf(j.centre.map((c, i) => c - j.axis[i] * half)), b = tf(j.centre.map((c, i) => c + j.axis[i] * half));
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      }
      const c = tf(j.centre), r = Math.max(5 * dpr, (j.radius_a_mm || 2) * scale);
      ctx.beginPath(); ctx.arc(c[0], c[1], r, 0, 7); ctx.stroke();
      if (focus) { ctx.strokeStyle = "#fff"; ctx.lineWidth = 1 * dpr; ctx.beginPath(); ctx.arc(c[0], c[1], r + 3 * dpr, 0, 7); ctx.stroke(); }
      ctx.globalAlpha = 1;
    }
  }

  _gridStep(span) { const raw = span / 8, p = Math.pow(10, Math.floor(Math.log10(raw))); return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw) || p * 10; }

  _colour(id) {
    const hex = this.colours.get(id);
    let base;
    if (hex && /^#?[0-9a-f]{6}/i.test(hex)) { const h = hex.replace("#", ""); base = [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]; }
    else if (this.selected.has(id)) base = [76, 139, 245];
    else base = [150, 150, 158];
    if (id === this.hover) base = base.map((x) => Math.min(255, x + 45));
    if (!this.selected.has(id) && this.selected.size) base = base.map((x) => Math.round(x * 0.6 + 40));
    return base;
  }

  pick(e) {
    if (!this.proj) return null;
    const r = this.c.getBoundingClientRect(), dpr = this.c.width / r.width, X = (e.clientX - r.left) * dpr, Y = (e.clientY - r.top) * dpr;
    for (let i = this.proj.length - 1; i >= 0; i--) {
      const { a, b, c } = this.proj[i];
      const d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1]); if (Math.abs(d) < 1e-9) continue;
      const l1 = ((b[1] - c[1]) * (X - c[0]) + (c[0] - b[0]) * (Y - c[1])) / d, l2 = ((c[1] - a[1]) * (X - c[0]) + (a[0] - c[0]) * (Y - c[1])) / d;
      if (l1 >= 0 && l2 >= 0 && 1 - l1 - l2 >= 0) return this.world[this.proj[i].k].id;
    }
    return null;
  }
}
