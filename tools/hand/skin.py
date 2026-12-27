"""Procedural skin textures, evaluated in 3D and written into the mesh's UV layout.

Writes skin_color.webp, skin_normal.webp, skin_orm.webp (R=nail, G=roughness, B=translucency),
rows top-to-bottom as glTF samples them.
"""
import bpy
import numpy as np, os

SIZE = 2048

def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)

def unit(v):
    return v / np.linalg.norm(v)

# ------------------------------------------------------------ rasterise
def rasterise(ob):
    me = ob.data
    me.calc_loop_triangles()
    nv = len(me.vertices); nt = len(me.loop_triangles)
    co = np.empty(nv * 3, np.float32); me.vertices.foreach_get("co", co); co = co.reshape(-1, 3)
    no = np.empty(nv * 3, np.float32); me.vertex_normals.foreach_get("vector", no); no = no.reshape(-1, 3)
    tv = np.empty(nt * 3, np.int32); me.loop_triangles.foreach_get("vertices", tv); tv = tv.reshape(-1, 3)
    tl = np.empty(nt * 3, np.int32); me.loop_triangles.foreach_get("loops", tl); tl = tl.reshape(-1, 3)
    uv = np.empty(len(me.loops) * 2, np.float32); me.uv_layers.active.uv.foreach_get("vector", uv)
    uv = uv.reshape(-1, 2) * SIZE - .5
    pos = np.zeros((SIZE, SIZE, 3), np.float32); nrm = np.zeros_like(pos)
    mask = np.zeros((SIZE, SIZE), bool)
    for t in range(nt):
        a, b, c = uv[tl[t]]
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c)).astype(int)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c)).astype(int)
        den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(den) < 1e-9:
            continue
        xs, ys = np.meshgrid(np.arange(max(x0, 0), min(x1 + 1, SIZE)), np.arange(max(y0, 0), min(y1 + 1, SIZE)))
        w0 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / den
        w1 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / den
        w2 = 1 - w0 - w1
        ins = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        if not ins.any():
            continue
        x, y = xs[ins], ys[ins]
        bc = np.stack([w0[ins], w1[ins], w2[ins]], 1)
        pos[y, x] = bc @ co[tv[t]]
        nrm[y, x] = bc @ no[tv[t]]
        mask[y, x] = True
    return pos, nrm, mask

# ------------------------------------------------------------ noise
def hsh(ix, iy, iz, seed):
    h = (ix.astype(np.uint32) * np.uint32(374761393) + iy.astype(np.uint32) * np.uint32(668265263)
         + iz.astype(np.uint32) * np.uint32(2147483647) + np.uint32(seed * 1274126177 & 0xffffffff))
    h = (h ^ (h >> np.uint32(13))) * np.uint32(1274126177)
    h = h ^ (h >> np.uint32(16))
    return (h & np.uint32(0xffffff)).astype(np.float32) / np.float32(0xffffff)

def vnoise(p, size, seed):
    q = p / size
    i = np.floor(q).astype(np.int64); f = q - i
    f = (f * f * (3 - 2 * f)).astype(np.float32)
    out = 0
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                w = (f[:, 0] if dx else 1 - f[:, 0]) * (f[:, 1] if dy else 1 - f[:, 1]) * (f[:, 2] if dz else 1 - f[:, 2])
                out = out + w * hsh(i[:, 0] + dx, i[:, 1] + dy, i[:, 2] + dz, seed)
    return out * 2 - 1

def fbm(p, size, seed, octaves=3):
    s, a, tot = 0, 1.0, 0
    for o in range(octaves):
        s = s + a * vnoise(p, size / 2 ** o, seed + o); tot += a; a *= .55
    return s / tot

def worley(p, size, seed):
    """F1 and F2 distances in cell units."""
    q = (p / size).astype(np.float32)
    i = np.floor(q).astype(np.int64)
    f1 = np.full(len(p), 9, np.float32); f2 = f1.copy()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                c = i + np.array([dx, dy, dz])
                d2 = 0
                for k in range(3):
                    d2 = d2 + (c[:, k] + hsh(c[:, 0], c[:, 1], c[:, 2], seed + 7 * k + 1) - q[:, k]) ** 2
                d = np.sqrt(d2)
                closer = d < f1
                f2 = np.where(closer, f1, np.minimum(f2, d))
                f1 = np.where(closer, d, f1)
    return f1, f2

