"""Build the game's hand asset from Blender Studio's CC0 "Hand - Realistic" base mesh.

blender -b --factory-startup --python-exit-code 1 -P tools/hand/build.py -- \\
    <human_base_meshes_bundle.blend> public/models/hand

Source (CC0): https://download.blender.org/demo/asset-bundles/human-base-meshes/
(written against v1.4.1 and Blender 5.3). Writes hand.glb and three skin_*.webp textures.
Frame: fingers point -Z, palm faces +Y, thumb is on +X (a right hand), metres.
"""
import bpy, bmesh, sys, os, math, random
import numpy as np
from mathutils import Vector, Matrix, Quaternion

argv = sys.argv[sys.argv.index("--") + 1:]
SRC, OUT = argv[0], argv[1]
os.makedirs(OUT, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(SRC) as (s, d):
    d.objects = ["Hand  - Realistic"]
hand = d.objects[0]
bpy.context.scene.collection.objects.link(hand)
bpy.context.view_layer.objects.active = hand
hand.select_set(True)
hand.location = (0, 0, 0)
hand.name = "Hand"

# ---------------------------------------------------------------- geometry
mr = next(m for m in hand.modifiers if m.type == "MULTIRES")
mr.levels = mr.sculpt_levels = mr.render_levels = 1
bpy.ops.object.modifier_apply(modifier=mr.name)

def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)

def co_of(me):
    a = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", a)
    return a.reshape(-1, 3).astype(np.float64)

# the source forearm is a short stub: stretch it so its cut end stays off screen
co = co_of(hand.data)
z = co[:, 2]
up = z > 0.0
co[up, 2] = z[up] * 3.6
g = 1 + 0.42 * smooth(0.02, 0.22, co[:, 2])
co[:, 0] = np.where(up, 0.004 + (co[:, 0] - 0.004) * g, co[:, 0])
co[:, 1] = np.where(up, co[:, 1] * g, co[:, 1])
hand.data.vertices.foreach_set("co", co.astype(np.float32).ravel())
hand.data.update()

def subdivided(levels, name):
    ob = hand.copy(); ob.data = hand.data.copy(); ob.name = name
    bpy.context.scene.collection.objects.link(ob)
    m = ob.modifiers.new("s", "SUBSURF"); m.levels = m.render_levels = levels
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True); bpy.context.view_layer.objects.active = ob
    bpy.ops.object.modifier_apply(modifier="s")
    return ob

low = subdivided(1, "HandMesh")
high = subdivided(2, "HandHigh")
bpy.data.objects.remove(hand)

# ---------------------------------------------------------------- joints
V = lambda *a: np.array(a, float)
FINGERS = {  # MCP, PIP, DIP, tip, radius
    "index":  [V(.0325, -.001, -.1015), V(.0447, -.0006, -.1420), V(.0509, .0070, -.1668), V(.0560, .0135, -.1905), .0092],
    "middle": [V(.0100, -.002, -.1045), V(.0141, -.0014, -.1492), V(.0174, .0076, -.1800), V(.0195, .0140, -.2045), .0094],
    "ring":   [V(-.0098, .000, -.1025), V(-.0136, .0026, -.1460), V(-.0129, .0130, -.1700), V(-.0120, .0195, -.1930), .0090],
    "pinky":  [V(-.0300, .0045, -.0925), V(-.0436, .0108, -.1287), V(-.0482, .0158, -.1458), V(-.0525, .0215, -.1690), .0082],
}
THUMB = [V(.024, .004, -.024), V(.0555, .0165, -.0615), V(.0752, .0232, -.0900), V(.0935, .0278, -.1150), .0112]
WRIST, ELBOW = V(.002, .000, -.012), V(.004, .000, .270)
PALM_N = V(0, 1, 0)

def unit(v):
    return v / np.linalg.norm(v)

# palmar direction of each digit (the thumb's pad faces the fingers, not straight out)
THUMB_N = unit(V(-.75, .66, 0.0))

