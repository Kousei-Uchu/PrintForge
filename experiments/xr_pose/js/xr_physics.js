// xr_physics.js - constraint-based posing + simple gravity settle for XR.
// Matches Forge kinematics semantics (revolute/spherical/contact, X-Y-Z euler, axis+centre, limits).
// No external deps.

import { sub, add, scale, len, norm } from "./xr_markers.js";

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
function degToRad(d) { return d * Math.PI / 180; }

function rotAboutAxis(axis, degrees) {
  let [ax,ay,az] = axis;
  const n = Math.hypot(ax,ay,az) || 1;
  ax/=n; ay/=n; az/=n;
  const t = degToRad(degrees);
  const c = Math.cos(t), s = Math.sin(t), C = 1-c;
  // row-major 3x3
  return [
    c + ax*ax*C,     ax*ay*C - az*s, ax*az*C + ay*s,
    ay*ax*C + az*s,  c + ay*ay*C,    ay*az*C - ax*s,
    az*ax*C - ay*s,  az*ay*C + ax*s, c + az*az*C,
  ];
}
function rotEulerXYZ([dx,dy,dz]) {
  // R = Rz * Ry * Rx (same as kinematics.py)
  const rx = rotAboutAxis([1,0,0], dx);
  const ry = rotAboutAxis([0,1,0], dy);
  const rz = rotAboutAxis([0,0,1], dz);
  return mat3Mul(rz, mat3Mul(ry, rx));
}
function mat3Mul(a,b){
  const o = new Array(9).fill(0);
  for(let r=0;r<3;r++) for(let c=0;c<3;c++) for(let k=0;k<3;k++) o[r*3+c]+=a[r*3+k]*b[k*3+c];
  return o;
}
function mat3Vec(m,v){
  return [m[0]*v[0]+m[1]*v[1]+m[2]*v[2], m[3]*v[0]+m[4]*v[1]+m[5]*v[2], m[6]*v[0]+m[7]*v[1]+m[8]*v[2]];
}
function mat4Identity(){ return [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]; }
function mat4Mul(a,b){ // column-major
  const o = new Array(16).fill(0);
  for(let c=0;c<4;c++) for(let r=0;r<4;r++) for(let k=0;k<4;k++) o[c*4+r]+=a[k*4+r]*b[c*4+k];
  return o;
}
function mat4FromRotAboutPoint(R3, centre){
  const [cx,cy,cz]=centre;
  const rc = mat3Vec(R3,[cx,cy,cz]);
  // column-major 4x4
  return [
    R3[0],R3[3],R3[6],0,
    R3[1],R3[4],R3[7],0,
    R3[2],R3[5],R3[8],0,
    cx-rc[0], cy-rc[1], cz-rc[2], 1,
  ];
}
function mat4FromArray12(rowMajor12){
  // row-major 3x4 -> column-major 4x4
  const m = rowMajor12;
  return [
    m[0],m[4],m[8],0,
    m[1],m[5],m[9],0,
    m[2],m[6],m[10],0,
    m[3],m[7],m[11],1,
  ];
}
function transformPointMat4(m,p){ // m column-major
  return {
    x:m[0]*p.x+m[4]*p.y+m[8]*p.z+m[12],
    y:m[1]*p.x+m[5]*p.y+m[9]*p.z+m[13],
    z:m[2]*p.x+m[6]*p.y+m[10]*p.z+m[14],
  };
}

export class PosePhysics {
  constructor() {
    this.kin = null;           // kinematics response for one object
    this.values = {};          // joint_id -> number | [x,y,z]
    this.gravityEnabled = true;
    this.deskPlaneZmm = 0;     // desk at z=0 in sheet/model space
    this.drag = null;          // { partId, localPointMm, targetSheetMm, chainJointIds }
    this._restValues = {};
  }

  loadKinematics(kinObject) {
    this.kin = kinObject;
    // seed defaults
    const vals = {};
    for (const g of (kinObject.groups || [])) {
      for (const t of (g.tree || [])) {
        if (t.state !== "driven") continue;
        if (t.kind === "spherical") vals[t.joint_id] = [0,0,0];
        else vals[t.joint_id] = 0;
      }
    }
    // keep existing values where possible
    this.values = { ...vals, ...this.values };
    this._restValues = { ...vals };
  }

  setValues(values) {
    this.values = { ...this.values, ...(values || {}) };
  }

