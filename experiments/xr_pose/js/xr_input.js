// xr_input.js - Hand tracking pinch/grab for Quest 3 WebXR.

import { sub, len, lerp } from "./xr_markers.js";

const PINCH_START_M = 0.022; // 22mm
const PINCH_END_M   = 0.035; // hysteresis

function jointPos(frame, refSpace, hand, jointName) {
  const j = hand.get(jointName);
  if (!j) return null;
  const pose = frame.getJointPose(j, refSpace);
  if (!pose) return null;
  return pose.transform.position; // DOMPointReadOnly {x,y,z,w}
}
function jointPose(frame, refSpace, hand, jointName) {
  const j = hand.get(jointName);
  if (!j) return null;
  return frame.getJointPose(j, refSpace);
}

export class HandTracker {
  constructor() {
    this.left = this._emptyHand("left");
    this.right = this._emptyHand("right");
  }

  _emptyHand(handedness) {
    return {
      handedness,
      tracked: false,
      pinching: false,
      pinchStart: false,
      pinchEnd: false,
      pinchPos: null,      // {x,y,z} midpoint thumb/index
      pinchStrength: 0,
      thumbTip: null,
      indexTip: null,
      indexProximal: null,
      wrist: null,
      // for ray
      aimPos: null,
      aimDir: null,
    };
  }

  update(frame, refSpace, session) {
    this._updateHand(this.left, frame, refSpace, session, "left");
    this._updateHand(this.right, frame, refSpace, session, "right");
  }

  _updateHand(state, frame, refSpace, session, handedness) {
    const prevPinch = state.pinching;
    state.pinchStart = false;
    state.pinchEnd = false;
    state.tracked = false;

    const sources = Array.from(session.inputSources || []);
    const input = sources.find(s => s.handedness === handedness && s.hand);
    if (!input || !input.hand) {
      // controller fallback
      this._updateControllerFallback(state, frame, refSpace, session, handedness, prevPinch);
      return;
    }

    const hand = input.hand;
    const thumb = jointPos(frame, refSpace, hand, "thumb-tip");
    const index = jointPos(frame, refSpace, hand, "index-finger-tip");
    const indexProx = jointPos(frame, refSpace, hand, "index-finger-phalanx-proximal");
    const wrist = jointPos(frame, refSpace, hand, "wrist");

    if (!thumb || !index) {
      state.tracked = false;
      state.pinching = false;
      state.pinchPos = null;
      if (prevPinch) state.pinchEnd = true;
      return;
    }

    state.tracked = true;
    state.thumbTip = {x:thumb.x,y:thumb.y,z:thumb.z};
    state.indexTip = {x:index.x,y:index.y,z:index.z};
    state.indexProximal = indexProx ? {x:indexProx.x,y:indexProx.y,z:indexProx.z} : null;
    state.wrist = wrist ? {x:wrist.x,y:wrist.y,z:wrist.z} : null;

    const d = len(sub(state.thumbTip, state.indexTip));
    // strength: 1 when touching, 0 when far
    state.pinchStrength = Math.max(0, Math.min(1, 1 - (d - PINCH_START_M) / (0.06 - PINCH_START_M)));

    if (!prevPinch && d < PINCH_START_M) state.pinching = true;
    else if (prevPinch && d > PINCH_END_M) state.pinching = false;
    else state.pinching = prevPinch;

    state.pinchStart = state.pinching && !prevPinch;
    state.pinchEnd = !state.pinching && prevPinch;
    state.pinchPos = lerp(state.thumbTip, state.indexTip, 0.5);

    // Aim ray: from index proximal to index tip
    if (state.indexProximal && state.indexTip) {
      state.aimPos = state.indexProximal;
      const dir = sub(state.indexTip, state.indexProximal);
      const l = len(dir) || 1;
      state.aimDir = {x:dir.x/l, y:dir.y/l, z:dir.z/l};
    } else {
      state.aimPos = state.pinchPos;
      state.aimDir = {x:0,y:0,z:-1};
    }
  }

  _updateControllerFallback(state, frame, refSpace, session, handedness, prevPinch) {
    const sources = Array.from(session.inputSources || []);
    const input = sources.find(s => s.handedness === handedness && s.targetRaySpace);
    if (!input || !input.targetRaySpace) {
      state.tracked = false; state.pinching = false; state.pinchPos = null;
      if (prevPinch) state.pinchEnd = true;
      return;
    }
    const pose = frame.getPose(input.targetRaySpace, refSpace);
    if (!pose) { state.tracked = false; return; }
    state.tracked = true;
    const p = pose.transform.position;
    const o = pose.transform.orientation;
    // forward -Z in local space
    const dir = {
      x: -(2*(o.x*o.z + o.w*o.y)),
      y: -(2*(o.y*o.z - o.w*o.x)),
      z: -(1 - 2*(o.x*o.x + o.y*o.y)),
    };
    state.aimPos = {x:p.x,y:p.y,z:p.z};
    state.aimDir = dir;
    // pinch/select from gamepad
    const pressed = !!(input.gamepad && input.gamepad.buttons && input.gamepad.buttons[0] && input.gamepad.buttons[0].pressed);
    state.pinching = pressed;
    state.pinchStart = pressed && !prevPinch;
    state.pinchEnd = !pressed && prevPinch;
    state.pinchStrength = pressed ? 1 : 0;
    state.pinchPos = { x:p.x + dir.x*0.03, y:p.y + dir.y*0.03, z:p.z + dir.z*0.03 };
    state.indexTip = state.pinchPos;
  }

  getPinchingHand() {
    if (this.right.pinching) return this.right;
    if (this.left.pinching) return this.left;
    return null;
  }
  getActiveHand() {
    if (this.right.tracked) return this.right;
    if (this.left.tracked) return this.left;
    return null;
  }
}
