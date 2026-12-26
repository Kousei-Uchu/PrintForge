// xr_markers.js - A4 sheet definition, anchor math, and marker metadata.
// No external deps. Units: millimetres for sheet coordinates, metres for WebXR world.

export const A4 = {
  widthMm: 210,
  heightMm: 297,
  // Marker centres in sheet coordinates (mm), origin at sheet top-left, +X right, +Y down.
  // Marker outer size 40mm (6 modules). IDs match printed sheet.
  markers: [
    { id: 0, cx: 30,  cy: 30,  sizeMm: 40 },  // TL = origin marker
    { id: 1, cx: 180, cy: 30,  sizeMm: 40 },  // TR
    { id: 2, cx: 180, cy: 267, sizeMm: 40 },  // BR
    { id: 3, cx: 30,  cy: 267, sizeMm: 40 },  // BL
  ],
  // The red crosshair on the sheet is at ID 0 centre.
  originMarkerId: 0,
  calibrationBarMm: 100,
};

// ArUco 4x4_50 patterns for IDs 0-3 (6x6 including border). Used for metadata / future CV.
export const ARUCO_4X4_50 = {
  0: ["000000","010110","001010","000110","000100","000000"],
  1: ["000000","000000","011110","010010","010100","000000"],
  2: ["000000","000110","000110","000100","011010","000000"],
  3: ["000000","010010","010010","001000","001100","000000"],
};

export function mmToM(mm) { return mm / 1000; }
export function mToMm(m) { return m * 1000; }

export function vec3(x=0,y=0,z=0){ return {x,y,z}; }
export function add(a,b){ return {x:a.x+b.x,y:a.y+b.y,z:a.z+b.z}; }
export function sub(a,b){ return {x:a.x-b.x,y:a.y-b.y,z:a.z-b.z}; }
export function scale(v,s){ return {x:v.x*s,y:v.y*s,z:v.z*s}; }
export function dot(a,b){ return a.x*b.x+a.y*b.y+a.z*b.z; }
export function cross(a,b){ return {x:a.y*b.z-a.z*b.y,y:a.z*b.x-a.x*b.z,z:a.x*b.y-a.y*b.x}; }
export function len(v){ return Math.hypot(v.x,v.y,v.z); }
export function norm(v){ const l=len(v)||1; return {x:v.x/l,y:v.y/l,z:v.z/l}; }
export function lerp(a,b,t){ return {x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t,z:a.z+(b.z-a.z)*t}; }

