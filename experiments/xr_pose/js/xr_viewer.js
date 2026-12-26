// xr_viewer.js - minimal WebGL2 renderer for WebXR (FMSH meshes + posed parts + A4 sheet).

import { A4, mmToM, transformPoint } from "./xr_markers.js";

const VS = `#version 300 es
precision highp float;
layout(location=0) in vec3 aPos;
layout(location=1) in float aFil;
uniform mat4 uProj;
uniform mat4 uView;
uniform mat4 uModel;   // world/model transform (column-major)
uniform mat4 uPart;    // part pose matrix (column-major, model mm space)
uniform float uScale;  // mm -> world (usually 0.001)
out vec3 vWorld;
out float vFil;
void main(){
  vec4 pmm = uPart * vec4(aPos, 1.0);
  vec4 world = uModel * vec4(pmm.xyz * uScale, 1.0);
  vWorld = world.xyz;
  vFil = aFil;
  gl_Position = uProj * uView * world;
}`;

const FS = `#version 300 es
precision highp float;
in vec3 vWorld;
in float vFil;
uniform vec3 uPal[17];
uniform vec3 uDef;
uniform vec3 uTint;
uniform float uTintMix;
uniform float uAlpha;
out vec4 o;
void main(){
  int f = int(vFil + 0.5);
  vec3 base = (f==0 || f>16) ? uDef : uPal[f];
  // DEBUG: unlit solid so visibility is not lighting-dependent
  vec3 c = base;
  c = mix(c, uTint, uTintMix);
  o = vec4(clamp(c,0.0,1.0), uAlpha);
}`;

const FLAT_VS = `#version 300 es
precision highp float;
layout(location=0) in vec3 aPos;
uniform mat4 uProj; uniform mat4 uView; uniform mat4 uModel;
void main(){ gl_Position = uProj * uView * uModel * vec4(aPos,1.0); }`;
const FLAT_FS = `#version 300 es
precision highp float;
uniform vec4 uColor;
out vec4 o;
void main(){ o = uColor; }`;

function hexToRgb(hex){
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex||""));
  if(!m) return null;
  const h=m[1];
  return [parseInt(h.slice(0,2),16)/255, parseInt(h.slice(2,4),16)/255, parseInt(h.slice(4,6),16)/255];
}
const GREY=[0.72,0.72,0.74];

function compile(gl, type, src){
  const s=gl.createShader(type); gl.shaderSource(s,src); gl.compileShader(s);
  if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)||"shader compile failed");
  return s;
}
function program(gl, vs, fs){
  const p=gl.createProgram(); gl.attachShader(p,compile(gl,gl.VERTEX_SHADER,vs)); gl.attachShader(p,compile(gl,gl.FRAGMENT_SHADER,fs));
  gl.bindAttribLocation(p,0,"aPos"); gl.bindAttribLocation(p,1,"aFil"); gl.linkProgram(p);
  if(!gl.getProgramParameter(p,gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p)||"link failed");
  return p;
}
function flatProgram(gl){
  const p=gl.createProgram(); gl.attachShader(p,compile(gl,gl.VERTEX_SHADER,FLAT_VS)); gl.attachShader(p,compile(gl,gl.FRAGMENT_SHADER,FLAT_FS));
  gl.bindAttribLocation(p,0,"aPos"); gl.linkProgram(p);
  if(!gl.getProgramParameter(p,gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p)||"link failed");
  return p;
}

function makeVao(gl, positions, colors=null){
  const vao=gl.createVertexArray(); gl.bindVertexArray(vao);
  const pb=gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER,pb); gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(positions),gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0,3,gl.FLOAT,false,0,0);
  if(colors){
    const cb=gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER,cb); gl.bufferData(gl.ARRAY_BUFFER,new Uint8Array(colors),gl.STATIC_DRAW);
    gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1,1,gl.UNSIGNED_BYTE,false,0,0);
  } else {
    gl.disableVertexAttribArray(1); gl.vertexAttrib1f(1,0);
  }
  gl.bindVertexArray(null);
  return {vao, count: positions.length/3};
}