  getValues() {
    return JSON.parse(JSON.stringify(this.values));
  }

  clear() {
    const vals = {};
    for (const g of ((this.kin && this.kin.groups) || [])) {
      for (const t of (g.tree || [])) {
        if (t.state !== "driven") continue;
        vals[t.joint_id] = t.kind === "spherical" ? [0,0,0] : 0;
      }
    }
    this.values = vals;
  }

  jointLimit(joint) {
    if (joint.limit && joint.limit.length === 2) return { lo: joint.limit[0], hi: joint.limit[1] };
    return { lo: -180, hi: 180 };
  }

  clampValues() {
    if (!this.kin) return;
    for (const g of (this.kin.groups || [])) {
      for (const t of (g.tree || [])) {
        if (t.state !== "driven") continue;
        const lim = this.jointLimit(t);
        const v = this.values[t.joint_id];
        if (t.kind === "spherical") {
          const a = Array.isArray(v) ? v : [0,0,0];
          this.values[t.joint_id] = [clamp(+a[0]||0,lim.lo,lim.hi), clamp(+a[1]||0,lim.lo,lim.hi), clamp(+a[2]||0,lim.lo,lim.hi)];
        } else {
          this.values[t.joint_id] = clamp(+v||0, lim.lo, lim.hi);
        }
      }
    }
  }

  // Local evaluation of kinematics (mirrors kinematics.py pose()).
  evalMatrices() {
    const out = {}; // part_id -> column-major 4x4
    if (!this.kin) return out;
    for (const g of (this.kin.groups || [])) {
      out[g.root] = mat4Identity();
      for (const t of (g.tree || [])) {
        let J = mat4Identity();
        if (t.state === "driven") {
          const v = this.values[t.joint_id];
          const centre = t.centre || [0,0,0];
          if (t.kind === "revolute" && t.axis) {
            const ang = clamp(Number(Array.isArray(v)?v[0]:v) || 0, -360, 360);
            J = mat4FromRotAboutPoint(rotAboutAxis(t.axis, ang), centre);
          } else if (t.kind === "spherical") {
            const a = Array.isArray(v) ? v : [0,0,0];
            const angs = [clamp(+a[0]||0,-360,360), clamp(+a[1]||0,-360,360), clamp(+a[2]||0,-360,360)];
            J = mat4FromRotAboutPoint(rotEulerXYZ(angs), centre);
          }
        }
        const parent = out[t.parent] || mat4Identity();
        out[t.child] = mat4Mul(parent, J);
      }
    }
    return out;
  }

  // Find kinematic chain from root to a part (list of joint tree entries).
  chainToPart(partId) {
    if (!this.kin) return [];
    for (const g of (this.kin.groups || [])) {
      // BFS/parent map
      const parent = new Map(); // part -> tree entry
      for (const t of (g.tree || [])) parent.set(t.child, t);
      if (partId === g.root) return [];
      if (!parent.has(partId)) continue;
      const chain = [];
      let cur = partId;
      while (parent.has(cur)) {
        const t = parent.get(cur);
        chain.push(t);
        cur = t.parent;
      }
      chain.reverse();
      return chain;
    }
    return [];
  }

  /**
   * Drag a part toward target point in model/sheet mm coordinates.
   * grabbedLocalPointMm: point on the part in its rest/local model coords (mm).
   * targetMm: desired point in model coords (mm).
   */
  dragPartToward(partId, grabbedLocalPointMm, targetMm, iterations = 8) {
    const chain = this.chainToPart(partId).filter(t => t.state === "driven");
    if (!chain.length) return;
    // CCD: iterate from leaf to root
    for (let it=0; it<iterations; it++) {
      for (let i = chain.length - 1; i >= 0; i--) {
        const t = chain[i];
        const lim = this.jointLimit(t);
        const mats = this.evalMatrices();
        const partMat = mats[partId] || mat4Identity();
        const current = transformPointMat4(partMat, {x:grabbedLocalPointMm[0], y:grabbedLocalPointMm[1], z:grabbedLocalPointMm[2]});
        const err = Math.hypot(targetMm.x-current.x, targetMm.y-current.y, targetMm.z-current.z);
        if (err < 0.5) continue; // 0.5mm good enough

        if (t.kind === "revolute" && t.axis) {
          this._solveRevoluteStep(t, partId, grabbedLocalPointMm, targetMm, lim);
        } else if (t.kind === "spherical") {
          this._solveSphericalStep(t, partId, grabbedLocalPointMm, targetMm, lim);
        }
      }
    }
    this.clampValues();
  }