# ---------------------------------------------------------------- armature
arm = bpy.data.armatures.new("Rig")
rig = bpy.data.objects.new("Rig", arm)
bpy.context.scene.collection.objects.link(rig)
bpy.ops.object.select_all(action="DESELECT")
rig.select_set(True); bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")

def bone(name, head, tail, parent=None, roll_to=PALM_N):
    b = arm.edit_bones.new(name)
    b.head, b.tail = Vector(head), Vector(tail)
    b.align_roll(Vector(roll_to))
    if parent:
        b.parent = arm.edit_bones[parent]
    return name

bone("forearm", ELBOW, WRIST)
bone("hand", WRIST, V(.004, 0, -.075), "forearm")
for f, (a, b, c, t, _) in FINGERS.items():
    bone(f + "1", a, b, "hand")
    bone(f + "2", b, c, f + "1")
    bone(f + "3", c, t, f + "2")
bone("thumb1", THUMB[0], THUMB[1], "hand", THUMB_N)
bone("thumb2", THUMB[1], THUMB[2], "thumb1", THUMB_N)
bone("thumb3", THUMB[2], THUMB[3], "thumb2", THUMB_N)
bpy.ops.object.mode_set(mode="OBJECT")
NAMES = [b.name for b in arm.bones]

# ---------------------------------------------------------------- skin weights
# Distance-to-segment weights, restricted per digit by the sculpt's face sets,
# then relaxed over the surface. Deterministic, unlike bone heat.
me = low.data
P = co_of(me)
N_V = len(P)
fs = np.empty(len(me.polygons), int)
me.attributes[".sculpt_face_set"].data.foreach_get("value", fs)
DIGIT_SETS = {"index": {3, 16, 19}, "middle": {4, 15, 18}, "ring": {5, 14, 17},
              "pinky": {11, 12, 13}, "thumb": {21, 22}}
vsets = [set() for _ in range(N_V)]
for p in me.polygons:
    for v in p.vertices:
        vsets[v].add(int(fs[p.index]))
edges = np.array([e.vertices[:] for e in me.edges])

def seg_dist(p, a, b):
    ab = b - a
    t = np.clip((p - a) @ ab / (ab @ ab), 0, 1)
    return np.linalg.norm(p - a - np.outer(t, ab), axis=1), t

def vertex_digit():
    # tip faces (set 10) and anything unlabelled take the nearest digit
    out = np.full(N_V, "", dtype=object)
    chains = dict({k: v[:4] for k, v in FINGERS.items()}, thumb=THUMB[:4])
    near = {k: np.min([seg_dist(P, c[i], c[i + 1])[0] for i in range(3)], axis=0)
            for k, c in chains.items()}
    for i in range(N_V):
        for k, s in DIGIT_SETS.items():
            if vsets[i] & s:
                out[i] = k
        if 10 in vsets[i]:
            out[i] = min(near, key=lambda k: near[k][i])
    return out

digit = vertex_digit()
W = np.zeros((N_V, len(NAMES)))
I = {n: i for i, n in enumerate(NAMES)}

def ramp(s, j, width):
    return smooth(j - width, j + width, s)

