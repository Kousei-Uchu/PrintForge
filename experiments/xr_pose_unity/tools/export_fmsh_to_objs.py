import json, struct, os, math
from pathlib import Path

ROOT = Path(r"C:\Users\amacc\Shared\forge-0.26.0\forge")
CACHE = ROOT / "experiments" / "xr_pose" / "cache"
OUT = ROOT / "experiments" / "xr_pose_unity" / "Assets" / "StreamingAssets" / "physics_export"
OUT.mkdir(parents=True, exist_ok=True)

scene = json.load(open(CACHE / "asset_4110_scene.json", "r", encoding="utf-8"))
buf = open(CACHE / "asset_4110_meshes_4_6_20.bin", "rb").read()
hl = struct.unpack_from("<I", buf, 4)[0]
head = json.loads(buf[8:8+hl].decode("utf-8"))
base = 8 + hl

# product 60 model objects
MODEL_OBJECT_IDS = [6, 22]
groups = (scene.get("grouping") or {}).get("groups") or []

def rep_of(oid):
    for g in groups:
        if oid in g.get("object_ids", []):
            return g["object_ids"][0]
    return oid

# Build object/instance lookup
objects = {o["object_id"]: o for o in scene.get("objects", [])}
instances = [i for i in scene.get("instances", []) if i.get("object_id") in MODEL_OBJECT_IDS]
# keep one instance per object for assembled pose (first)
inst_by_obj = {}
for inst in instances:
    inst_by_obj.setdefault(inst["object_id"], inst)

# parse meshes
meshes = {}
for m in head["meshes"]:
    oid = m["object_id"]
    tris = m["tris"]
    pos = struct.unpack_from("<" + "f" * (tris * 9), buf, base + m["pos"])
    # col not needed for physics export
    parts = m.get("parts", [])
    meshes[oid] = {"tris": tris, "pos": pos, "parts": parts}

def mat4_from_row_major_3x4(m):
    # row-major 3x4 -> 4x4
    return [
        m[0], m[1], m[2], m[3],
        m[4], m[5], m[6], m[7],
        m[8], m[9], m[10], m[11],
        0.0, 0.0, 0.0, 1.0,
    ]

def mul_mat4_vec3(m4, v):
    x,y,z=v
    return (
        m4[0]*x + m4[1]*y + m4[2]*z + m4[3],
        m4[4]*x + m4[5]*y + m4[6]*z + m4[7],
        m4[8]*x + m4[9]*y + m4[10]*z + m4[11],
    )

def sub(a,b): return (a[0]-b[0],a[1]-b[1],a[2]-b[2])
def add(a,b): return (a[0]+b[0],a[1]+b[1],a[2]+b[2])
def scale(a,s): return (a[0]*s,a[1]*s,a[2]*s)
def cross(a,b): return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])
def dot(a,b): return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]
def length(a): return math.sqrt(dot(a,a))
def norm(a):
    l=length(a)
    return (0.0,0.0,0.0) if l < 1e-9 else (a[0]/l,a[1]/l,a[2]/l)

manifest = {
    "product_id": 60,
    "title": "Australian Shepherd",
    "asset_id": 4110,
    "units": "mm_in_obj_meters_in_world",
    "scale_mm_to_m": 0.001,
    "gravity_m_s2": 9.81,
    "parts": [],
}

# Export selected model objects
for oid in MODEL_OBJECT_IDS:
    inst = inst_by_obj.get(oid)
    if not inst:
        print("NO INSTANCE for object", oid)
        continue
    rep = rep_of(oid)
    mesh = meshes.get(rep)
    if not mesh:
        print("NO MESH for rep", rep, "(object", oid, ")")
        continue
    inst_mat = mat4_from_row_major_3x4(inst["matrix"])
    obj_name = objects.get(oid, {}).get("name", f"object_{oid}")
    parts = mesh.get("parts") or [{"part_id": oid, "start": 0, "count": mesh["tris"]}]

    for p in parts:
        pid = p["part_id"]
        start = p.get("start", 0)
        count = p.get("count", 0)
        if count <= 0:
            continue
        # collect vertices for this part in assembled world-mm coords
        verts = [] # list of (x,y,z)
        faces = [] # 1-based indices
        # build unique vertex map to keep OBJ smaller
        vmap = {}
        def vidx(v):
            key = (round(v[0],5), round(v[1],5), round(v[2],5))
            if key in vmap: return vmap[key]
            vmap[key] = len(verts) + 1
            verts.append(v)
            return vmap[key]
        pos = mesh["pos"]
        for t in range(start, start+count):
            tri_idx = []
            for k in range(3):
                i = (t*9) + k*3
                v = (pos[i], pos[i+1], pos[i+2])
                vw = mul_mat4_vec3(inst_mat, v) # assembled mm
                tri_idx.append(vidx(vw))
            # skip degenerate
            a=verts[tri_idx[0]-1]; b=verts[tri_idx[1]-1]; c=verts[tri_idx[2]-1]
            n=cross(sub(b,a), sub(c,a))
            if length(n) < 1e-9:
                continue
            faces.append(tuple(tri_idx))

        if not faces:
            continue

        # compute bounds/center in mm
        xs=[v[0] for v in verts]; ys=[v[1] for v in verts]; zs=[v[2] for v in verts]
        bmin=[min(xs),min(ys),min(zs)]; bmax=[max(xs),max(ys),max(zs)]
        center=[(bmin[i]+bmax[i])/2 for i in range(3)]

        fname = f"obj{oid}_part{pid}.obj"
        with open(OUT / fname, "w", encoding="utf-8") as f:
            f.write(f"# product 60 Australian Shepherd\n# object {oid} ({obj_name}) part {pid}\n")
            f.write(f"# assembled pose, units mm\n")
            for v in verts:
                f.write(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}\n")
            for tri in faces:
                f.write(f"f {tri[0]} {tri[1]} {tri[2]}\n")

        manifest["parts"].append({
            "object_id": oid,
            "object_name": obj_name,
            "part_id": pid,
            "rep_object_id": rep,
            "file": fname,
            "triangles": len(faces),
            "vertices": len(verts),
            "bounds_mm": {"min": bmin, "max": bmax},
            "center_mm": center,
        })
        print("exported", fname, "tris", len(faces), "verts", len(verts))

# write manifest
# also include kinematics reference
manifest["kinematics_source"] = "/api/products/60/kinematics (Forge)"
manifest["notes"] = [
  "Each OBJ is one sealed part in assembled pose (mm units).",
  "For real-time physics, import as separate rigid bodies; use convex decomposition for colliders.",
  "Start with convex-hull-per-part approximation, then VHACD for sockets/pins.",
  "Apply 0.001 scale to convert mm to meters in Unity, or bake scale.",
]
with open(OUT / "manifest.json", "w", encoding="utf-8") as f:
    json.dump(manifest, f, indent=2)
print("manifest parts", len(manifest["parts"]))