def poly_dist(p, pts):
    """Distance to a polyline and normalised position along it."""
    best = np.full(len(p), 1e9); along = np.zeros(len(p))
    lens = [np.linalg.norm(b - a) for a, b in zip(pts, pts[1:])]
    total = sum(lens); run = 0
    for (a, b), L in zip(zip(pts, pts[1:]), lens):
        ab = b - a
        t = np.clip((p - a) @ ab / (ab @ ab), 0, 1)
        d = np.linalg.norm(p - a - t[:, None] * ab, axis=1)
        m = d < best
        along = np.where(m, (run + t * L) / total, along); best = np.where(m, d, best)
        run += L
    return best, along

# ------------------------------------------------------------ the skin
def shade(P, N, J):
    n = len(P)
    FINGERS, THUMB, THUMB_N = J["FINGERS"], J["THUMB"], J["THUMB_N"]
    PALM_N = np.array([0, 1, 0.])
    mm = .001
    V = lambda *a: np.array(a, float)

    warp = np.stack([fbm(P, 6 * mm, s, 3) for s in (11, 23, 37)], 1)
    Pw = P + warp * 1.0 * mm
    wobble = fbm(P, 2.4 * mm, 71, 3)

    face = N @ PALM_N
    palmar = smooth(-.25, .55, face)
    dorsal = smooth(-.25, .55, -face)

    height = np.zeros(n)       # metres
    crease = np.zeros(n)       # 0..1, darkens and roughens
    red = np.zeros(n)
    nail = np.zeros(n); lunula = np.zeros(n); free = np.zeros(n); fold = np.zeros(n)
    finger_skin = np.zeros(n)

    def line(dist, width):
        return np.exp(-(dist / width) ** 2)

    chains = dict({k: v for k, v in FINGERS.items()}, thumb=THUMB)
    dists = {}
    for name, c in chains.items():
        dists[name] = np.min([poly_dist(P, [c[i], c[i + 1]])[0] for i in range(3)], axis=0)
    nearest = np.min(np.stack(list(dists.values())), axis=0)

    for name, c in chains.items():
        r = c[4]
        own = (dists[name] <= nearest + 1e-6) & (dists[name] < r * 1.9)
        idx = np.nonzero(own)[0]
        p, nm = P[idx], N[idx]
        palm = THUMB_N if name == "thumb" else PALM_N
        wb = wobble[idx]
        lens = [np.linalg.norm(c[i + 1] - c[i]) for i in range(3)]
        segs = [poly_dist(p, [c[i], c[i + 1]]) for i in range(3)]
        k = np.argmin(np.stack([s[0] for s in segs]), axis=0)
        ax = np.stack([unit(c[i + 1] - c[i]) for i in range(3)])[k]
        base = np.stack([c[i] for i in range(3)])[k]
        s = np.array([0, lens[0], lens[0] + lens[1]])[k] + np.sum((p - base) * ax, axis=1)
        pm = nm @ palm
        palm_m = smooth(.0, .55, pm); dors_m = smooth(.0, .55, -pm)
        on_finger = smooth(.012, .022, s) if name != "thumb" else smooth(.030, .040, s)
        finger_skin[idx] = np.maximum(finger_skin[idx], on_finger)
        d_lat = unit(np.cross(unit(c[3] - c[2]), palm))
        lat = (p - c[2]) @ d_lat

        j1, j2 = lens[0], lens[0] + lens[1]
        total = j2 + lens[2]
        # palmar flexion creases
        base_crease = [] if name == "thumb" else [(.0120, .85), (.0153, .5)]
        for at, depth in base_crease + [(j1 - .0012, 1.0), (j1 + .0016, .7), (j2, .8)] + ([(.002, .6)] if name == "thumb" else []):
            l = line(s - at - wb * .7 * mm - (lat ** 2) * 12, .42 * mm) * palm_m
            height[idx] -= .30 * mm * depth * l
            crease[idx] = np.maximum(crease[idx], l * depth)
        # dorsal knuckle folds: several short wavy transverse lines
        for jt, spread, depth, count in ((j1, 4.6 * mm, 1.0, 6), (j2, 2.8 * mm, .7, 4)):
            zone = dors_m * np.exp(-((s - jt) / (spread * 1.25)) ** 2)
            for q in range(count):
                off = (q / (count - 1) - .5) * 2 * spread
                bend = off / spread * (lat ** 2) * 55  # lines arc around the joint
                l = line(s - jt - off - bend - wb * 1.05 * mm, .30 * mm) * zone
                l *= smooth(-.5, .1, vnoise(p, 3.2 * mm, 90 + q))  # broken, not ringed
                height[idx] -= .22 * mm * depth * l
                crease[idx] = np.maximum(crease[idx], .55 * depth * l)
            height[idx] += .25 * mm * depth * zone
            red[idx] += .6 * depth * zone
        red[idx] += .55 * smooth(total - .016, total - .004, s) * (1 - .4 * dors_m)

        # nail
        tip_ax = unit(c[3] - c[2])
        up = -unit(palm - tip_ax * (palm @ tip_ax))
        thumb = name == "thumb"
        L = (16.5 if thumb else 13.2 if name != "pinky" else 11.2) * mm
        wdt = (13.8 if thumb else 10.8 if name != "pinky" else 9.0) * mm
        centre = c[3] - tip_ax * (L * .5 + 1.8 * mm)
        a = (p - centre) @ tip_ax
        b = (p - centre) @ d_lat
        q = (np.abs(a / (L / 2)) ** 2.6 + np.abs(b / (wdt / 2)) ** 2.6) ** (1 / 2.6)
        q = np.where(a > 0, np.abs(b / (wdt / 2)) ** 2.6 + np.abs(a / (L / 2 * 1.12)) ** 2.6, q ** 2.6) ** (1 / 2.6)
        facing = smooth(.05, .45, nm @ up)
        m = (1 - smooth(.94, 1.02, q)) * facing
        nail[idx] = np.maximum(nail[idx], m)
        lun = m * (1 - smooth(.85, 1.1, np.hypot((a + L * .52) / (L * .22), b / (wdt * .36))))
        lunula[idx] = np.maximum(lunula[idx], lun)
        fe = m * smooth(L * .36, L * .45, a - (b ** 2) * 55)
        free[idx] = np.maximum(free[idx], fe)
        ring = np.exp(-((q - 1.12) / .11) ** 2) * facing * smooth(L * .48, L * .25, a)
        fold[idx] = np.maximum(fold[idx], ring)
        groove = np.exp(-((q - 1.0) / .045) ** 2) * facing
        dome = np.clip(1 - (b / (wdt / 2)) ** 2, 0, 1)
        height[idx] += m * (.30 * mm + .55 * mm * dome) + .28 * mm * ring - .28 * mm * groove
        height[idx] += m * .008 * mm * np.sin(b / (.75 * mm) + wb * 2)  # faint ridges

    # ---- palm lines (projected on the palmar face, thumb side = +x)
    pal = np.nonzero((palmar > 0) & (P[:, 2] > -.125) & (P[:, 2] < .03))[0]
    flat = Pw[pal] * np.array([1, 0, 1])
    def pl(*pts):
        return [V(x, 0, z) for x, z in pts]
    for pts, depth, width in (
        (pl((-.043, -.082), (-.026, -.086), (-.006, -.087), (.010, -.094), (.018, -.108)), 1.0, .55),
        (pl((.034, -.080), (.016, -.076), (-.004, -.070), (-.020, -.062), (-.031, -.050)), .9, .55),
        (pl((.034, -.080), (.022, -.070), (.012, -.055), (.009, -.040), (.012, -.022), (.017, -.012)), 1.0, .6),
        (pl((-.002, -.022), (.000, -.045), (.004, -.066)), .4, .4),
        (pl((-.030, -.016), (-.008, -.011), (.012, -.012), (.028, -.018)), .7, .5),
        (pl((-.030, -.006), (-.006, -.001), (.014, -.002), (.028, -.008)), .5, .45),
    ):
        d, t = poly_dist(flat, pts)
        taper = smooth(0, .12, t) * smooth(1, .85, t)
        l = line(d, width * mm) * palmar[pal] * (.35 + .65 * taper)
        height[pal] -= .38 * mm * depth * l
        crease[pal] = np.maximum(crease[pal], l * depth)
    heel = lambda cx, cz, r: np.exp(-(((P[:, 0] - cx) ** 2 + (P[:, 2] - cz) ** 2) / r ** 2)) * palmar
    red += .8 * heel(.026, -.045, .022) + .8 * heel(-.022, -.04, .022) + .35 * heel(.0, -.092, .045)

    # ---- tendons and veins on the back of the hand
    back = np.nonzero((dorsal > 0) & (P[:, 2] > -.10) & (P[:, 2] < .12))[0]
    pb = (Pw[back] + warp[back] * 1.8 * mm) * np.array([1, 0, 1])
    wrist_pt = V(.002, 0, -.004)
    for name, c in FINGERS.items():
        d, t = poly_dist(pb, [V(c[0][0], 0, c[0][2] - .004), wrist_pt * .6 + V(c[0][0], 0, c[0][2]) * .4, wrist_pt])
        l = np.exp(-(d / (2.4 * mm)) ** 2) * dorsal[back] * smooth(1, .45, t)
        height[back] += .34 * mm * l * smooth(.0, .15, t)
    vein = np.zeros(n)
    for pts, w in (
        (pl((.022, -.078), (.013, -.052), (.018, -.026), (.008, .006), (.015, .045), (.008, .09)), 2.6),
        (pl((-.018, -.076), (-.007, -.055), (-.014, -.030), (-.002, -.004), (-.012, .040), (-.006, .10)), 2.3),
        (pl((.013, -.052), (.001, -.042), (-.014, -.030)), 1.7),
    ):
        d, t = poly_dist(pb, pts)
        l = np.exp(-(d / (w * mm)) ** 2) * dorsal[back] * smooth(0, .15, t)
        vein[back] = np.maximum(vein[back], l)
    vein *= smooth(-.45, .5, fbm(P, 14 * mm, 131, 2))  # surfaces and sinks
    height += .30 * mm * vein

    for c in FINGERS.values():  # knuckle redness at the MCP row
        g = np.exp(-np.sum((P - c[0] + PALM_N * .011) ** 2, 1) / (.0075 ** 2)) * dorsal
        red += .6 * g

    # ---- micro relief: polygonal skin furrows, pores, palm grain
    skin_m = 1 - nail
    f1, f2 = worley(Pw, 1.35 * mm, 3)
    furrow = (1 - smooth(.0, .16, f2 - f1))
    height -= skin_m * (.055 * mm * furrow * (.45 + .55 * dorsal))
    g1, g2 = worley(Pw, .62 * mm, 5)
    height -= skin_m * (.022 * mm * (1 - smooth(.0, .22, g2 - g1)))
    h1, _ = worley(P, 1.9 * mm, 9)
    pore = np.exp(-(h1 / .17) ** 2)
    height -= skin_m * dorsal * .075 * mm * pore
    height += skin_m * (.07 * mm * fbm(P, 3.0 * mm, 101, 3) + .16 * mm * fbm(P, 11 * mm, 105, 2))

    # ---- colour (sRGB 0..255)
    def mix(a, b, t):
        return a + (np.array(b, float) - a) * np.clip(t, 0, 1)[:, None]
    col = np.tile(np.array([190, 138, 111.]), (n, 1))
    col = mix(col, (214, 160, 136), palmar)
    big = fbm(P, 16 * mm, 201, 3); med = fbm(P, 5 * mm, 207, 3); small = fbm(P, 1.6 * mm, 213, 2)
    col = mix(col, (188, 108, 92), smooth(.02, .55, big) * .42)
    col = mix(col, (196, 152, 108), smooth(.05, .55, -big) * .38)
    col = mix(col, (170, 116, 92), smooth(.1, .6, med) * .3)
    col = mix(col, (226, 172, 148), smooth(.15, .65, -med) * .28)
    col *= (1 + .055 * small)[:, None]
    col = mix(col, (184, 96, 88), red * .46)
    col = mix(col, (146, 124, 118), vein * .26)
    col = mix(col, (150, 92, 76), crease * .42)
    col = mix(col, (150, 100, 80), furrow * .13 * dorsal)
    col = mix(col, (140, 88, 68), pore * .28 * dorsal)
    k1, _ = worley(P, 8.5 * mm, 41)
    col = mix(col, (139, 90, 68), (1 - smooth(.04, .09, k1)) * dorsal * .45 * (1 - finger_skin))  # freckles
    col = mix(col, (196, 124, 110), fold * .45)
    nail_col = mix(np.tile(np.array([197, 122, 112.]), (n, 1)), (222, 176, 164), lunula * .8)
    nail_col = mix(nail_col, (219, 197, 178), free * .85)
    nail_col *= (1 + .04 * fbm(P * np.array([4, 4, 1]), 5 * mm, 301, 2))[:, None]
    col = col + (nail_col - col) * np.clip(nail, 0, 1)[:, None]

    rough = .50 + .07 * fbm(P, 4 * mm, 401, 3) + .07 * palmar + .10 * crease + .08 * furrow * dorsal - .05 * red
    rough = rough * (1 - nail) + (.34 + .05 * small) * nail
    thick = np.clip(.3 + .7 * finger_skin, 0, 1) * (1 - .7 * smooth(-.005, .06, P[:, 2]))
    return (np.clip(col, 0, 255) / 255, height,
            np.stack([nail, np.clip(rough, .05, 1), thick], 1))

