"use strict";
/* The real plate viewer (DECISIONS D68): WebGL2, full-detail meshes with the file's per-triangle paint, flat shading by screen-space
   derivatives, depth buffer, orthographic orbit camera, click/hover picking by drawing object ids into an off-screen buffer.
   Same methods as SoftViewer (viewer.js), which stays as the fallback when WebGL2 is not available. Coordinates are millimetres, Z up.
   Meshes come from /api/assisted/assets/{id}/meshes (binary, see geometry.pack_meshes): one per GROUP of identical objects, shared by all copies. */

const GL_VS = `#version 300 es
in vec3 aPos; in float aFil;
uniform mat4 uModel; uniform vec3 uCenter; uniform mat3 uRot; uniform vec3 uScale;
out vec3 vView; out float vFil;
void main() {
  vec3 w = (uModel * vec4(aPos, 1.0)).xyz - uCenter;
  vec3 v = uRot * w; vView = vec3(v.x, v.y, -v.z); vFil = aFil;   // v.z grows away from the camera
  gl_Position = vec4(v.x * uScale.x, v.y * uScale.y, v.z * uScale.z, 1.0);
}`;

const GL_FS = `#version 300 es
precision highp float;
in vec3 vView; in float vFil;
uniform vec3 uPal[17]; uniform vec3 uDef; uniform vec3 uTint; uniform float uTintMix; uniform float uDim; uniform float uBright;
uniform int uMode; uniform vec3 uFlat; uniform vec3 uBg;
out vec4 o;
void main() {
  if (uMode == 1) { o = vec4(uFlat, 1.0); return; }
  int f = int(vFil + 0.5);
  vec3 base = (f == 0 || f > 16) ? uDef : uPal[f];
  vec3 n = normalize(cross(dFdx(vView), dFdy(vView)));
  if (n.z < 0.0) n = -n;
  vec3 L = normalize(vec3(-0.35, 0.5, 0.8));
  float d = max(dot(n, L), 0.0);
  vec3 H = normalize(L + vec3(0.0, 0.0, 1.0));
  float s = pow(max(dot(n, H), 0.0), 32.0) * 0.16;
  vec3 c = base * (0.36 + 0.74 * d) + vec3(s);
  c = mix(c, uTint, uTintMix); c *= uBright; c = mix(c, uBg, uDim);
  o = vec4(c, 1.0);
}`;

const GL_GREY = [0.62, 0.62, 0.66];

function glHex(hex) {
  const m = /^#?([0-9a-f]{6})/i.exec(String(hex || ""));
  if (!m) return null;
  const h = m[1]; return [parseInt(h.slice(0, 2), 16) / 255, parseInt(h.slice(2, 4), 16) / 255, parseInt(h.slice(4, 6), 16) / 255];
}

class GLViewer {
  constructor(canvas, onPick) {
    const gc = document.createElement("canvas");
    const gl = gc.getContext("webgl2", { antialias: true });
    if (!gl) throw new Error("no WebGL2");
    this.gl = gl; this.gc = gc; this.c = canvas; this.ctx = canvas.getContext("2d"); this.onPick = onPick || (() => {});
    const wrap = document.createElement("div"); wrap.style.cssText = "position:relative;width:100%;";
    canvas.parentNode.insertBefore(wrap, canvas); wrap.appendChild(canvas);
    gc.style.cssText = "position:absolute;left:0;top:0;width:100%;height:100%;border-radius:8px;";
    wrap.insertBefore(gc, canvas);
    canvas.style.background = "transparent"; canvas.style.position = "relative";
    this.az = 0.65; this.el = 0.5; this.zoom = 1; this.center = [0, 0, 0]; this.radius = 100; this.bounds = { lo: [0, 0, 0], hi: [1, 1, 1] };
    this.scene = null; this.instances = []; this.plate = null; this.meshes = new Map(); this.repOf = new Map(); this.defFil = new Map();
    this.selected = new Set(); this.colours = new Map(); this.palette = []; this.hover = null; this.world = [];
    this.joints = []; this.focusJoint = null; this.pose = new Map(); this.jointParent = new Map(); this.assembly = new Map(); this.status = ""; this._token = 0;
    this._partMatrix = SoftViewer.prototype._partMatrix; this._instMatrix = SoftViewer.prototype._instMatrix; this._drawJoints = SoftViewer.prototype._drawJoints; this._gridStep = SoftViewer.prototype._gridStep;
    this._initGL(); this._bind();
  }