for i in range(N_V):
    p = P[i:i + 1]
    d = digit[i]
    if d:
        c = THUMB if d == "thumb" else FINGERS[d]
        # arc length along the chain
        ds = [seg_dist(p, c[k], c[k + 1]) for k in range(3)]
        k = int(np.argmin([x[0][0] for x in ds]))
        lens = [np.linalg.norm(c[j + 1] - c[j]) for j in range(3)]
        s = sum(lens[:k]) + ds[k][1][0] * lens[k]
        if k == 0:  # allow negative arc length behind the knuckle
            ax = unit(c[1] - c[0]); s = min(s, float((p[0] - c[0]) @ ax) if ds[0][1][0] <= 0 else s)
        w1 = ramp(s, lens[0], .0075)
        w2 = ramp(s, lens[0] + lens[1], .006)
        base = ramp(s, 0.0 if d != "thumb" else .004, .014 if d != "thumb" else .012)
        W[i, I["hand"]] = 1 - base
        W[i, I[d + "1"]] = base * (1 - w1)
        W[i, I[d + "2"]] = base * w1 * (1 - w2)
        W[i, I[d + "3"]] = base * w1 * w2
    else:
        z = P[i, 2]
        fw = float(smooth(-.040, .022, z))  # hand -> forearm across the wrist
        W[i, I["forearm"]] = fw
        rest = 1 - fw
        infl = {}
        for f, c in FINGERS.items():
            ax = unit(c[1] - c[0])
            s = float((P[i] - c[0]) @ ax)
            radial = np.linalg.norm((P[i] - c[0]) - s * ax)
            infl[f + "1"] = float(smooth(-.014, .014, s) * (1 - smooth(.010, .022, radial)))
        # thenar eminence follows the thumb's metacarpal
        dt, tt = seg_dist(p, THUMB[0], THUMB[1])
        infl["thumb1"] = float((1 - smooth(.008, .034, dt[0])) * smooth(.0, .45, tt[0]))
        tot = sum(infl.values())
        if tot > 1:
            infl = {k: v / tot for k, v in infl.items()}; tot = 1
        for k, v in infl.items():
            W[i, I[k]] = rest * v
        W[i, I["hand"]] = rest * (1 - tot)

deg = np.bincount(edges.ravel(), minlength=N_V)[:, None]
def neighbour_mean(a):
    s = np.zeros_like(a)
    np.add.at(s, edges[:, 0], a[edges[:, 1]])
    np.add.at(s, edges[:, 1], a[edges[:, 0]])
    return s / deg
for _ in range(6):
    W = .5 * W + .5 * neighbour_mean(W)
# glTF keeps four influences per vertex
order = np.argsort(W, axis=1)[:, :-4]
np.put_along_axis(W, order, 0, axis=1)
W /= W.sum(1, keepdims=True)

for n in NAMES:
    g = low.vertex_groups.new(name=n)
    for i in np.nonzero(W[:, I[n]] > 1e-4)[0]:
        g.add([int(i)], float(W[i, I[n]]), "REPLACE")
low.parent = rig
mod = low.modifiers.new("Armature", "ARMATURE"); mod.object = rig

# ---------------------------------------------------------------- poses
def rot(axis, deg_):
    return np.array(Matrix.Rotation(math.radians(deg_), 3, Vector(axis)))

rest = {b.name: np.array(b.matrix_local) for b in arm.bones}
head = {b.name: np.array(b.head_local) for b in arm.bones}
parent = {b.name: (b.parent.name if b.parent else None) for b in arm.bones}

def fk(rots):
    """rots: bone -> 3x3 rotation in rest space about the bone head. Returns skin matrices."""
    M = {}
    for n in NAMES:  # parents are listed before children
        L = np.eye(4)
        if n in rots:
            L[:3, :3] = rots[n]
            L[:3, 3] = head[n] - rots[n] @ head[n]
        M[n] = (M[parent[n]] @ L) if parent[n] else L
    return M

def move(M, n, p):
    return M[n][:3, :3] @ p + M[n][:3, 3]

def finger_rots(f, mcp, pip, dip, spread):
    a, b, c, t, _ = FINGERS[f]
    out = {}
    fan = rot(PALM_N, -spread)  # +spread fans toward the thumb; applied before the curl
    for j, (p, q, ang) in enumerate([(a, b, mcp), (b, c, pip), (c, t, dip)]):
        d = unit(q - p)
        if j == 0:
            d = fan @ d
        r = rot(unit(np.cross(d, PALM_N)), ang)
        out[f + str(j + 1)] = r @ fan if j == 0 else r
    return out

def thumb_rots(x):
    flex, abd, twist, mcp, ip = x
    a, b, c, t, _ = THUMB
    d = unit(b - a)
    side = unit(np.cross(d, THUMB_N))
    out = {"thumb1": rot(d, twist) @ rot(unit(np.cross(d, side)), abd) @ rot(side, flex)}
    out["thumb2"] = rot(unit(np.cross(unit(c - b), THUMB_N)), mcp)
    out["thumb3"] = rot(unit(np.cross(unit(t - c), THUMB_N)), ip)
    return out