export function mat4Identity(){
  return [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1];
}
export function mat4FromPosQuat(p, q){
  const x=q.x,y=q.y,z=q.z,w=q.w;
  const x2=x+x,y2=y+y,z2=z+z;
  const xx=x*x2,xy=x*y2,xz=x*z2,yy=y*y2,yz=y*z2,zz=z*z2,wx=w*x2,wy=w*y2,wz=w*z2;
  // column-major
  return [
    1-(yy+zz), xy+wz,     xz-wy,     0,
    xy-wz,     1-(xx+zz), yz+wx,     0,
    xz+wy,     yz-wx,     1-(xx+yy), 0,
    p.x,       p.y,       p.z,       1,
  ];
}
export function mat4Multiply(a,b){ // column-major
  const out = new Array(16).fill(0);
  for(let c=0;c<4;c++) for(let r=0;r<4;r++) for(let k=0;k<4;k++) out[c*4+r]+=a[k*4+r]*b[c*4+k];
  return out;
}
export function mat4Translate(m, v){
  const t = mat4Identity(); t[12]=v.x; t[13]=v.y; t[14]=v.z; return mat4Multiply(m,t);
}
export function mat4Scale(m, s){
  const t = mat4Identity(); t[0]=s.x; t[5]=s.y; t[10]=s.z; return mat4Multiply(m,t);
}
export function mat4Invert(m){
  // general 4x4 inverse (column-major)
  const a=m, inv=new Array(16);
  inv[0]=a[5]*a[10]*a[15]-a[5]*a[11]*a[14]-a[9]*a[6]*a[15]+a[9]*a[7]*a[14]+a[13]*a[6]*a[11]-a[13]*a[7]*a[10];
  inv[4]=-a[4]*a[10]*a[15]+a[4]*a[11]*a[14]+a[8]*a[6]*a[15]-a[8]*a[7]*a[14]-a[12]*a[6]*a[11]+a[12]*a[7]*a[10];
  inv[8]=a[4]*a[9]*a[15]-a[4]*a[11]*a[13]-a[8]*a[5]*a[15]+a[8]*a[7]*a[13]+a[12]*a[5]*a[11]-a[12]*a[7]*a[9];
  inv[12]=-a[4]*a[9]*a[14]+a[4]*a[10]*a[13]+a[8]*a[5]*a[14]-a[8]*a[6]*a[13]-a[12]*a[5]*a[10]+a[12]*a[6]*a[9];
  inv[1]=-a[1]*a[10]*a[15]+a[1]*a[11]*a[14]+a[9]*a[2]*a[15]-a[9]*a[3]*a[14]-a[13]*a[2]*a[11]+a[13]*a[3]*a[10];
  inv[5]=a[0]*a[10]*a[15]-a[0]*a[11]*a[14]-a[8]*a[2]*a[15]+a[8]*a[3]*a[14]+a[12]*a[2]*a[11]-a[12]*a[3]*a[10];
  inv[9]=-a[0]*a[9]*a[15]+a[0]*a[11]*a[13]+a[8]*a[1]*a[15]-a[8]*a[3]*a[13]-a[12]*a[1]*a[11]+a[12]*a[3]*a[9];
  inv[13]=a[0]*a[9]*a[14]-a[0]*a[10]*a[13]-a[8]*a[1]*a[14]+a[8]*a[2]*a[13]+a[12]*a[1]*a[10]-a[12]*a[2]*a[9];
  inv[2]=a[1]*a[6]*a[15]-a[1]*a[7]*a[14]-a[5]*a[2]*a[15]+a[5]*a[3]*a[14]+a[13]*a[2]*a[7]-a[13]*a[3]*a[6];
  inv[6]=-a[0]*a[6]*a[15]+a[0]*a[7]*a[14]+a[4]*a[2]*a[15]-a[4]*a[3]*a[14]-a[12]*a[2]*a[7]+a[12]*a[3]*a[6];
  inv[10]=a[0]*a[5]*a[15]-a[0]*a[7]*a[13]-a[4]*a[1]*a[15]+a[4]*a[3]*a[13]+a[12]*a[1]*a[7]-a[12]*a[3]*a[5];
  inv[14]=-a[0]*a[5]*a[14]+a[0]*a[6]*a[13]+a[4]*a[1]*a[14]-a[4]*a[2]*a[13]-a[12]*a[1]*a[6]+a[12]*a[2]*a[5];
  inv[3]=-a[1]*a[6]*a[11]+a[1]*a[7]*a[10]+a[5]*a[2]*a[11]-a[5]*a[3]*a[10]-a[9]*a[2]*a[7]+a[9]*a[3]*a[6];
  inv[7]=a[0]*a[6]*a[11]-a[0]*a[7]*a[10]-a[4]*a[2]*a[11]+a[4]*a[3]*a[10]+a[8]*a[2]*a[7]-a[8]*a[3]*a[6];
  inv[11]=-a[0]*a[5]*a[11]+a[0]*a[7]*a[9]+a[4]*a[1]*a[11]-a[4]*a[3]*a[9]-a[8]*a[1]*a[7]+a[8]*a[3]*a[5];
  inv[15]=a[0]*a[5]*a[10]-a[0]*a[6]*a[9]-a[4]*a[1]*a[10]+a[4]*a[2]*a[9]+a[8]*a[1]*a[6]-a[8]*a[2]*a[5];
  let det=a[0]*inv[0]+a[1]*inv[4]+a[2]*inv[8]+a[3]*inv[12];
  if (Math.abs(det) < 1e-12) return mat4Identity();
  det = 1/det;
  for(let i=0;i<16;i++) inv[i]*=det;
  return inv;
}
export function transformPoint(m, p){
  const x=p.x,y=p.y,z=p.z;
  return {
    x: m[0]*x+m[4]*y+m[8]*z+m[12],
    y: m[1]*x+m[5]*y+m[9]*z+m[13],
    z: m[2]*x+m[6]*y+m[10]*z+m[14],
  };
}

