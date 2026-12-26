using UnityEngine;

// Sets up a basic physics play scene at runtime (floor + anchor + loader).
// Add this to an empty GameObject in a scene. Assign anchor if you have an A4 marker anchor.
public class PhysicsPlayBootstrap : MonoBehaviour {
    public PhysicsPoseLoader loader;
    public bool createFloor = true;
    public Vector3 floorCenter = new Vector3(0, 0, 0);
    public Vector2 floorSize = new Vector2(2f, 2f);
    public Material floorMaterial;

    void Awake() {
        if (createFloor) {
            var floor = GameObject.CreatePrimitive(PrimitiveType.Plane);
            floor.name = "DeskFloor";
            floor.transform.position = floorCenter;
            floor.transform.localScale = new Vector3(floorSize.x / 10f, 1f, floorSize.y / 10f);
            var col = floor.GetComponent<Collider>();
            if (col != null) {
                var mat = new PhysicsMaterial("Desk") { dynamicFriction = 0.6f, staticFriction = 0.7f, bounciness = 0.0f };
                col.material = mat;
            }
            var mr = floor.GetComponent<MeshRenderer>();
            if (mr != null) {
                mr.material = floorMaterial != null ? floorMaterial : MakeTransparentMat();
            }
        }
        if (loader == null) loader = FindObjectOfType<PhysicsPoseLoader>();
    }

    Material MakeTransparentMat() {
        var m = new Material(Shader.Find("Standard"));
        m.color = new Color(0.8f, 0.85f, 0.9f, 0.15f);
        m.SetFloat("_Mode", 3);
        m.SetInt("_SrcBlend", (int)UnityEngine.Rendering.BlendMode.SrcAlpha);
        m.SetInt("_DstBlend", (int)UnityEngine.Rendering.BlendMode.OneMinusSrcAlpha);
        m.SetInt("_ZWrite", 0);
        m.DisableKeyword("_ALPHATEST_ON");
        m.EnableKeyword("_ALPHABLEND_ON");
        m.DisableKeyword("_ALPHAPREMULTIPLY_ON");
        m.renderQueue = 3000;
        return m;
    }
}
