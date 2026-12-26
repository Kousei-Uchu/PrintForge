// xr_pose_app.js - glue for Forge XR physical posing prototype.
// Uses existing Forge APIs; no backend changes required.

import { XRSessionManager } from "./xr_session.js";
import { HandTracker } from "./xr_input.js";
import { XRViewer } from "./xr_viewer.js";
import { PosePhysics } from "./xr_physics.js";
import { A4, mmToM, anchorFromTwoPoints, defaultAnchorFromViewer, modelOnSheetTransform, formatMm } from "./xr_markers.js";

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s??"").replace(/[&<>"']/g, c=>({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c])); }

export class XRPoseApp {
  constructor(){
    this.baseUrl = this._detectBaseUrl();
    this.xr = new XRSessionManager();
    this.hands = new HandTracker();
    this.viewer = null;
    this.physics = new PosePhysics();
    this.product = null;
    this.model = null;
    this.scene = null;
    this.kinematics = null; // full response
    this.moveObject = null; // selected kinematics object
    this.poses = [];
    this.anchorWorld = null;
    this.alignmentMode = null; // 'origin' | 'xaxis' | null
    this.pendingOrigin = null;
    this.scale = 1.0; // 1:1 real-world
    this.grab = null; // { partId, localPointMm }
    this.status = "Idle.";
    this.lastPoseSend = 0;
    this.lastFrameTime = 0;
  }

  _detectBaseUrl(){
    const q = new URLSearchParams(location.search);
    return q.get("forge") || localStorage.getItem("forge.xr.baseUrl") || location.origin;
  }

  apiUrl(path){ return this.baseUrl.replace(/\/$/,"") + path; }

  async api(path, opts={}){
    const r = await fetch(this.apiUrl(path), {
      headers: { "Content-Type":"application/json", ...(opts.headers||{}) },
      ...opts,
      body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
    });
    if(!r.ok){
      let msg = `HTTP ${r.status}`;
      try { const j = await r.json(); msg = j.detail || j.message || msg; } catch {}
      throw new Error(msg);
    }
    const ct = r.headers.get("content-type")||"";
    if(ct.includes("application/json")) return r.json();
    return r;
  }

  async _cacheGet(key){
    try {
      const db = await this._cacheDb();
      return await new Promise((res, rej)=>{ const tx=db.transaction("kv","readonly"); const req=tx.objectStore("kv").get(key); req.onsuccess=()=>res(req.result); req.onerror=()=>rej(req.error); });
    } catch { return null; }
  }
  async _cacheSet(key, val){
    try {
      const db = await this._cacheDb();
      await new Promise((res, rej)=>{ const tx=db.transaction("kv","readwrite"); tx.objectStore("kv").put(val, key); tx.oncomplete=()=>res(); tx.onerror=()=>rej(tx.error); });
    } catch {}
  }
  _cacheDb(){
    if(this.__db) return Promise.resolve(this.__db);
    return new Promise((res, rej)=>{
      const req = indexedDB.open("xrpose-cache", 1);
      req.onupgradeneeded = () => { req.result.createObjectStore("kv"); };
      req.onsuccess = () => { this.__db=req.result; res(this.__db); };
      req.onerror = () => rej(req.error);
    });
  }

  _remoteLog(msg){
    try { fetch('/__log', {method:'POST', headers:{'Content-Type':'text/plain'}, body:String(msg).slice(0,2000)}); } catch {}
  }

  log(msg, kind="info"){
    this.status = msg;
    const el=$("status"); if(el){ el.textContent = msg; el.className = "status " + kind; }
    console.log("[xr-pose]", msg);
    this._remoteLog(kind.toUpperCase()+": "+msg);
  }

  async init(){
    $("forgeBase").value = this.baseUrl;
    $("forgeBase").addEventListener("change", () => {
      this.baseUrl = $("forgeBase").value.trim().replace(/\/$/,"");
      localStorage.setItem("forge.xr.baseUrl", this.baseUrl);
      this.log("Forge base URL set to " + this.baseUrl);
    });

    $("btnLoad").onclick = () => this.loadProduct().catch(e=>this.log(e.message,"err"));
    $("btnEnterAR").onclick = () => this.enterAR().catch(e=>this.log(e.message,"err"));
    $("btnPlaceFront").onclick = () => this.placeInFront();
    $("btnSetOrigin").onclick = () => { this.alignmentMode="origin"; this.pendingOrigin=null; this.log("Alignment: pinch at the A4 sheet origin (red crosshair, marker ID 0).", "warn"); };
    $("btnSetXAxis").onclick = () => { this.alignmentMode="xaxis"; this.log("Alignment: pinch at a point along the sheet +X direction (to the right from origin).", "warn"); };
    $("btnResetPose").onclick = () => this.resetPose();
    $("btnSavePose").onclick = () => this.savePose().catch(e=>this.log(e.message,"err"));
    $("btnReloadPose").onclick = () => this.loadProduct(true).catch(e=>this.log(e.message,"err"));

    const q = new URLSearchParams(location.search);
    if(q.get("product")) { $("productId").value = q.get("product"); }

    const support = await XRSessionManager.isSupported();
    if(!support.supported){
      $("xrSupport").textContent = "WebXR AR not available: " + support.reason;
      $("xrSupport").className = "tag bad";
    } else {
      $("xrSupport").textContent = "WebXR immersive-ar supported.";
      $("xrSupport").className = "tag ok";
    }

    this.log("Ready. Load a product with a saved model and confirmed joints.");
  }

  async loadProduct(keepPose=false){
    if(this._loading) { this.log("Already loading... (scene/meshes can take ~30s on large models)", "warn"); return; }
    const pid = Number($("productId").value);
    if(!pid) throw new Error("Enter a product ID.");
    this._loading = true;
    $("btnLoad").disabled = true;
    try {
    this.log("Loading product " + pid + " from " + this.baseUrl + " ...");
    this.product = await this.api(`/api/products/${pid}`);

    // Model
    this.model = await this.api(`/api/products/${pid}/model`);
    const modelObj = this.model && this.model.model ? this.model.model : this.model;
    const asset = (modelObj && modelObj.asset) || (this.model && this.model.asset);
    if(!asset || !asset.asset_id) throw new Error("Product has no saved model/asset. Open it in the normal Assisted flow first.");

    const assetId = asset.asset_id;
    // Fetch scene and kinematics/poses in parallel (scene is slow). Prefer local pre-baked cache, then IndexedDB.
    const sceneCacheKey = `scene:${assetId}`;
    let cachedScene = keepPose ? null : await this._cacheGet(sceneCacheKey);
    let meshBuf = null;
    let repIds = null;

    const kinP = this.api(`/api/products/${pid}/kinematics`);
    const posesP = this.api(`/api/products/${pid}/poses`).catch(()=>({poses:[]}));

    // Try local static cache (pre-baked by serve_demo/download)
    if(!this.scene){
      try {
        const manRes = await fetch(`./cache/asset_${assetId}_manifest.json`, {cache:"no-store"});
        if(manRes.ok){
          const man = await manRes.json();
          this.log("Loading pre-baked local cache...");
          const [sRes,mRes] = await Promise.all([fetch(`./cache/${man.scene}`), fetch(`./cache/${man.meshes}`)]);
          if(sRes.ok && mRes.ok){
            this.scene = await sRes.json();
            repIds = man.repIds || [];
            meshBuf = await mRes.arrayBuffer();
            this._cacheSet(sceneCacheKey, { scene: this.scene, repIds });
            this._cacheSet(`meshes:${assetId}:${(repIds||[]).join(",")}`, meshBuf);
            this.log(`Local cache loaded (${(meshBuf.byteLength/1024/1024).toFixed(1)} MB). Finalising...`);
          }
        }
      } catch { /* no local cache */ }
    }

    if(!this.scene && cachedScene && cachedScene.scene){
      this.scene = cachedScene.scene;
      repIds = cachedScene.repIds || [];
      this.log("Scene loaded from browser cache. Loading meshes...");
      const meshCacheKey = `meshes:${assetId}:${(repIds||[]).join(",")}`;
      meshBuf = keepPose ? null : await this._cacheGet(meshCacheKey);
      if(meshBuf && meshBuf instanceof ArrayBuffer) {
        this.log(`Meshes loaded from browser cache (${(meshBuf.byteLength/1024/1024).toFixed(1)} MB). Finalising...`);
      } else {
        meshBuf = null;
      }
    }

    if(!this.scene){
      this.log(`Loading scene for asset ${assetId} (large models can take 20-40s first time)...`);
      this.scene = await this.api(`/api/assisted/assets/${assetId}/scene`);
      const groups = (this.scene.grouping && this.scene.grouping.groups) || [];
      repIds = [...new Set((this.scene.objects||[]).map(o=>{
        const g = groups.find(x=>x.object_ids.includes(o.object_id));
        return g ? g.object_ids[0] : o.object_id;
      }))];
      this._cacheSet(sceneCacheKey, { scene: this.scene, repIds });
      this.log("Scene loaded. Loading meshes...");
    }

    if(!meshBuf){
      if(!repIds){
        const groups = (this.scene.grouping && this.scene.grouping.groups) || [];
        repIds = [...new Set((this.scene.objects||[]).map(o=>{
          const g = groups.find(x=>x.object_ids.includes(o.object_id));
          return g ? g.object_ids[0] : o.object_id;
        }))];
      }
      const meshRes = await fetch(this.apiUrl(`/api/assisted/assets/${assetId}/meshes?ids=${repIds.join(",")}`));
      if(!meshRes.ok) throw new Error("Could not load meshes: HTTP " + meshRes.status);
      meshBuf = await meshRes.arrayBuffer();
      this._cacheSet(`meshes:${assetId}:${(repIds||[]).join(",")}`, meshBuf);
      this.log(`Meshes loaded (${(meshBuf.byteLength/1024/1024).toFixed(1)} MB). Finalising...`);
    }

    // Kinematics
    this.kinematics = await kinP;
    this.poses = (await posesP).poses || [];

    // Pick the object with joints (prefer current selection)
    const objs = (this.kinematics.objects||[]);
    if(!objs.length) throw new Error("No confirmed joints found for this product. Confirm joints in the normal Assisted flow first (movement preview needs them).");
    const prev = this.moveObject && objs.find(o=>o.object_id===this.moveObject);
    this.moveObject = (prev || objs[0]).object_id;

    // Setup viewer
    if(!this.viewer) {
      // viewer needs a gl; will be created at XR start. Store data for later.
    }
    this._meshBuf = meshBuf;
    this._pendingScene = this.scene;

    // Setup physics
    const kinObj = objs.find(o=>o.object_id===this.moveObject);
    if(!keepPose) this.physics = new PosePhysics();
    this.physics.loadKinematics(kinObj);
    if(keepPose) this.physics.setValues(this.physics.getValues());

    this._refreshObjectSelect();
    this._refreshPoses();
    this._refreshInfo();

    this.log(`Loaded "${this.product.title}" (product ${pid}, asset ${assetId}). ${objs.length} object(s) with confirmed joints. Ready for AR.`, "ok");
    } finally {
      this._loading = false;
      $("btnLoad").disabled = false;
    }
  }

  _refreshObjectSelect(){
    const sel = $("objectSelect");
    sel.innerHTML = "";
    for(const o of ((this.kinematics&&this.kinematics.objects)||[])){
      const opt=document.createElement("option");
      opt.value=String(o.object_id);
      opt.textContent = `Object ${o.object_id} (${o.dof} dof)`;
      if(o.object_id===this.moveObject) opt.selected=true;
      sel.appendChild(opt);
    }
    sel.onchange = () => {
      this.moveObject = Number(sel.value);
      const kinObj = (this.kinematics.objects||[]).find(o=>o.object_id===this.moveObject);
      this.physics.loadKinematics(kinObj);
      this.grab = null;
      this._refreshInfo();
      this.log("Switched to object " + this.moveObject);
    };
  }

  _refreshPoses(){
    const sel = $("poseSelect");
    sel.innerHTML = '<option value="">(none)</option>';
    for(const p of this.poses.filter(p=>p.object_id===this.moveObject)){
      const opt=document.createElement("option");
      opt.value=String(p.id);
      opt.textContent = p.name + (p.stale ? " (stale)" : "");
      sel.appendChild(opt);
    }
    $("btnApplyPose").onclick = () => {
      const id = Number(sel.value);
      const pose = this.poses.find(p=>p.id===id);
      if(!pose) return;
      this.physics.setValues(pose.values || {});
      this.physics.clampValues();
      this.log("Applied pose '" + pose.name + "'.");
      this._pushPoseToServer(); // update viewer matrices via server
    };
  }

  _refreshInfo(){
    const kinObj = ((this.kinematics&&this.kinematics.objects)||[]).find(o=>o.object_id===this.moveObject);
    const parts = kinObj ? Object.keys(kinObj.part_names||{}).length : 0;
    const joints = kinObj ? (kinObj.groups||[]).flatMap(g=>g.tree||[]).filter(t=>t.state==="driven").length : 0;
    $("info").innerHTML = `
      <div><span class="k">Product:</span> ${esc(this.product?this.product.title:"-")}</div>
      <div><span class="k">Object:</span> ${esc(this.moveObject ?? "-")}</div>
      <div><span class="k">Parts:</span> ${parts} &nbsp; <span class="k">Driven joints:</span> ${joints}</div>
      <div><span class="k">Scale:</span> 1:1 (1 model mm = 1 real mm)</div>
      <div><span class="k">A4 sheet:</span> ${A4.widthMm} x ${A4.heightMm} mm</div>
    `;
  }

  placeInFront(){
    // Default anchor: in front of user at floor level. Used when not in AR yet or as reset.
    // In AR we use viewer pose; here we set identity-ish and let first frame refine.
    this.anchorWorld = null; // will be set on first XR frame
    this.log("Anchor will be placed in front of you when AR starts.");
  }

  async enterAR(){
    if(!this.scene || !this._meshBuf) throw new Error("Load a product first.");
    this.log("Starting AR session...");

    const overlay = $("overlay");
    const { gl } = await this.xr.start({
      domOverlayRoot: overlay,
      onFrame: (ctx) => this.onXRFrame(ctx),
      onEnd: () => this.log("AR session ended."),
    });
    this._remoteLog("XR session started, creating viewer");

    this.viewer = new XRViewer(gl);
    // Filter to product model objects only (avoid showing the whole plate)
    const modelObjIds = new Set(((this.model.model && this.model.model.objects) || this.model.objects || []).map(o=>o.object_id));
    const sceneForXR = JSON.parse(JSON.stringify(this.scene));
    if(modelObjIds.size) {
      sceneForXR.instances = (sceneForXR.instances||[]).filter(i=>modelObjIds.has(i.object_id));
      sceneForXR.objects = (sceneForXR.objects||[]).filter(o=>modelObjIds.has(o.object_id));
    }
    this.viewer.setScene(sceneForXR);
    this.viewer.setPlate(null); // show all instances of selected objects
    this.viewer.parseFMSH(this._meshBuf);
    this._remoteLog("Viewer ready. meshes="+this.viewer.meshes.size+" instances="+this.viewer.instances.length+" bounds="+JSON.stringify(this.viewer.boundsMm)+" modelObjIds="+[...modelObjIds].join(","));

    // Position model on sheet centre
    this.viewer.modelToSheetMm = modelOnSheetTransform(this.viewer.boundsMm, 20);

    // Default anchor from first viewer pose will be set in frame
    this.anchorWorld = null;

    this.log("AR started. Place the A4 sheet on your desk, then use 'Set origin' / 'Set X axis' or 'Place in front'. Pinch a part to pose it.", "ok");
    this._refreshInfo();
  }

  onXRFrame(ctx){
    try {
    const { frame, refSpace, view, viewport, viewerPose } = ctx;
    if(!this.viewer) return;

    // Default anchor
    if(!this.anchorWorld && viewerPose){
      const d = defaultAnchorFromViewer(viewerPose.transform);
      this.anchorWorld = d.anchor;
      this.viewer.anchorWorld = this.anchorWorld;
      this._remoteLog('Anchor set: p0='+JSON.stringify(d.p0)+' pX='+JSON.stringify(d.pX));
    } else if(this.anchorWorld) {
      this.viewer.anchorWorld = this.anchorWorld;
    } else if(!this.anchorWorld) {
      // fallback: fixed in front
      if(!this._anchorRetries) this._anchorRetries=0;
      this._anchorRetries++;
      if(this._anchorRetries===120){
        this.anchorWorld = [0.001,0,0,0, 0,0.001,0,0, 0,0,0.001,0, 0,1.0,-0.5,1];
        this.viewer.anchorWorld = this.anchorWorld;
        this._remoteLog('Anchor fallback used');
      }
    }

    // Update hands
    this.hands.update(frame, refSpace, ctx.session);

    // Handle alignment / grab
    this._handleInput(frame, refSpace, ctx.time);

    // Physics settle when not grabbing
    if(!this.grab && this.physics){
      const dt = this.lastFrameTime ? Math.min(0.05, (ctx.time - this.lastFrameTime)/1000) : 1/60;
      this.physics.settle(dt);
    }
    this.lastFrameTime = ctx.time;

    // Update viewer matrices from physics
    this._syncViewerPose();

    // Hand cursor visuals
    const pts=[];
    for(const hand of [this.hands.left, this.hands.right]){
      if(!hand.tracked || !hand.pinchPos) continue;
      const c = hand.pinching ? [0.2,1.0,0.3,1] : [1.0,0.8,0.2,0.9];
      pts.push({ pos:[hand.pinchPos.x, hand.pinchPos.y, hand.pinchPos.z], color:c, size: hand.pinching?0.012:0.008 });
    }
    this.viewer.handPoints = pts;

    // Render
    this.viewer.render(view, viewport);

    // HUD
    this._updateHud();
    } catch(e) {
      if(!this._frameErrCount) this._frameErrCount=0;
      this._frameErrCount++;
      if(this._frameErrCount < 10 || this._frameErrCount % 120 === 0) this._remoteLog('FRAME_ERR: '+e.message+' '+e.stack);
    }
  }

  _handleInput(frame, refSpace, time){
    const hand = this.hands.right.pinching ? this.hands.right : (this.hands.left.pinching ? this.hands.left : null);
    const any = this.hands.right.tracked ? this.hands.right : this.hands.left;

    if(this.alignmentMode){
      // Use pinch start to capture points
      const active = this.hands.right.pinchStart ? this.hands.right : (this.hands.left.pinchStart ? this.hands.left : null);
      if(active && active.pinchPos){
        if(this.alignmentMode === "origin"){
          this.pendingOrigin = {x:active.pinchPos.x, y:active.pinchPos.y, z:active.pinchPos.z};
          this.alignmentMode = "xaxis";
          this.log("Origin captured. Now pinch at a point to the RIGHT of origin along the sheet top edge (+X).", "warn");
        } else if(this.alignmentMode === "xaxis" && this.pendingOrigin){
          const pX = {x:active.pinchPos.x, y:active.pinchPos.y, z:active.pinchPos.z};
          this.anchorWorld = anchorFromTwoPoints(this.pendingOrigin, pX, {x:0,y:1,z:0});
          this.viewer.anchorWorld = this.anchorWorld;
          this.alignmentMode = null;
          this.pendingOrigin = null;
          this.log("Anchor set from A4 sheet. Model is at 1:1 real-world scale.", "ok");
        }
      }
      return;
    }

    // Grabbing
    if(hand && hand.pinchStart && hand.pinchPos){
      this._beginGrab(hand.pinchPos);
    } else if(hand && hand.pinching && this.grab && hand.pinchPos){
      this._updateGrab(hand.pinchPos);
    } else if(!hand && this.grab){
      this._endGrab();
    }
  }

  _beginGrab(worldPos){
    if(!this.viewer || !this.physics || !this.physics.kin) return;
    const sheetMm = this.viewer.worldToSheetMm(worldPos);
    // Convert sheet mm to model-local mm (inverse of modelToSheetMm)
    // modelToSheetMm is a simple translation in our case; handle generally.
    const modelMm = this._sheetToModelMm(sheetMm);
    // Find nearest driven joint's child part
    const target = this._nearestPart(modelMm);
    if(!target) { this.log("No movable part near pinch.", "warn"); return; }
    this.grab = target;
    this.log(`Grabbed part ${target.partId}. Move your hand to pose.`, "ok");
    this._remoteLog('GRAB part='+target.partId+' local='+JSON.stringify(target.localPointMm)+' kinParts='+JSON.stringify(Object.keys((this.physics.kin&&this.physics.kin.part_names)||{})));
  }

  _updateGrab(worldPos){
    if(!this.grab || !this.viewer) return;
    const sheetMm = this.viewer.worldToSheetMm(worldPos);
    const modelMm = this._sheetToModelMm(sheetMm);
    // Drag the grabbed local point toward the hand target
    this.physics.dragPartToward(this.grab.partId, this.grab.localPointMm, modelMm, 10);
    // Throttle server pose updates (for authoritative matrices / consistency)
    const now = performance.now();
    if(now - this.lastPoseSend > 150) {
      this.lastPoseSend = now;
      this._pushPoseToServer();
    }
  }

  _endGrab(){
    if(!this.grab) return;
    this.log(`Released part ${this.grab.partId}.`);
    this.grab = null;
    this._pushPoseToServer(true);
  }

  _sheetToModelMm(sheetMm){
    // modelToSheetMm is column-major 4x4: sheet = M * model => model = inv(M) * sheet
    const inv = invert4(this.viewer.modelToSheetMm);
    const p = mul4v(inv, [sheetMm.x, sheetMm.y, sheetMm.z, 1]);
    return {x:p[0], y:p[1], z:p[2]};
  }

  _nearestPart(modelMm){
    const kinObj = this.physics.kin;
    if(!kinObj) return null;
    const mats = this.physics.evalMatrices();
    let best=null, bestD=Infinity;
    // consider each driven joint's child part; use joint centre as grab reference
    for(const g of (kinObj.groups||[])){
      for(const t of (g.tree||[])){
        if(t.state !== "driven") continue;
        const partId = t.child;
        const centre = t.centre || [0,0,0];
        // transformed centre
        const m = mats[partId] || [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];
        const wp = mul4v(m, [centre[0],centre[1],centre[2],1]);
        const d = Math.hypot(modelMm.x-wp[0], modelMm.y-wp[1], modelMm.z-wp[2]);
        // also consider distance to part rest origin (approx)
        const d2 = Math.hypot(modelMm.x-wp[0], modelMm.y-wp[1], modelMm.z-wp[2]);
        if(d < bestD){ bestD=d; best={ partId, localPointMm:[centre[0],centre[1],centre[2]], dist:d }; }
      }
    }
    // threshold 120mm
    if(best && bestD < 120) return best;
    // fallback: first driven child
    for(const g of (kinObj.groups||[])){
      for(const t of (g.tree||[])){
        if(t.state !== "driven") continue;
        const centre = t.centre || [0,0,0];
        return { partId:t.child, localPointMm:[centre[0],centre[1],centre[2]], dist:bestD };
      }
    }
    return null;
  }

  async _pushPoseToServer(force=false){
    if(!this.product || !this.physics || !this.physics.kin) return;
    try {
      const body = { object_id: this.moveObject, values: this.physics.getValues() };
      const r = await this.api(`/api/products/${this.product.id}/kinematics/pose`, { method:"POST", body });
      // Apply authoritative matrices to viewer
      if(this.viewer && r.matrices){
        const map = new Map();
        for(const [k,v] of Object.entries(r.matrices)) map.set(Number(k), this._rowMajor12ToColMajor4(v));
        this.viewer.setPoseMatrices(map);
      }
      // Also update local values to clamped ones
      if(r.values_used){
        // values_used is per-joint in response? use it if present
      }
    } catch(e) {
      // don't spam; local physics still works
      if(force) this.log("Pose sync warning: " + e.message, "warn");
    }
  }

  _rowMajor12ToColMajor4(m){
    return [m[0],m[4],m[8],0, m[1],m[5],m[9],0, m[2],m[6],m[10],0, m[3],m[7],m[11],1];
  }

  _syncViewerPose(){
    if(!this.viewer || !this.physics) return;
    // Use local eval for responsiveness; server sync corrects periodically.
    const mats = this.physics.evalMatrices();
    const map = new Map();
    for(const [partId, mat] of Object.entries(mats)) map.set(Number(partId), mat);
    if(map.size) this.viewer.setPoseMatrices(map);
    if(!this._poseLog && map.size){ this._poseLog=true; this._remoteLog('POSEMAP keys='+[...map.keys()].join(',')+' meshParts='+JSON.stringify([...this.viewer.meshes.entries()].map(([k,v])=>({id:k,parts:v.parts.length,partIds:v.parts.slice(0,6).map(p=>p.part_id)})))); }
  }

  _updateHud(){
    const h = this.hands;
    const parts = [];
    parts.push(`L:${h.left.tracked?(h.left.pinching?"pinch":"open"):"-"} R:${h.right.tracked?(h.right.pinching?"pinch":"open"):"-"}`);
    if(this.alignmentMode) parts.push("ALIGN:"+this.alignmentMode);
    if(this.grab) parts.push("GRAB part "+this.grab.partId);
    const size = this.viewer ? this.viewer.modelSizeMm() : null;
    if(size) parts.push(`Model ${size[0].toFixed(0)}x${size[1].toFixed(0)}x${size[2].toFixed(0)}mm`);
    parts.push("Scale 1:1");
    $("hud").textContent = parts.join(" | ");
  }

  resetPose(){
    if(!this.physics) return;
    this.physics.clear();
    this._pushPoseToServer(true);
    this.log("Pose reset to rest.");
  }

  async savePose(){
    if(!this.product || !this.physics) throw new Error("Load a product first.");
    const name = ($("poseName").value || "").trim() || ("XR Pose " + new Date().toLocaleTimeString());
    const body = { object_id: this.moveObject, name, values: this.physics.getValues() };
    await this.api(`/api/products/${this.product.id}/poses`, { method:"PUT", body });
    this.log(`Saved pose "${name}" for product ${this.product.id}.`, "ok");
    // refresh list
    this.poses = (await this.api(`/api/products/${this.product.id}/poses`).catch(()=>({poses:[]}))).poses || [];
    this._refreshPoses();
  }
}

// small matrix helpers local
function invert4(m){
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
function mul4v(m,v){
  return [
    m[0]*v[0]+m[4]*v[1]+m[8]*v[2]+m[12]*v[3],
    m[1]*v[0]+m[5]*v[1]+m[9]*v[2]+m[13]*v[3],
    m[2]*v[0]+m[6]*v[1]+m[10]*v[2]+m[14]*v[3],
    m[3]*v[0]+m[7]*v[1]+m[11]*v[2]+m[15]*v[3],
  ];
}
