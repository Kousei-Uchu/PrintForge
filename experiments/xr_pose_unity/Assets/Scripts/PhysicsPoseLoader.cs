using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using UnityEngine;
using UnityEngine.Networking;

[Serializable]
public class PartManifest {
    public int object_id;
    public string object_name;
    public int part_id;
    public int rep_object_id;
    public string file;
    public int triangles;
    public int vertices;
    public BoundsMm bounds_mm;
    public float[] center_mm;
}
[Serializable]
public class BoundsMm { public float[] min; public float[] max; }
[Serializable]
public class PhysicsManifest {
    public int product_id;
    public string title;
    public int asset_id;
    public float scale_mm_to_m = 0.001f;
    public float gravity_m_s2 = 9.81f;
    public List<PartManifest> parts = new List<PartManifest>();
}

public class PhysicsPoseLoader : MonoBehaviour {
    [Header("Source")]
    public string manifestRelativePath = "physics_export/manifest.json";
    public bool loadOnStart = true;

    [Header("Physics")]
    public float massPerPart = 0.05f;
    public bool useConvexMeshColliders = false; // mesh convex hulls are heavy and overlap in assembled pose
    public float uniformScale = 0.001f; // mm -> m
    public PhysicsMaterial physicMaterial;
    [Tooltip("Only spawn/simulate these part IDs (empty = all). Keep small to avoid Quest freeze.")]
    public List<int> dynamicPartIds = new List<int> { 50000, 50001, 50002, 50003, 50004, 50005, 19 };
    public bool onlySpawnDynamicParts = true;
    public bool makeNonDynamicKinematic = true;
    public bool disableCollisionBetweenParts = true;

    [Header("Placement")]
    public Transform anchor; // where the model is placed (A4 sheet origin)
    public Vector3 initialOffsetMeters = new Vector3(0f, 0.05f, 0f);

    public readonly List<GameObject> spawnedParts = new List<GameObject>();
    public PhysicsManifest Manifest { get; private set; }

    void Start() {
        if (loadOnStart) StartCoroutine(LoadRoutine());
    }

    [ContextMenu("Load")]
    public void Load() {
        StartCoroutine(LoadRoutine());
    }

    IEnumerator LoadRoutine() {
        Clear();
        string manifestPath = Path.Combine(Application.streamingAssetsPath, manifestRelativePath);
        string manifestJson = null;
        yield return ReadText(manifestPath, (t) => manifestJson = t);
        if (string.IsNullOrEmpty(manifestJson)) {
            Debug.LogError("[PhysicsPoseLoader] Manifest not found/read: " + manifestPath);
            yield break;
        }
        Manifest = JsonUtility.FromJson<PhysicsManifest>(manifestJson);
        if (Manifest == null || Manifest.parts == null) {
            Debug.LogError("[PhysicsPoseLoader] Bad manifest");
            yield break;
        }
        float scale = Manifest.scale_mm_to_m > 0 ? Manifest.scale_mm_to_m : uniformScale;
        Physics.gravity = new Vector3(0, -Mathf.Abs(Manifest.gravity_m_s2), 0);

        Transform parent = anchor != null ? anchor : transform;
        foreach (var part in Manifest.parts) {
            bool isDynamic = dynamicPartIds == null || dynamicPartIds.Count == 0 || dynamicPartIds.Contains(part.part_id);
            if (onlySpawnDynamicParts && !isDynamic) continue;
            string objPath = Path.Combine(Application.streamingAssetsPath, "physics_export", part.file);
            string objText = null;
            yield return ReadText(objPath, (t) => objText = t);
            if (string.IsNullOrEmpty(objText)) {
                Debug.LogWarning("[PhysicsPoseLoader] Missing part file: " + objPath);
                continue;
            }
            Mesh mesh = ObjImporter.LoadFromText(objText, scale);
            if (mesh == null) continue;
            var go = new GameObject($"part_{part.object_id}_{part.part_id}");
            go.transform.SetParent(parent, false);
            // OBJ already baked in assembled mm coords; we scaled verts to meters but kept world offset.
            // Center the mesh around local origin for stable rigidbody, store offset.
            Vector3 center = mesh.bounds.center;
            var mf = go.AddComponent<MeshFilter>();
            var mr = go.AddComponent<MeshRenderer>();
            mr.material = new Material(Shader.Find("Standard"));
            // Shift vertices so center is at origin
            var verts = mesh.vertices;
            for (int i = 0; i < verts.Length; i++) verts[i] -= center;
            mesh.vertices = verts;
            mesh.RecalculateBounds();
            mesh.RecalculateNormals();
            mf.sharedMesh = mesh;

            bool isDynamic = dynamicPartIds == null || dynamicPartIds.Count == 0 || dynamicPartIds.Contains(part.part_id);
            Collider mc;
            if (useConvexMeshColliders) {
                var meshCol = go.AddComponent<MeshCollider>();
                meshCol.sharedMesh = mesh;
                meshCol.convex = true;
                mc = meshCol;
            } else {
                var box = go.AddComponent<BoxCollider>();
                box.center = mesh.bounds.center;
                box.size = mesh.bounds.size;
                mc = box;
            }
            if (physicMaterial != null) mc.material = physicMaterial;

            var rb = go.AddComponent<Rigidbody>();
            rb.mass = Mathf.Max(0.01f, massPerPart);
            rb.useGravity = isDynamic;
            rb.isKinematic = !isDynamic && makeNonDynamicKinematic;
            rb.collisionDetectionMode = CollisionDetectionMode.Discrete;
            rb.interpolation = RigidbodyInterpolation.Interpolate;
            rb.maxDepenetrationVelocity = 0.5f;
            if (!isDynamic) {
                mc.enabled = false; // visual only for tiny/non-main parts in this prototype
            }

            // place at assembled position (center) plus initial offset
            go.transform.position = (anchor != null ? anchor.position : Vector3.zero) + center + initialOffsetMeters;
            go.transform.rotation = anchor != null ? anchor.rotation : Quaternion.identity;

            var tag = go.AddComponent<PartInfo>();
            tag.objectId = part.object_id;
            tag.partId = part.part_id;
            tag.sourceFile = part.file;

            spawnedParts.Add(go);
        }
        // Avoid explosive interpenetration from assembled pose convex hull overlaps.
        if (disableCollisionBetweenParts) {
            var cols = new List<Collider>();
            foreach (var go in spawnedParts) { var c = go.GetComponent<Collider>(); if (c != null && c.enabled) cols.Add(c); }
            for (int i = 0; i < cols.Count; i++)
                for (int j = i + 1; j < cols.Count; j++)
                    Physics.IgnoreCollision(cols[i], cols[j], true);
        }
        Debug.Log($"[PhysicsPoseLoader] Spawned {spawnedParts.Count} parts for {Manifest.title} (scale {scale})");
    }