/**
 * Build an anchor transform from two points the user placed in XR world space:
 *  - p0: where sheet origin (marker ID0 centre, red crosshair) is
 *  - pX: a point along the sheet +X direction (to the right, along top edge)
 * The sheet lies on the desk plane; Y is derived as the sheet "down" direction on the desk.
 * Scale is 1:1 (mm units mapped to metres).
 */
export function anchorFromTwoPoints(p0World, pXWorld, deskUpWorld = {x:0,y:1,z:0}) {
  const xDir = norm(sub(pXWorld, p0World));
  // yDir is on the desk plane, perpendicular to xDir, pointing "down the sheet" (away from user/top edge).
  // We want sheet +Y to go "into" the desk surface direction from top edge; on desk this is xDir cross up.
  let yDir = norm(cross(deskUpWorld, xDir));
  // ensure yDir points generally away from viewer by keeping it consistent; caller can flip.
  const zDir = norm(cross(xDir, yDir)); // should align with deskUp
  // Re-orthogonalize
  const yDir2 = norm(cross(zDir, xDir));

  // Column-major basis: columns are x,y,z axes in world, translation is p0.
  // Sheet coordinates are in mm; world in metres. So we scale mm->m.
  const s = mmToM(1); // 1mm = 0.001m
  return [
    xDir.x*s,  xDir.y*s,  xDir.z*s,  0,
    yDir2.x*s, yDir2.y*s, yDir2.z*s, 0,
    zDir.x*s,  zDir.y*s,  zDir.z*s,  0,
    p0World.x, p0World.y, p0World.z, 1,
  ];
}

/**
 * Default anchor: place sheet on floor plane in front of viewer.
 * viewerPose: XR viewer pose with transform position/orientation.
 */
export function defaultAnchorFromViewer(viewerTransform) {
  const p = viewerTransform.position;
  const q = viewerTransform.orientation;
  // forward vector from quaternion (WebXR: -Z is forward in local space)
  const forward = {
    x: -(1 - 2*(q.y*q.y + q.z*q.z))?0:0, // placeholder
  };
  // Proper forward (-Z) rotated by quaternion
  const fx = -2*(q.x*q.z + q.w*q.y);
  const fy = -2*(q.y*q.z - q.w*q.x);
  const fz = -(1 - 2*(q.x*q.x + q.y*q.y));
  // project forward onto horizontal plane
  const f = norm({x:fx, y:0, z:fz});
  // Place floating 0.5m in front of viewer, 0.25m below eye height (visible without looking at floor)
  const eyeY = p.y || 1.5;
  const p0 = { x: p.x + f.x * 0.5 - (-f.z) * 0.105, y: Math.max(0.2, eyeY - 0.25), z: p.z + f.z * 0.5 - f.x * 0.105 };
  const pX = { x: p0.x + (-f.z) * 0.210, y: p0.y, z: p0.z + f.x * 0.210 };
  return { anchor: anchorFromTwoPoints(p0, pX, {x:0,y:1,z:0}), p0, pX };
}

/**
 * Compute model placement on the sheet. 
 * modelBoundsMm: {min:[x,y,z], max:[x,y,z]} in model mm coords.
 * Returns a model-to-sheet transform (mm space) that puts the model on the sheet centre,
 * sitting on Z=0 (desk), centred in X/Y.
 */
export function modelOnSheetTransform(modelBoundsMm, marginMm = 20) {
  const min = modelBoundsMm.min, max = modelBoundsMm.max;
  const cx = (min[0]+max[0])/2;
  const cy = (min[1]+max[1])/2;
  const cz = min[2]; // sit on desk
  // place at sheet centre
  const tx = A4.widthMm/2 - cx;
  const ty = A4.heightMm/2 - cy;
  const tz = 0 - cz;
  return [
    1,0,0,0,
    0,1,0,0,
    0,0,1,0,
    tx,ty,tz,1
  ];
}

export function formatMm(mm) {
  if (!isFinite(mm)) return "-";
  if (Math.abs(mm) >= 1000) return (mm/1000).toFixed(2) + " m";
  if (Math.abs(mm) >= 10) return mm.toFixed(1) + " mm";
  return mm.toFixed(2) + " mm";
}