LIMITS = [(-25, 50), (-45, 45), (-60, 60), (-5, 70), (-10, 80)]

def solve_thumb(rots, targets, seed=0):
    """Random-restart search: put thumb joints near targets without entering fingers."""
    M = fk(rots)
    capsules = []
    for f, (a, b, c, t, r) in FINGERS.items():
        pts = [move(M, f + "1", a), move(M, f + "1", b), move(M, f + "2", c), move(M, f + "3", t)]
        capsules += [(pts[k], pts[k + 1], r) for k in range(3)]

    def cost(x):
        T = fk(dict(rots, **thumb_rots(x)))
        ip = move(T, "thumb2", THUMB[2]); tip = move(T, "thumb3", THUMB[3])
        mcp = move(T, "thumb1", THUMB[1])
        c = 0.0
        for key, pos, w in (("mcp", mcp, .3), ("ip", ip, 1.0), ("tip", tip, 1.0)):
            if key in targets:
                c += w * np.sum((pos - targets[key]) ** 2)
        samples = [(ip, .0105), (tip - (tip - ip) * .15, .0085), ((ip + tip) / 2, .0095), ((ip + mcp) / 2, .0115)]
        for p, pr in samples:
            for a, b, r in capsules:
                ab = b - a
                t = np.clip((p - a) @ ab / (ab @ ab), 0, 1)
                pen = (pr + r) * .93 - np.linalg.norm(p - a - t * ab)
                if pen > 0:
                    c += 8 * pen ** 2
        return c + 2e-9 * float(np.sum(np.square(x)))

    rng = np.random.default_rng(seed)
    lo = np.array([l for l, _ in LIMITS], float); hi = np.array([h for _, h in LIMITS], float)
    best = min((lo + (hi - lo) * rng.random(5) for _ in range(600)), key=cost)
    bc = cost(best)
    step = (hi - lo) * .12
    for it in range(1400):
        cand = np.clip(best + rng.normal(0, 1, 5) * step, lo, hi)
        cc = cost(cand)
        if cc < bc:
            best, bc = cand, cc
        if it % 200 == 199:
            step *= .65
    return best, bc

def finger_point(M, f, seg, t, out):
    """Point on a posed finger: segment 0..2, fraction t, pushed `out` metres off its dorsal side."""
    c = FINGERS[f]
    n = f + str(seg + 1)
    p = c[seg] + (c[seg + 1] - c[seg]) * t
    d = unit(c[seg + 1] - c[seg])
    dorsal = -unit(PALM_N - d * (PALM_N @ d))
    return move(M, n, p + dorsal * out)

OPEN = (-3, -6, -6)
CURL = {"index": (80, 112, 80), "middle": (83, 114, 80), "ring": (85, 114, 80), "pinky": (86, 112, 78)}
# fingers converge slightly when making a fist
CLOSE_SPREAD = {"index": -12, "middle": -4, "ring": 4, "pinky": 13}

def curl(f, k=1.0):
    return finger_rots(f, *[a * k for a in CURL[f]], CLOSE_SPREAD[f])