export class XRViewer {
  constructor(gl){
    this.gl=gl;
    this.prog=program(gl,VS,FS);
    this.u={};
    for(const n of ["uProj","uView","uModel","uPart","uScale","uPal","uDef","uTint","uTintMix","uAlpha"]) this.u[n]=gl.getUniformLocation(this.prog,n);
    this.flatProg=flatProgram(gl);
    this.fu={};
    for(const n of ["uProj","uView","uModel","uColor"]) this.fu[n]=gl.getUniformLocation(this.flatProg,n);

    this.meshes = new Map(); // object_id -> {vao,tris,parts,lo,hi}
    this.scene = null;
    this.instances = [];
    this.plate = null;
    this.repOf = new Map();
    this.defFil = new Map();
    this.palette = []; // index -> [r,g,b]
    this.colours = new Map(); // object_id -> hex
    this.poseMatrices = new Map(); // part_id -> column-major 4x4
    this.assembly = new Map(); // object_id -> 12-array row-major
    this.boundsMm = {min:[0,0,0], max:[1,1,1]};
    this.modelToSheetMm = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]; // column-major 4x4 in mm space
    this.anchorWorld = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]; // sheet-mm -> world (includes mmToM scale)
    this.showSheet = true;
    this.showBounds = true;
    this.handPoints = []; // [{pos:[x,y,z], color:[r,g,b,a], size}]

    this._buildSheet();
  }

  _buildSheet(){
    const gl=this.gl;
    // A4 outline + grid lines in sheet mm coords (z=0)
    const lines=[];
    const W=A4.widthMm, H=A4.heightMm;
    const rect=(x0,y0,x1,y1,z=0)=>{ lines.push(x0,y0,z,x1,y0,z, x1,y0,z,x1,y1,z, x1,y1,z,x0,y1,z, x0,y1,z,x0,y0,z); };
    rect(0,0,W,H,0);
    // 50mm grid
    for(let x=50;x<W;x+=50) lines.push(x,0,0,x,H,0);
    for(let y=50;y<H;y+=50) lines.push(0,y,0,W,y,0);
    // origin crosshair at (30,30)
    lines.push(20,30,0,40,30,0, 30,20,0,30,40,0);
    // 100mm bar at y=240
    rect(55,239,155,247,0);
    // marker outlines
    for(const mk of A4.markers){
      const s=mk.sizeMm/2; rect(mk.cx-s, mk.cy-s, mk.cx+s, mk.cy+s, 0.2);
    }
    this.sheetVao=makeVao(gl, lines);

    // small axes (X red, Y green, Z blue) at origin, 60mm
    this.axisX = makeVao(gl,[30,30,0, 90,30,0]);
    this.axisY = makeVao(gl,[30,30,0, 30,90,0]);
    this.axisZ = makeVao(gl,[30,30,0, 30,30,60]);
  }

  _buildBounds(){
    const gl=this.gl;
    const [x0,y0,z0]=this.boundsMm.min, [x1,y1,z1]=this.boundsMm.max;
    const e=[
      x0,y0,z0, x1,y0,z0,  x1,y0,z0, x1,y1,z0,  x1,y1,z0, x0,y1,z0,  x0,y1,z0, x0,y0,z0,
      x0,y0,z1, x1,y0,z1,  x1,y0,z1, x1,y1,z1,  x1,y1,z1, x0,y1,z1,  x0,y1,z1, x0,y0,z1,
      x0,y0,z0, x0,y0,z1,  x1,y0,z0, x1,y0,z1,  x1,y1,z0, x1,y1,z1,  x0,y1,z0, x0,y1,z1,
    ];
    this.boundsVao = makeVao(gl,e);
  }

  setScene(scene){
    this.scene=scene;
    this.instances=scene.instances||[];
    this.plate = scene.plates && scene.plates.length ? scene.plates[0] : null;
    this.repOf.clear(); this.defFil.clear();
    const groups = (scene.grouping && scene.grouping.groups) || [];
    for(const o of (scene.objects||[])){
      const g = groups.find(x=>x.object_ids.includes(o.object_id));
      this.repOf.set(o.object_id, g ? g.object_ids[0] : o.object_id);
      this.defFil.set(o.object_id, o.default_filament || 1);
    }
  }

  setPlate(plate){ this.plate = plate; this._recomputeBounds(); }
  setPalette(map){
    this.palette = [];
    for(const [n,hex] of Object.entries(map||{})){ const rgb=hexToRgb(hex); if(rgb) this.palette[Number(n)] = rgb; }
  }
  setColours(map){ this.colours = new Map(map); }
  setPoseMatrices(map){ this.poseMatrices = new Map(map); } // part_id -> column-major 4x4
  setAssembly(objectId, matrix12rowMajor){
    if(matrix12rowMajor) this.assembly.set(objectId, matrix12rowMajor);
    else this.assembly.delete(objectId);
  }

  parseFMSH(arrayBuffer){
    const gl=this.gl;
    const dv=new DataView(arrayBuffer);
    const magic = String.fromCharCode(dv.getUint8(0),dv.getUint8(1),dv.getUint8(2),dv.getUint8(3));
    if(magic!=="FMSH") throw new Error("Not an FMSH mesh bundle");
    const hl=dv.getUint32(4,true);
    const head=JSON.parse(new TextDecoder().decode(new Uint8Array(arrayBuffer,8,hl)));
    const base=8+hl;
    for(const m of (head.meshes||[])){
      const pos = new Float32Array(arrayBuffer, base + m.pos, m.tris * 9);
      const col = new Uint8Array(arrayBuffer, base + m.col, m.tris);
      // expand per-triangle filament id to per-vertex attribute
      const vc = new Uint8Array(m.tris * 3);
      for(let i=0;i<m.tris;i++){ vc[i*3]=vc[i*3+1]=vc[i*3+2]=col[i]; }
      let lo=[Infinity,Infinity,Infinity], hi=[-Infinity,-Infinity,-Infinity];
      for(let i=0;i<pos.length;i+=3){ for(let k=0;k<3;k++){ const v=pos[i+k]; if(v<lo[k])lo[k]=v; if(v>hi[k])hi[k]=v; } }
      const vao=gl.createVertexArray(); gl.bindVertexArray(vao);
      const pb=gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER,pb); gl.bufferData(gl.ARRAY_BUFFER,pos,gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0,3,gl.FLOAT,false,0,0);
      const cb=gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER,cb); gl.bufferData(gl.ARRAY_BUFFER,vc,gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1,1,gl.UNSIGNED_BYTE,false,0,0);
      gl.bindVertexArray(null);
      this.meshes.set(m.object_id, {vao, tris:m.tris, parts:m.parts||[], lo, hi});
    }
    this._recomputeBounds();
  }

  _recomputeBounds(){
    let lo=[Infinity,Infinity,Infinity], hi=[-Infinity,-Infinity,-Infinity];
    let any=false;
    for(const inst of this.instances){
      if(this.plate!==null && inst.plate!==this.plate) continue;
      const mesh=this.meshes.get(this.repOf.get(inst.object_id));
      if(!mesh) continue;
      any=true;
      const m=inst.matrix; // row-major 3x4
      for(let c=0;c<8;c++){
        const x=c&1?mesh.hi[0]:mesh.lo[0], y=c&2?mesh.hi[1]:mesh.lo[1], z=c&4?mesh.hi[2]:mesh.lo[2];
        const X=m[0]*x+m[1]*y+m[2]*z+m[3], Y=m[4]*x+m[5]*y+m[6]*z+m[7], Z=m[8]*x+m[9]*y+m[10]*z+m[11];
        if(X<lo[0])lo[0]=X; if(Y<lo[1])lo[1]=Y; if(Z<lo[2])lo[2]=Z;
        if(X>hi[0])hi[0]=X; if(Y>hi[1])hi[1]=Y; if(Z>hi[2])hi[2]=Z;
      }
    }
    if(!any){ lo=[0,0,0]; hi=[100,100,50]; }
    this.boundsMm={min:lo,max:hi};
    this._buildBounds();
  }

  modelSizeMm(){
    const a=this.boundsMm.min,b=this.boundsMm.max;
    return [b[0]-a[0], b[1]-a[1], b[2]-a[2]];
  }

  // Convert a row-major 3x4 matrix to column-major 4x4
  _mat4FromRowMajor12(m){
    return [
      m[0],m[4],m[8],0,
      m[1],m[5],m[9],0,
      m[2],m[6],m[10],0,
      m[3],m[7],m[11],1,
    ];
  }

  _mul4(a,b){ // column-major
    const o=new Array(16).fill(0);
    for(let c=0;c<4;c++) for(let r=0;r<4;r++) for(let k=0;k<4;k++) o[c*4+r]+=a[k*4+r]*b[c*4+k];
    return o;
  }

  _instMatrix(inst){
    // assembly override (for between-objects) then normal instance matrix
    const asm = this.assembly.get(inst.object_id);
    const base = asm ? asm : inst.matrix; // row-major 3x4
    return this._mat4FromRowMajor12(base);
  }

  render(view, viewport){
    const gl=this.gl;
    gl.viewport(viewport.x, viewport.y, viewport.width, viewport.height);
    gl.enable(gl.DEPTH_TEST);
    // WebXR provides projectionMatrix and transform.inverse.matrix
    const proj = view.projectionMatrix;
    const viewMat = view.transform.inverse.matrix;

    // Draw sheet & guides
    if(this.showSheet) this._drawSheet(proj, viewMat);

    // Draw model meshes
    gl.useProgram(this.prog);
    gl.uniformMatrix4fv(this.u.uProj,false,proj);
    gl.uniformMatrix4fv(this.u.uView,false,viewMat);
    gl.uniform1f(this.u.uScale, 1.0); // anchorWorld already maps mm -> world metres
    gl.uniform1f(this.u.uAlpha, 1.0);
    gl.uniform3f(this.u.uTint, 1,1,1); gl.uniform1f(this.u.uTintMix, 0.0);

    // palette
    const pal = new Float32Array(17*3);
    for(let n=0;n<=16;n++){ const c=this.palette[n]||GREY; pal[n*3]=c[0]; pal[n*3+1]=c[1]; pal[n*3+2]=c[2]; }
    gl.uniform3fv(this.u.uPal, pal);

    const anchor = this.anchorWorld;
    const sheetModel = this.modelToSheetMm;

    for(const inst of this.instances){
      if(this.plate!==null && inst.plate!==this.plate) continue;
      const mesh = this.meshes.get(this.repOf.get(inst.object_id));
      if(!mesh) continue;
      const def = hexToRgb(this.colours.get(inst.object_id)) || this.palette[this.defFil.get(inst.object_id)] || GREY;
      gl.uniform3fv(this.u.uDef, def);

      gl.bindVertexArray(mesh.vao);
      const instMat = this._instMatrix(inst); // mm space
      const baseModel = this._mul4(anchor, this._mul4(sheetModel, instMat));

      if(mesh.parts && mesh.parts.length && this.poseMatrices.size > 0){
        // per-part pose
        for(const p of mesh.parts){
          const partMat = this.poseMatrices.get(p.part_id) || [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];
          gl.uniformMatrix4fv(this.u.uModel,false, baseModel);
          gl.uniformMatrix4fv(this.u.uPart,false, partMat);
          gl.drawArrays(gl.TRIANGLES, p.start*3, p.count*3);
        }
      } else {
        gl.uniformMatrix4fv(this.u.uModel,false, baseModel);
        gl.uniformMatrix4fv(this.u.uPart,false,[1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]);
        gl.drawArrays(gl.TRIANGLES, 0, mesh.tris*3);
      }
    }
    gl.bindVertexArray(null);

    // bounds
    if(this.showBounds && this.boundsVao){
      this._drawLines(proj, viewMat, this.boundsVao, this._mul4(anchor,this.modelToSheetMm), [0.0,0.8,1.0,0.7]);
    }

    // DEBUG: big marker at anchor origin so we can see where it is
    try {
      const o = this._mul4(this.anchorWorld, [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]);
      const origin = [o[12], o[13], o[14]];
      this._drawPoint(proj, viewMat, origin, [1,0,1,1], 0.1);
      this._drawPoint(proj, viewMat, [origin[0],origin[1]+0.15,origin[2]], [1,1,0,1], 0.05);
    } catch(e) {}

    // hand points
    for(const hp of this.handPoints){
      this._drawPoint(proj, viewMat, hp.pos, hp.color || [1,0.8,0.2,1], hp.size || 0.01);
    }
  }

  _drawSheet(proj, viewMat){
    const gl=this.gl;
    gl.useProgram(this.flatProg);
    gl.uniformMatrix4fv(this.fu.uProj,false,proj);
    gl.uniformMatrix4fv(this.fu.uView,false,viewMat);
    // anchorWorld already maps mm -> world metres
    const m = this.anchorWorld;
    gl.uniformMatrix4fv(this.fu.uModel,false,m);

    gl.uniform4f(this.fu.uColor, 0.9,0.9,0.9,0.9);
    gl.bindVertexArray(this.sheetVao.vao); gl.drawArrays(gl.LINES,0,this.sheetVao.count);

    gl.uniform4f(this.fu.uColor, 0.9,0.2,0.2,1.0); gl.bindVertexArray(this.axisX.vao); gl.drawArrays(gl.LINES,0,this.axisX.count);
    gl.uniform4f(this.fu.uColor, 0.2,0.8,0.2,1.0); gl.bindVertexArray(this.axisY.vao); gl.drawArrays(gl.LINES,0,this.axisY.count);
    gl.uniform4f(this.fu.uColor, 0.2,0.5,1.0,1.0); gl.bindVertexArray(this.axisZ.vao); gl.drawArrays(gl.LINES,0,this.axisZ.count);
    gl.bindVertexArray(null);
  }

  _drawLines(proj, viewMat, vaoObj, modelMat, color){
    const gl=this.gl;
    gl.useProgram(this.flatProg);
    gl.uniformMatrix4fv(this.fu.uProj,false,proj);
    gl.uniformMatrix4fv(this.fu.uView,false,viewMat);
    // modelMat is in mm space; anchorWorld already includes mm->m scale
    gl.uniformMatrix4fv(this.fu.uModel,false,modelMat);
    gl.uniform4f(this.fu.uColor, color[0],color[1],color[2],color[3]);
    gl.bindVertexArray(vaoObj.vao); gl.drawArrays(gl.LINES,0,vaoObj.count); gl.bindVertexArray(null);
  }

  _drawPoint(proj, viewMat, pos, color, size){
    const gl=this.gl;
    // draw a small cross in world space
    const s=size;
    const lines=[
      pos[0]-s,pos[1],pos[2], pos[0]+s,pos[1],pos[2],
      pos[0],pos[1]-s,pos[2], pos[0],pos[1]+s,pos[2],
      pos[0],pos[1],pos[2]-s, pos[0],pos[1],pos[2]+s,
    ];
    const vao=makeVao(gl,lines);
    gl.useProgram(this.flatProg);
    gl.uniformMatrix4fv(this.fu.uProj,false,proj);
    gl.uniformMatrix4fv(this.fu.uView,false,viewMat);
    gl.uniformMatrix4fv(this.fu.uModel,false,[1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]);
    gl.uniform4f(this.fu.uColor,color[0],color[1],color[2],color[3]);
    gl.bindVertexArray(vao.vao); gl.drawArrays(gl.LINES,0,vao.count); gl.bindVertexArray(null);
    // cleanup: small leak per frame but fine for prototype; could pool
    gl.deleteVertexArray(vao.vao);
  }

  // Map world point to sheet/model mm coords (inverse of anchorWorld; anchorWorld already maps mm->m)
  worldToSheetMm(worldPoint){
    const inv = invertMat4(this.anchorWorld);
    const p = transformMat4(inv, [worldPoint.x, worldPoint.y, worldPoint.z, 1]);
    return { x:p[0], y:p[1], z:p[2] };
  }
}

function transformMat4(m, v){
  return [
    m[0]*v[0]+m[4]*v[1]+m[8]*v[2]+m[12]*v[3],
    m[1]*v[0]+m[5]*v[1]+m[9]*v[2]+m[13]*v[3],
    m[2]*v[0]+m[6]*v[1]+m[10]*v[2]+m[14]*v[3],
    m[3]*v[0]+m[7]*v[1]+m[11]*v[2]+m[15]*v[3],
  ];
}
function invertMat4(m){
  // same as in xr_markers but local to avoid circular issues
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
  if(Math.abs(det)<1e-12) return [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];
  det=1/det; for(let i=0;i<16;i++) inv[i]*=det; return inv;
}