  _solveRevoluteStep(t, partId, localPoint, targetMm, lim) {
    const jid = t.joint_id;
    const curVal = Number(this.values[jid]) || 0;
    // numerical gradient / small angle steps
    let best = curVal;
    let bestErr = this._errForValue(t, jid, curVal, partId, localPoint, targetMm);
    const step = 2.0; // degrees
    for (const delta of [-step, step, -step*4, step*4, -step*0.25, step*0.25]) {
      const v = clamp(curVal + delta, lim.lo, lim.hi);
      const e = this._errForValue(t, jid, v, partId, localPoint, targetMm);
      if (e < bestErr) { bestErr = e; best = v; }
    }
    // small line search
    if (best !== curVal) {
      const dir = best - curVal;
      for (const mul of [0.5, 1, 2, 4]) {
        const v = clamp(curVal + dir*mul, lim.lo, lim.hi);
        const e = this._errForValue(t, jid, v, partId, localPoint, targetMm);
        if (e < bestErr) { bestErr = e; best = v; }
      }
    }
    this.values[jid] = best;
  }

  _solveSphericalStep(t, partId, localPoint, targetMm, lim) {
    const jid = t.joint_id;
    const cur = Array.isArray(this.values[jid]) ? [...this.values[jid]] : [0,0,0];
    const step = 2.0;
    for (let axis=0; axis<3; axis++) {
      let best = cur[axis];
      let bestErr = this._errForSpherical(t, jid, cur, axis, cur[axis], partId, localPoint, targetMm);
      for (const delta of [-step*4,-step,-step*0.25,step*0.25,step,step*4]) {
        const v = clamp(cur[axis] + delta, lim.lo, lim.hi);
        const e = this._errForSpherical(t, jid, cur, axis, v, partId, localPoint, targetMm);
        if (e < bestErr) { bestErr = e; best = v; }
      }
      cur[axis] = best;
      this.values[jid] = [...cur];
    }
  }

  _errForValue(t, jid, v, partId, localPoint, targetMm) {
    const old = this.values[jid];
    this.values[jid] = v;
    const mats = this.evalMatrices();
    this.values[jid] = old;
    const p = transformPointMat4(mats[partId] || mat4Identity(), {x:localPoint[0],y:localPoint[1],z:localPoint[2]});
    return Math.hypot(targetMm.x-p.x, targetMm.y-p.y, targetMm.z-p.z);
  }
  _errForSpherical(t, jid, cur, axis, v, partId, localPoint, targetMm) {
    const old = Array.isArray(this.values[jid]) ? [...this.values[jid]] : [0,0,0];
    const next = [...cur]; next[axis] = v;
    this.values[jid] = next;
    const mats = this.evalMatrices();
    this.values[jid] = old;
    const p = transformPointMat4(mats[partId] || mat4Identity(), {x:localPoint[0],y:localPoint[1],z:localPoint[2]});
    return Math.hypot(targetMm.x-p.x, targetMm.y-p.y, targetMm.z-p.z);
  }

  /**
   * Simple gravity settle: when not grabbed, nudge joints slightly toward rest/bias.
   * This gives a "physical" feel without full simulation.
   */
  settle(dtSec = 1/60) {
    if (!this.gravityEnabled || !this.kin) return;
    const rate = 1.5 * dtSec; // degrees per frame factor
    for (const g of (this.kin.groups || [])) {
      for (const t of (g.tree || [])) {
        if (t.state !== "driven") continue;
        const lim = this.jointLimit(t);
        // bias: gently sag toward middle/lower range to simulate weight
        const bias = lim.lo * 0.1; // slight sag
        const jid = t.joint_id;
        if (t.kind === "spherical") {
          const a = Array.isArray(this.values[jid]) ? [...this.values[jid]] : [0,0,0];
          for (let k=0;k<3;k++) a[k] = a[k] + (bias - a[k]) * rate * 0.2;
          this.values[jid] = a;
        } else {
          const v = Number(this.values[jid]) || 0;
          this.values[jid] = v + (bias - v) * rate * 0.2;
        }
      }
    }
    this.clampValues();
  }
}