def dilate(img, mask, steps=10):
    img = img.copy(); mask = mask.copy()
    for _ in range(steps):
        for axis, shift in ((0, 1), (0, -1), (1, 1), (1, -1)):
            src = np.roll(img, shift, axis); sm = np.roll(mask, shift, axis)
            take = sm & ~mask
            img[take] = src[take]; mask |= take
    return img, mask

def save_webp(path, rgb, quality):
    """rgb: uint8 rows top-to-bottom; values are stored as they are (no colour management)."""
    h, w = rgb.shape[:2]
    img = bpy.data.images.new("tex", w, h, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    rgba = np.ones((h, w, 4), np.float32)
    rgba[..., :3] = rgb[::-1] / 255.0  # Blender stores bottom row first
    img.pixels.foreach_set(rgba.ravel())
    img.filepath_raw, img.file_format = path, "WEBP"
    img.save(quality=quality)
    bpy.data.images.remove(img)

def bake(ob, out, joints):
    pos, nrm, mask = rasterise(ob)
    P = pos[mask].astype(float); N = nrm[mask].astype(float)
    N /= np.linalg.norm(N, axis=1, keepdims=True)
    col = np.zeros((len(P), 3)); h = np.zeros(len(P)); orm = np.zeros((len(P), 3))
    for i in range(0, len(P), 400000):
        s = slice(i, i + 400000)
        col[s], h[s], orm[s] = shade(P[s], N[s], joints)

    def plane(v):
        a = np.zeros((SIZE, SIZE) + v.shape[1:], np.float32); a[mask] = v
        return dilate(a, mask)[0]
    C, H, O, Pm = plane(col), plane(h), plane(orm), plane(P)
    # tangent-space normal from the height field, scaled by each texel's world size
    du = np.linalg.norm(np.roll(Pm, -1, 1) - np.roll(Pm, 1, 1), axis=2) / 2
    dv = np.linalg.norm(np.roll(Pm, -1, 0) - np.roll(Pm, 1, 0), axis=2) / 2
    floor = .05e-3
    sx = (np.roll(H, -1, 1) - np.roll(H, 1, 1)) / 2 / np.maximum(du, floor)
    sy = (np.roll(H, -1, 0) - np.roll(H, 1, 0)) / 2 / np.maximum(dv, floor)
    sx = np.clip(sx, -1.6, 1.6); sy = np.clip(sy, -1.6, 1.6)
    nm = np.stack([-sx, -sy, np.ones_like(sx)], 2)
    nm /= np.linalg.norm(nm, axis=2, keepdims=True)
    for name, a, quality in (("color", C, 90), ("normal", nm * .5 + .5, 92), ("orm", O[::2, ::2], 85)):
        rgb = (np.clip(a[::-1], 0, 1) * 255 + .5).astype(np.uint8)
        save_webp(os.path.join(out, "skin_%s.webp" % name), rgb, quality)
    print("baked", mask.sum(), "texels")