def build_pose(name):
    r = {}
    thumb_target = None
    if name == "paper":
        for f, s in zip(FINGERS, (3.5, 0.5, -2.0, -4.0)):
            r.update(finger_rots(f, *OPEN, s))
        x = (-4, 6, 0, 2, -6)
        r.update(thumb_rots(x))
        return r
    ext = {"rock": [], "scissors": ["index", "middle"], "thumbsUp": [],
           "point": ["index"], "rockOn": ["index", "pinky"], "middleFinger": ["middle"]}[name]
    spreads = {"index": 8, "middle": -7, "ring": -2, "pinky": -3}
    for f in FINGERS:
        if f in ext:
            s = spreads[f] if name in ("scissors", "rockOn") else 0
            r.update(finger_rots(f, *OPEN, s))
        else:
            r.update(curl(f))
    M = fk(r)
    if name == "thumbsUp":
        r.update(thumb_rots((-22, -18, -8, -4, -10)))
        return r
    if name == "rock":
        thumb_target = {"ip": finger_point(M, "index", 1, .55, .0185),
                        "tip": finger_point(M, "middle", 1, .45, .0180)}
    elif name in ("scissors", "point"):
        over = "ring" if name == "scissors" else "middle"
        thumb_target = {"ip": finger_point(M, over, 1, .05, .0185),
                        "tip": finger_point(M, over, 1, .75, .0175)}
    elif name == "rockOn":
        thumb_target = {"ip": finger_point(M, "middle", 1, .3, .0185),
                        "tip": finger_point(M, "ring", 1, .4, .0175)}
    else:
        thumb_target = {"ip": finger_point(M, "index", 1, .4, .0185),
                        "tip": finger_point(M, "index", 1, .9, .0180)}
    x, c = solve_thumb(r, thumb_target)
    print("thumb", name, np.round(x, 1), "cost %.2e" % c)
    r.update(thumb_rots(x))
    return r

POSES = ["rock", "paper", "scissors", "thumbsUp", "point", "rockOn", "middleFinger"]

# ---------------------------------------------------------------- corrective shapes
def mat_to_quat(R):
    q = Matrix(R.tolist()).to_quaternion(); q.normalize()
    return np.array(q)  # w x y z

def qmul(a, b):
    w1, x1, y1, z1 = a.T; w2, x2, y2, z2 = b.T
    return np.stack([w1*w2 - x1*x2 - y1*y2 - z1*z2, w1*x2 + x1*w2 + y1*z2 - z1*y2,
                     w1*y2 - x1*z2 + y1*w2 + z1*x2, w1*z2 + x1*y2 - y1*x2 + z1*w2], -1)

def corrected(rots):
    """Dual-quaternion skin the pose, add knuckle volume, return rest-space delta for LBS."""
    M = fk(rots)
    mats = np.stack([M[n] for n in NAMES])
    qr = np.stack([mat_to_quat(m[:3, :3]) for m in mats])
    t = np.concatenate([np.zeros((len(NAMES), 1)), mats[:, :3, 3]], 1)
    qd = .5 * qmul(t, qr)
    # antipodality: align every bone to each vertex's dominant bone
    dom = qr[np.argmax(W, 1)]
    sign = np.where(dom @ qr.T < 0, -1.0, 1.0)
    br = (W * sign) @ qr; bd = (W * sign) @ qd
    nrm = np.linalg.norm(br, axis=1, keepdims=True)
    br /= nrm; bd /= nrm
    conj = br * np.array([1, -1, -1, -1])
    trans = 2 * qmul(bd, conj)[:, 1:]
    w, u = br[:, :1], br[:, 1:]
    dq = P + 2 * np.cross(u, np.cross(u, P) + w * P) + trans

    lbsM = np.einsum("vb,bij->vij", W, mats)
    # posed normals to push knuckles along
    tmp = low.data.copy()
    tmp.vertices.foreach_set("co", dq.astype(np.float32).ravel()); tmp.update()
    nrm_v = np.empty(N_V * 3, np.float32); tmp.vertex_normals.foreach_get("vector", nrm_v)
    nrm_v = nrm_v.reshape(-1, 3)
    bpy.data.meshes.remove(tmp)

    bulge = np.zeros(N_V)
    chains = dict({k: v[:4] for k, v in FINGERS.items()}, thumb=THUMB[:4])
    for f, c in chains.items():
        for j in range(3):
            n = f + str(j + 1)
            if n not in rots:
                continue
            ang = math.acos(max(-1, min(1, (np.trace(rots[n]) - 1) / 2)))
            if f == "thumb" and j == 0:
                continue
            palm = THUMB_N if f == "thumb" else PALM_N
            d = unit(c[j + 1] - c[j])
            dorsal = -unit(palm - d * (palm @ d))
            at = c[j] + dorsal * (.0095 if j == 0 else .0062)
            dist2 = np.sum((P - at) ** 2, 1)
            r_, amp = ((.0085, .0034), (.0062, .0018), (.0048, .0010))[j]
            bulge += amp * min(ang / 1.6, 1) * np.exp(-dist2 / r_ ** 2)
    for f, c in FINGERS.items():
        ang = math.acos(max(-1, min(1, (np.trace(rots[f + "2"]) - 1) / 2)))
        k_ = min(ang / 1.8, 1)
        for n, a_, b_, t_, r_, amp in ((f + "1", c[0], c[1], .45, .011, .0038), (f + "2", c[1], c[2], .5, .0085, .0022)):
            at = a_ + (b_ - a_) * t_ + PALM_N * .008
            g_ = np.exp(-np.sum((P - at) ** 2, 1) / r_ ** 2)
            bulge += amp * k_ * g_
    target = dq + nrm_v * bulge[:, None]
    # curled fingers flatten against each other: widen sideways and draw together
    for f, shift in (("index", -.0016), ("middle", -.0002), ("ring", .0007), ("pinky", .0024)):
        ang = math.acos(max(-1, min(1, (np.trace(rots[f + "2"]) - 1) / 2)))
        k_ = min(ang / 1.8, 1) * W[:, [I[f + "1"], I[f + "2"], I[f + "3"]]].sum(1) ** 2
        target[:, 0] += k_ * (.0024 * np.clip(nrm_v[:, 0] * 1.4, -1, 1) + shift)
    # relax pinching where the joints folded hard
    moved = np.linalg.norm(dq - (np.einsum("vij,vj->vi", lbsM[:, :3, :3], P) + lbsM[:, :3, 3]), axis=1)
    k = smooth(.0008, .005, moved)[:, None] * .35
    for _ in range(3):
        target = target * (1 - k) + neighbour_mean(target) * k
    back = np.linalg.solve(lbsM[:, :3, :3], (target - lbsM[:, :3, 3])[..., None])[..., 0]
    return back - P

