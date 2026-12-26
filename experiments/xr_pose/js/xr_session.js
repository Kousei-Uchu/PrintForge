// xr_session.js - WebXR session management for Quest 3 AR posing.

export class XRSessionManager {
  constructor() {
    this.session = null;
    this.refSpace = null;
    this.viewerSpace = null;
    this.hitTestSource = null;
    this.onFrame = null; // (time, frame, refSpace) => void
    this.onEnd = null;
    this.mode = null;
  }

  static async isSupported() {
    if (!navigator.xr) return { supported: false, reason: "WebXR not available (use Quest Browser / HTTPS)." };
    try {
      const ok = await navigator.xr.isSessionSupported("immersive-ar");
      return ok ? { supported: true } : { supported: false, reason: "immersive-ar not supported on this device/browser." };
    } catch (e) {
      return { supported: false, reason: e.message || String(e) };
    }
  }

  async start({ domOverlayRoot, onFrame, onEnd } = {}) {
    if (!navigator.xr) throw new Error("WebXR not available.");
    this.onFrame = onFrame;
    this.onEnd = onEnd;

    const init = {
      requiredFeatures: ["local-floor"],
      optionalFeatures: ["hand-tracking", "hit-test", "dom-overlay", "bounded-floor", "plane-detection"],
    };
    if (domOverlayRoot) init.domOverlay = { root: domOverlayRoot };

    this.session = await navigator.xr.requestSession("immersive-ar", init);
    this.mode = "immersive-ar";

    this.session.addEventListener("end", () => {
      this.session = null;
      this.refSpace = null;
      this.viewerSpace = null;
      this.hitTestSource = null;
      if (this.onEnd) this.onEnd();
    });

    const gl = document.createElement("canvas").getContext("webgl2", { xrCompatible: true, alpha: true, antialias: true });
    if (!gl) throw new Error("WebGL2 not available.");
    this.gl = gl;

    // Make the canvas xr-compatible
    await gl.makeXRCompatible();

    const layer = new XRWebGLLayer(this.session, gl, { alpha: true, antialias: true, depth: true, stencil: false });
    this.session.updateRenderState({ baseLayer: layer, depthNear: 0.01, depthFar: 50.0 });
    this.layer = layer;

    // Reference spaces
    try {
      this.refSpace = await this.session.requestReferenceSpace("local-floor");
    } catch {
      this.refSpace = await this.session.requestReferenceSpace("local");
    }
    try {
      this.viewerSpace = await this.session.requestReferenceSpace("viewer");
    } catch {
      this.viewerSpace = null;
    }

    // Optional hit test
    this.hitTestSource = null;
    if (this.viewerSpace && this.session.requestHitTestSource) {
      try {
        this.hitTestSource = await this.session.requestHitTestSource({ space: this.viewerSpace });
      } catch (e) {
        console.warn("hit-test unavailable:", e);
      }
    }

    this.session.requestAnimationFrame((t, f) => this._frame(t, f));
    return { session: this.session, gl: this.gl, layer: this.layer };
  }

  _frame(time, frame) {
    const session = this.session;
    if (!session) return;
    session.requestAnimationFrame((t, f) => this._frame(t, f));

    const pose = frame.getViewerPose(this.refSpace);
    const gl = this.gl;
    const layer = this.layer;

    gl.bindFramebuffer(gl.FRAMEBUFFER, layer.framebuffer);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);

    if (!pose) return;

    let hitPose = null;
    if (this.hitTestSource) {
      try {
        const hits = frame.getHitTestResults(this.hitTestSource);
        if (hits.length > 0) hitPose = hits[0].getPose(this.refSpace);
      } catch { /* ignore */ }
    }

    for (const view of pose.views) {
      const vp = layer.getViewport(view);
      gl.viewport(vp.x, vp.y, vp.width, vp.height);
      if (this.onFrame) {
        this.onFrame({
          time,
          frame,
          refSpace: this.refSpace,
          view,
          viewport: vp,
          viewerPose: pose,
          hitPose,
          session,
          gl,
        });
      }
    }
  }

  async end() {
    if (this.session) await this.session.end();
  }
}