    static IEnumerator ReadText(string path, Action<string> set) {
        // Android StreamingAssets are inside APK (jar:file://...) so File.* won't work.
        if (path.Contains("://")) {
            using (var req = UnityWebRequest.Get(path)) {
                yield return req.SendWebRequest();
                if (req.result == UnityWebRequest.Result.Success) set(req.downloadHandler.text);
                else { Debug.LogError("[PhysicsPoseLoader] Read failed: " + path + " : " + req.error); set(null); }
            }
        } else {
            if (File.Exists(path)) set(File.ReadAllText(path));
            else set(null);
            yield break;
        }
    }

    [ContextMenu("Clear")]
    public void Clear() {
        for (int i = spawnedParts.Count - 1; i >= 0; i--) {
            if (spawnedParts[i] != null) Destroy(spawnedParts[i]);
        }
        spawnedParts.Clear();
    }
}

public class PartInfo : MonoBehaviour {
    public int objectId;
    public int partId;
    public string sourceFile;
}

// Minimal OBJ importer (vertices + faces). Enough for Forge-exported part meshes.
public static class ObjImporter {
    public static Mesh Load(string path, float scale = 1f) {
        return LoadFromText(File.ReadAllText(path), scale);
    }

    public static Mesh LoadFromText(string text, float scale = 1f) {
        var verts = new List<Vector3>(1024);
        var tris = new List<int>(4096);
        using (var reader = new StringReader(text)) {
        string rawLine;
        while ((rawLine = reader.ReadLine()) != null) {
            var line = rawLine.Trim();
            if (line.Length == 0 || line[0] == '#') continue;
            if (line.StartsWith("v ")) {
                var parts = line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length < 4) continue;
                float x = float.Parse(parts[1], CultureInfo.InvariantCulture) * scale;
                float y = float.Parse(parts[2], CultureInfo.InvariantCulture) * scale;
                float z = float.Parse(parts[3], CultureInfo.InvariantCulture) * scale;
                // Forge uses mm coords; keep Z-up to Unity Y-up? We'll rotate the anchor instead.
                verts.Add(new Vector3(x, y, z));
            } else if (line.StartsWith("f ")) {
                var parts = line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length < 4) continue;
                int a = ParseIndex(parts[1], verts.Count);
                for (int i = 2; i < parts.Length - 1; i++) {
                    int b = ParseIndex(parts[i], verts.Count);
                    int c = ParseIndex(parts[i + 1], verts.Count);
                    if (a < 0 || b < 0 || c < 0) continue;
                    tris.Add(a); tris.Add(b); tris.Add(c);
                }
            }
        }
        }
        if (verts.Count == 0 || tris.Count == 0) return null;
        var mesh = new Mesh();
        if (verts.Count > 65535) mesh.indexFormat = UnityEngine.Rendering.IndexFormat.UInt32;
        mesh.SetVertices(verts);
        mesh.SetTriangles(tris, 0);
        mesh.RecalculateNormals();
        mesh.RecalculateBounds();
        return mesh;
    }

    static int ParseIndex(string token, int count) {
        // formats: v, v/vt, v//vn, v/vt/vn
        int slash = token.IndexOf('/');
        string s = slash >= 0 ? token.Substring(0, slash) : token;
        if (!int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out int idx)) return -1;
        if (idx > 0) idx -= 1;
        else idx = count + idx;
        return (idx >= 0 && idx < count) ? idx : -1;
    }
}