pose_rots = {n: build_pose(n) for n in POSES}
low.shape_key_add(name="Basis", from_mix=False)
for n in POSES:
    k = low.shape_key_add(name=n, from_mix=False)
    k.data.foreach_set("co", (P + corrected(pose_rots[n])).astype(np.float32).ravel())
    k.value = 0

# one single-key action per pose -> glTF animation clips the game reads quaternions from
rest3 = {b.name: b.matrix_local.to_3x3() for b in arm.bones}
rig.animation_data_create()
for n in POSES:
    act = bpy.data.actions.new(n)
    act.use_fake_user = True
    rig.animation_data.action = act
    for pb in rig.pose.bones:
        R = Matrix(pose_rots[n].get(pb.name, np.eye(3)).tolist())
        pb.rotation_mode = "QUATERNION"
        pb.rotation_quaternion = (rest3[pb.name].inverted() @ R @ rest3[pb.name]).to_quaternion()
        pb.keyframe_insert("rotation_quaternion", frame=1)
rig.animation_data.action = None
for pb in rig.pose.bones:
    pb.rotation_quaternion = (1, 0, 0, 0)

# ---------------------------------------------------------------- textures
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
import skin
skin.bake(high, OUT, dict(FINGERS=FINGERS, THUMB=THUMB, THUMB_N=THUMB_N))

# ---------------------------------------------------------------- export
bpy.data.objects.remove(high)
for p in low.data.polygons:
    p.use_smooth = True
low.data.materials.clear()
for a in [a.name for a in low.data.attributes if a.name.startswith(".sculpt") or a.name == "pin"]:
    low.data.attributes.remove(low.data.attributes[a])
bpy.ops.export_scene.gltf(
    filepath=os.path.join(OUT, "hand.glb"), export_format="GLB", export_yup=True,
    export_materials="NONE", export_animations=True, export_animation_mode="ACTIONS",
    export_force_sampling=False, export_optimize_animation_size=False,
    export_morph=True, export_morph_normal=True, export_morph_animation=False,
    export_try_sparse_sk=True, export_skins=True, export_apply=False)
print("verts", N_V, "glb", os.path.getsize(os.path.join(OUT, "hand.glb")))
