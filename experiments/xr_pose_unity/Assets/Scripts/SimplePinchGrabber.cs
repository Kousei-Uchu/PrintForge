using System.Collections.Generic;
using UnityEngine;
using UnityEngine.XR.Hands;
using UnityEngine.XR.Management;

// Minimal pinch-to-grab for XR Hands (works with OpenXR hand tracking).
// Also supports mouse drag in editor for testing.
public class SimplePinchGrabber : MonoBehaviour {
    public enum Handedness { Left, Right }
    public Handedness hand = Handedness.Right;
    public float pinchThreshold = 0.025f; // meters, thumb-index distance
    public float grabRadius = 0.06f;
    public LayerMask grabLayers = ~0;
    public bool showDebugSphere = true;

    XRHandSubsystem hands;
    Rigidbody grabbed;
    ConfigurableJoint joint;
    GameObject grabAnchor;
    bool wasPinching;

    void Start() {
        grabAnchor = new GameObject($"GrabAnchor_{hand}");
    }

    void Update() {
        if (hands == null || !hands.running) TryGetHands();
        bool pinching = false;
        Vector3 pinchPos = transform.position;
        Quaternion pinchRot = transform.rotation;

        if (hands != null && hands.running) {
            XRHand xrHand = hand == Handedness.Left ? hands.leftHand : hands.rightHand;
            if (xrHand.isTracked) {
                var thumb = xrHand.GetJoint(XRHandJointID.ThumbTip);
                var index = xrHand.GetJoint(XRHandJointID.IndexTip);
                var palm = xrHand.GetJoint(XRHandJointID.Palm);
                if (thumb.TryGetPose(out Pose tPose) && index.TryGetPose(out Pose iPose)) {
                    pinchPos = (tPose.position + iPose.position) * 0.5f;
                    pinchRot = tPose.rotation;
                    pinching = Vector3.Distance(tPose.position, iPose.position) < pinchThreshold;
                }
                if (palm.TryGetPose(out Pose pPose)) { /* keep rotation */ pinchRot = pPose.rotation; }
            }
        } else {
            // Editor mouse fallback
            if (Camera.main != null) {
                Ray ray = Camera.main.ScreenPointToRay(Input.mousePosition);
                pinchPos = ray.GetPoint(0.4f);
                pinching = Input.GetMouseButton(0);
                if (showDebugSphere) Debug.DrawRay(ray.origin, ray.direction * 0.5f, Color.yellow);
            }
        }

        transform.position = pinchPos;
        transform.rotation = pinchRot;

        if (pinching && !wasPinching) TryGrab(pinchPos);
        if (!pinching && wasPinching) Release();
        if (grabbed != null) {
            // drive anchor; joint pulls the body
            grabAnchor.transform.position = pinchPos;
            grabAnchor.transform.rotation = pinchRot;
        }
        wasPinching = pinching;
    }

    void TryGetHands() {
        var loader = XRGeneralSettings.Instance?.Manager?.activeLoader;
        hands = loader != null ? loader.GetLoadedSubsystem<XRHandSubsystem>() : null;
    }

    void TryGrab(Vector3 pos) {
        Collider[] hits = Physics.OverlapSphere(pos, grabRadius, grabLayers, QueryTriggerInteraction.Ignore);
        Rigidbody best = null;
        float bestD = float.MaxValue;
        foreach (var h in hits) {
            var rb = h.attachedRigidbody;
            if (rb == null || rb.isKinematic) continue;
            float d = Vector3.Distance(pos, h.ClosestPoint(pos));
            if (d < bestD) { bestD = d; best = rb; }
        }
        if (best == null) return;
        grabbed = best;
        grabAnchor.transform.position = pos;
        grabAnchor.transform.rotation = transform.rotation;
        var anchorRb = grabAnchor.GetComponent<Rigidbody>();
        if (anchorRb == null) anchorRb = grabAnchor.AddComponent<Rigidbody>();
        anchorRb.isKinematic = true;
        anchorRb.useGravity = false;

        joint = grabbed.gameObject.AddComponent<ConfigurableJoint>();
        joint.connectedBody = anchorRb;
        joint.autoConfigureConnectedAnchor = false;
        joint.anchor = grabbed.transform.InverseTransformPoint(pos);
        joint.connectedAnchor = Vector3.zero;
        joint.xMotion = ConfigurableJointMotion.Limited;
        joint.yMotion = ConfigurableJointMotion.Limited;
        joint.zMotion = ConfigurableJointMotion.Limited;
        joint.angularXMotion = ConfigurableJointMotion.Limited;
        joint.angularYMotion = ConfigurableJointMotion.Limited;
        joint.angularZMotion = ConfigurableJointMotion.Limited;
        var limit = new SoftJointLimit { limit = 0.01f };
        joint.linearLimit = limit;
        var spring = new SoftJointLimitSpring { spring = 5000f, damper = 80f };
        joint.linearLimitSpring = spring;
        var drive = new JointDrive { positionSpring = 5000f, positionDamper = 80f, maximumForce = 500f };
        joint.xDrive = drive; joint.yDrive = drive; joint.zDrive = drive;
        var slerp = new JointDrive { positionSpring = 200f, positionDamper = 10f, maximumForce = 50f };
        joint.slerpDrive = slerp;
        joint.rotationDriveMode = RotationDriveMode.Slerp;
        Debug.Log($"[PinchGrabber] Grabbed {grabbed.name}");
    }

    void Release() {
        if (joint != null) Destroy(joint);
        joint = null;
        grabbed = null;
    }

    void OnDrawGizmos() {
        if (!showDebugSphere) return;
        Gizmos.color = (grabbed != null) ? Color.green : new Color(1, 0.8f, 0.2f, 0.5f);
        Gizmos.DrawWireSphere(transform.position, grabRadius);
    }
}