  _initGL() {
    const gl = this.gl, sh = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    const p = gl.createProgram(); gl.attachShader(p, sh(gl.VERTEX_SHADER, GL_VS)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, GL_FS));
    gl.bindAttribLocation(p, 0, "aPos"); gl.bindAttribLocation(p, 1, "aFil"); gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    this.prog = p; this.u = {};
    for (const n of ["uModel", "uCenter", "uRot", "uScale", "uPal", "uDef", "uTint", "uTintMix", "uDim", "uBright", "uMode", "uFlat", "uBg"]) this.u[n] = gl.getUniformLocation(p, n);
    this.fbo = null;
  }

  // ---- data ------------------------------------------------------------------------------------------------------------------------
  setScene(scene) {
    this.scene = scene; this.instances = scene.instances; this.meshes = new Map(); this.repOf = new Map(); this.defFil = new Map();
    const groups = (scene.grouping && scene.grouping.groups) || [];
    for (const o of scene.objects) { const g = groups.find((x) => x.object_ids.includes(o.object_id)); this.repOf.set(o.object_id, g ? g.object_ids[0] : o.object_id); this.defFil.set(o.object_id, o.default_filament || 1); }
    this.plate = scene.plates[0] ?? null; this._load();
  }

  async _load() {
    const tok = ++this._token, reps = [...new Set(this.repOf.values())];
    this.status = "Loading the full-detail model (a big painted file takes about ten seconds the first time)..."; this.draw();
    try {
      const r = await fetch(`/api/assisted/assets/${this.scene.asset.asset_id}/meshes?ids=${reps.join(",")}`);
      if (!r.ok) { let d = ""; try { d = (await r.json()).detail || ""; } catch (e) { /* not json */ } throw new Error(d || `HTTP ${r.status}`); }
      const buf = await r.arrayBuffer(); if (tok !== this._token) return;
      this._upload(buf); this.status = ""; this.setPlate(this.plate);
    } catch (e) { if (tok === this._token) { this.status = "Could not load the detailed model: " + e.message; this.draw(); } }
  }

  _upload(buf) {
    const gl = this.gl, dv = new DataView(buf);
    if (String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3)) !== "FMSH") throw new Error("unexpected data from the server");
    const hl = dv.getUint32(4, true), head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, hl))), base = 8 + hl;
    for (const m of head.meshes) {
      const pos = new Float32Array(buf, base + m.pos, m.tris * 9), col = new Uint8Array(buf, base + m.col, m.tris), vc = new Uint8Array(m.tris * 3);
      let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
      for (let i = 0; i < m.tris; i++) { vc[i * 3] = vc[i * 3 + 1] = vc[i * 3 + 2] = col[i]; }
      for (let i = 0; i < pos.length; i += 3) for (let k = 0; k < 3; k++) { const v = pos[i + k]; if (v < lo[k]) lo[k] = v; if (v > hi[k]) hi[k] = v; }
      const vao = gl.createVertexArray(); gl.bindVertexArray(vao);
      const pb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, pb); gl.bufferData(gl.ARRAY_BUFFER, pos, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      const cb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, cb); gl.bufferData(gl.ARRAY_BUFFER, vc, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 1, gl.UNSIGNED_BYTE, false, 0, 0);
      gl.bindVertexArray(null);
      this.meshes.set(m.object_id, { vao, tris: m.tris, parts: m.parts || [], lo, hi, thinned: !!m.thinned });
    }
  }

  setPlate(plate) {
    this.plate = plate;
    this.world = [];
    let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (const inst of this.instances) {
      if (plate !== null && inst.plate !== plate) continue;
      const mesh = this.meshes.get(this.repOf.get(inst.object_id)); if (!mesh) continue;
      this.world.push({ id: inst.object_id, inst, mesh });
      const m = inst.matrix;
      for (let c = 0; c < 8; c++) {
        const x = c & 1 ? mesh.hi[0] : mesh.lo[0], y = c & 2 ? mesh.hi[1] : mesh.lo[1], z = c & 4 ? mesh.hi[2] : mesh.lo[2];
        const X = m[0] * x + m[1] * y + m[2] * z + m[3], Y = m[4] * x + m[5] * y + m[6] * z + m[7], Z = m[8] * x + m[9] * y + m[10] * z + m[11];
        if (X < lo[0]) lo[0] = X; if (Y < lo[1]) lo[1] = Y; if (Z < lo[2]) lo[2] = Z; if (X > hi[0]) hi[0] = X; if (Y > hi[1]) hi[1] = Y; if (Z > hi[2]) hi[2] = Z;
      }
    }
    if (!isFinite(lo[0])) { lo = [0, 0, 0]; hi = [1, 1, 1]; }
    this.bounds = { lo, hi }; this._buildBed();
    this.center = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
    this.radius = Math.max(1, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2);
    this.zoom = 1; this.draw();
  }

  _buildBed() {
    const gl = this.gl, { lo, hi } = this.bounds, radius = Math.max(1, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2);
    const pad = Math.max(10, radius * 0.25), x0 = lo[0] - pad, x1 = hi[0] + pad, y0 = lo[1] - pad, y1 = hi[1] + pad, z = lo[2] - Math.max(0.05, radius * 0.002);
    const quad = [x0, y0, z, x1, y0, z, x1, y1, z, x0, y0, z, x1, y1, z, x0, y1, z], lines = [], step = this._gridStep(Math.max(x1 - x0, y1 - y0)), z2 = z + radius * 0.0005;
    for (let gx = Math.ceil(x0 / step) * step; gx <= x1; gx += step) lines.push(gx, y0, z2, gx, y1, z2);
    for (let gy = Math.ceil(y0 / step) * step; gy <= y1; gy += step) lines.push(x0, gy, z2, x1, gy, z2);
    const mk = (arr) => { const vao = gl.createVertexArray(); gl.bindVertexArray(vao); const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(arr), gl.STATIC_DRAW); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.disableVertexAttribArray(1); gl.vertexAttrib1f(1, 0); gl.bindVertexArray(null); return { vao, n: arr.length / 3 }; };
    this.bed = { quad: mk(quad), grid: mk(lines) };
  }

  // ---- state from the page ---------------------------------------------------------------------------------------------------------
  setPose(objectId, matrices, jointParents) {
    if (matrices) this.pose.set(objectId, new Map(Object.entries(matrices).map(([k, v]) => [Number(k), v]))); else this.pose.delete(objectId);
    this.jointParent = new Map(Object.entries(jointParents || {}).map(([k, v]) => [Number(k), v])); this.draw();
  }
  clearPose() { this.pose.clear(); this.jointParent = new Map(); this.draw(); }
  setAssembly(objectId, matrix) { if (matrix) this.assembly.set(objectId, matrix); else this.assembly.delete(objectId); this.draw(); }   // see SoftViewer._instMatrix
  clearAssembly() { this.assembly.clear(); this.draw(); }
  canPose(objectId) { const m = this.meshes.get(this.repOf.get(objectId)); return !!(m && m.parts.length); }
  setSelection(ids) { this.selected = new Set(ids); this.draw(); }
  setColours(map) { this.colours = new Map(map); this.draw(); }             // object id -> hex, for that object's unpainted surface
  setPalette(map) { this.palette = []; for (const [n, hex] of Object.entries(map || {})) this.palette[Number(n)] = glHex(hex); this.draw(); }   // file filament number -> hex
  setJoints(joints, focus) { this.joints = joints || []; this.focusJoint = focus ?? null; this.draw(); }

  // ---- drawing ---------------------------------------------------------------------------------------------------------------------
  _size() {
    const r = this.c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
    const w = Math.max(50, Math.round(r.width * dpr)), h = Math.max(50, Math.round(r.height * dpr));
    for (const c of [this.c, this.gc]) if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    return { w, h, dpr };
  }

  _camera(w, h) {
    const ca = Math.cos(this.az), sa = Math.sin(this.az), ce = Math.cos(this.el), se = Math.sin(this.el);
    const scale = (Math.min(w, h) / (this.radius * 2.6)) * this.zoom;
    const rot = new Float32Array([ca, se * sa, ce * sa, -sa, se * ca, ce * ca, 0, ce, -se]);      // column-major mat3: rows are the camera axes
    return { ca, sa, ce, se, scale, rot };
  }

  _setCommon(cam, w, h) {
    const gl = this.gl, u = this.u;
    gl.uniform3fv(u.uCenter, this.center); gl.uniformMatrix3fv(u.uRot, false, cam.rot);
    gl.uniform3f(u.uScale, (2 * cam.scale) / w, (2 * cam.scale) / h, 1 / (this.radius * 4));
    const pal = new Float32Array(17 * 3);
    for (let n = 0; n <= 16; n++) pal.set(this.palette[n] || GL_GREY, n * 3);
    gl.uniform3fv(u.uPal, pal);
    gl.uniform3f(u.uBg, ...this._bg());
  }

  _bg() {
    if (!this._bgc) { const v = getComputedStyle(document.body).getPropertyValue("--panel").trim(); this._bgc = glHex(v) || [0.96, 0.96, 0.97]; }
    return this._bgc;
  }

  _model(m) { return new Float32Array([m[0], m[4], m[8], 0, m[1], m[5], m[9], 0, m[2], m[6], m[10], 0, m[3], m[7], m[11], 1]); }

  _drawInstances(pickMode) {
    const gl = this.gl, u = this.u, any = this.selected.size > 0;
    this.world.forEach((w, k) => {
      const inst = w.inst, posed = this.pose.has(inst.object_id) && w.mesh.parts.length;
      if (pickMode) { const id = k + 1; gl.uniform3f(u.uFlat, (id & 255) / 255, ((id >> 8) & 255) / 255, ((id >> 16) & 255) / 255); }
      else {
        const sel = this.selected.has(w.id), def = glHex(this.colours.get(w.id)) || this.palette[this.defFil.get(w.id)] || GL_GREY;
        gl.uniform3fv(u.uDef, def);
        gl.uniform3f(u.uTint, 0.30, 0.55, 0.96); gl.uniform1f(u.uTintMix, sel ? 0.28 : 0);
        gl.uniform1f(u.uDim, any && !sel ? 0.55 : 0); gl.uniform1f(u.uBright, this.hover === w.id ? 1.18 : 1);
      }
      gl.bindVertexArray(w.mesh.vao);
      if (posed) for (const p of w.mesh.parts) { gl.uniformMatrix4fv(u.uModel, false, this._model(this._partMatrix(inst, p.part_id))); gl.drawArrays(gl.TRIANGLES, p.start * 3, p.count * 3); }
      else { gl.uniformMatrix4fv(u.uModel, false, this._model(this._instMatrix(inst))); gl.drawArrays(gl.TRIANGLES, 0, w.mesh.tris * 3); }
    });
    gl.bindVertexArray(null);
  }

  draw() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = 0; this._draw(); });
  }

  _draw() {
    const { w, h, dpr } = this._size(), gl = this.gl, u = this.u, cam = this._camera(w, h), bg = this._bg();
    gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, w, h);
    gl.clearColor(bg[0], bg[1], bg[2], 1); gl.clearDepth(1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LESS); gl.disable(gl.CULL_FACE);
    gl.useProgram(this.prog); this._setCommon(cam, w, h);
    if (this.bed) {
      gl.uniform1i(u.uMode, 1); gl.uniformMatrix4fv(u.uModel, false, this._model([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]));
      gl.uniform3f(u.uFlat, bg[0] * 0.93, bg[1] * 0.93, bg[2] * 0.95); gl.bindVertexArray(this.bed.quad.vao); gl.drawArrays(gl.TRIANGLES, 0, this.bed.quad.n);
      gl.uniform3f(u.uFlat, 0.55, 0.55, 0.6); gl.bindVertexArray(this.bed.grid.vao); gl.drawArrays(gl.LINES, 0, this.bed.grid.n);
    }
    gl.uniform1i(u.uMode, 0); this._drawInstances(false);
    // 2D overlay: joints and the status line
    const ctx = this.ctx; ctx.clearRect(0, 0, w, h);
    const px = (X, Y, Z) => {
      const x = X - this.center[0], y = Y - this.center[1], z = Z - this.center[2], x1 = cam.ca * x - cam.sa * y, y1 = cam.sa * x + cam.ca * y;
      return [w / 2 + x1 * cam.scale, h / 2 - (cam.ce * z + cam.se * y1) * cam.scale, cam.ce * y1 - cam.se * z];
    };
    this._drawJoints(px, cam.scale);
    if (this.status) { ctx.fillStyle = "rgba(90,90,100,.95)"; ctx.font = `${13 * dpr}px sans-serif`; ctx.textAlign = "center"; ctx.fillText(this.status, w / 2, h / 2); ctx.textAlign = "start"; }
    else if (this.meshes.size && this.meshes.size && [...this.meshes.values()].some((m) => m.thinned)) { ctx.fillStyle = "rgba(90,90,100,.9)"; ctx.font = `${11 * dpr}px sans-serif`; ctx.fillText("a very large mesh is thinned in this picture", 8 * dpr, h - 8 * dpr); }
  }

  // ---- picking: draw object ids off screen, read one pixel -------------------------------------------------------------------------
  _ensureFbo(w, h) {
    const gl = this.gl;
    if (this.fbo && this.fbo.w === w && this.fbo.h === h) return;
    if (this.fbo) { gl.deleteFramebuffer(this.fbo.f); gl.deleteTexture(this.fbo.t); gl.deleteRenderbuffer(this.fbo.d); }
    const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    const d = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, d); gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, w, h);
    const f = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0); gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, d);
    this.fbo = { f, t, d, w, h };
  }

  pick(e) {
    if (!this.world.length) return null;
    const { w, h } = this._size(), gl = this.gl, r = this.c.getBoundingClientRect(), k = w / r.width;
    const X = Math.floor((e.clientX - r.left) * k), Y = Math.floor(h - 1 - (e.clientY - r.top) * k);
    if (X < 0 || Y < 0 || X >= w || Y >= h) return null;
    this._ensureFbo(w, h); gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo.f); gl.viewport(0, 0, w, h);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.DEPTH_TEST);
    gl.useProgram(this.prog); this._setCommon(this._camera(w, h), w, h); gl.uniform1i(this.u.uMode, 1); this._drawInstances(true);
    const px = new Uint8Array(4); gl.readPixels(X, Y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    const id = px[0] | (px[1] << 8) | (px[2] << 16);
    return id > 0 && id <= this.world.length ? this.world[id - 1].id : null;
  }

  _bind() {
    let down = null, moved = false, last = 0;
    this.c.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY, az: this.az, el: this.el }; moved = false; this.c.setPointerCapture(e.pointerId); });
    this.c.addEventListener("pointermove", (e) => {
      if (down) {
        const dx = e.clientX - down.x, dy = e.clientY - down.y;
        if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
        if (moved) { this.az = down.az - dx * 0.01; this.el = Math.max(-1.5, Math.min(1.5, down.el + dy * 0.01)); this.draw(); }
      } else if (performance.now() - last > 120) {
        last = performance.now(); const h = this.pick(e); if (h !== this.hover) { this.hover = h; this.draw(); }
      }
    });
    this.c.addEventListener("pointerup", (e) => { if (down && !moved) { const h = this.pick(e); if (h !== null) this.onPick(h); } down = null; });
    this.c.addEventListener("pointerleave", () => { if (this.hover !== null) { this.hover = null; this.draw(); } });
    this.c.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom = Math.max(0.2, Math.min(12, this.zoom * (e.deltaY < 0 ? 1.12 : 1 / 1.12))); this.draw(); }, { passive: false });
    new ResizeObserver(() => this.draw()).observe(this.c);
  }
}

// The page asks for SceneViewer; it is the WebGL viewer when the browser has WebGL2, else the old software one.
class SceneViewer {
  constructor(canvas, onPick) {
    try { return new GLViewer(canvas, onPick); } catch (e) { return new SoftViewer(canvas, onPick); }
  }
}
