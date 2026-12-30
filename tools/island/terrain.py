"""Heightmap for a long, thin, mountain-spined island (1 cell = 1 block).

A curved spine sets the uplift, a real DEM (Moskenesoya, Lofoten) decides where along it the peaks and passes go, and a
stream-power landscape-evolution model erodes it. Bands of hard rock cross the island. The sea then cuts the coast back
into cliffs, fastest where the rock is soft and the swell hits it, which leaves the bands as headlands. Joints split
those, going outwards, into caves, arches, stacks and stumps.
"""
import heapq, sys
import numpy as np, numba as nb
from scipy import ndimage as ndi

W, H, SEA, DEEP = 1536, 1024, 192, 40      # DEEP: blocks of water over the open sea floor
# Heights here count from the bottom of the world. In the game that is y BOTTOM, chosen so that the top water block (SEA) is y -64:
# superflat worlds always take y -63 for sea level, and fish, rain and snow depend on it.
BOTTOM = -256
PEAK = 250                                 # summit height above the sea


# ---- noise ---------------------------------------------------------------------------------------------------
def noise(shape, period, seed):
    """Smooth value noise in about [-1, 1]."""
    rng = np.random.default_rng(seed)
    g = rng.standard_normal((int(shape[0] / period) + 6, int(shape[1] / period) + 6))
    z, x = np.meshgrid(np.arange(shape[0]) / period + 2, np.arange(shape[1]) / period + 2, indexing='ij')
    n = ndi.map_coordinates(g, [z, x], order=3)
    return n / (n.std() * 2 + 1e-9)


def fbm(shape, period, seed, octaves=4, gain=.5):
    return sum(noise(shape, max(period / 2 ** o, 1.5), seed + 101 * o) * gain ** o for o in range(octaves))


def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


# ---- erosion -------------------------------------------------------------------------------------------------
@nb.njit(cache=True)
def flow(h, sea, jitter):
    """Priority-flood from base level: receivers and an upstream-last order, with depressions routed through."""
    Hh, Ww = h.shape; n = Hh * Ww
    rec = np.full(n, -1, np.int32); order = np.empty(n, np.int32); k = 0
    done = np.zeros(n, np.uint8); f = h.ravel().copy(); r = h.ravel(); s = sea.ravel()
    q = [(0.0, 0)]; q.pop()
    dz = (-1, 1, 0, 0, -1, -1, 1, 1); dx = (0, 0, -1, 1, -1, 1, -1, 1)
    for c in range(n):
        if s[c]: done[c] = 1
    for i in range(1, Hh - 1):
        for j in range(1, Ww - 1):
            c = i * Ww + j
            if s[c] and not (s[c - 1] and s[c + 1] and s[c - Ww] and s[c + Ww]):
                heapq.heappush(q, (f[c], c)); rec[c] = c
    while q:
        v, c = heapq.heappop(q); i, j = c // Ww, c % Ww
        order[k] = c; k += 1
        for d in range(8):
            e = (i + dz[d]) * Ww + j + dx[d]
            if not done[e]:
                done[e] = 1; f[e] = max(f[e], v + 1e-4); rec[e] = c; heapq.heappush(q, (f[e], e))
    # steepest descent on the filled surface (randomised a little: hides the 45 degree grid)
    for m in range(k):
        c = order[m]
        if rec[c] == c: continue
        i, j = c // Ww, c % Ww; best = 0.0
        for d in range(8):
            e = (i + dz[d]) * Ww + j + dx[d]
            g = (f[c] - f[e]) / (1.0 if d < 4 else 1.41421356) * (1 - jitter * np.random.random())
            if g > best: best = g; rec[c] = e
    return rec, order[:k], f


@nb.njit(cache=True)
def accumulate(rec, order, cell, n):
    a = np.zeros(n)
    for c in order: a[c] = cell
    for m in range(len(order) - 1, -1, -1):
        c = order[m]
        if rec[c] != c: a[rec[c]] += a[c]
    return a


@nb.njit(cache=True)
def incise(h, rec, order, area, kdt, m, cell, smax):
    """Implicit stream power (n=1), then cap slopes at the angle of repose/rock strength."""
    r = h.ravel(); kk = kdt.ravel(); sm = smax.ravel(); W = h.shape[1]
    for c in order:
        e = rec[c]
        if e == c: continue
        dist = cell * (1.0 if (abs(c - e) == 1 or abs(c - e) == W) else 1.41421356)
        fac = kk[c] * area[c] ** m / dist
        if r[c] > r[e]:
            r[c] = (r[c] + fac * r[e]) / (1 + fac)
        r[c] = min(r[c], r[e] + sm[c] * dist)


@nb.njit(cache=True)
def seed_rng(s): np.random.seed(s)


def evolve(h, sea, uplift, k, smax, steps, dt, cell, diffusion, m=.5):
    for _ in range(steps):
        h = np.where(sea, h, h + uplift * dt)
        rec, order, _f = flow(h, sea, .35)
        area = accumulate(rec, order, cell * cell, h.size)
        h = h.copy(); incise(h, rec, order, area, k * dt, m, cell, smax)
        # soil creep: rounds spurs and valley floors, strongest on the low ground (diffusion is a per-cell weight)
        h = np.where(sea, h, h + diffusion * (ndi.gaussian_filter(h, 1.2) - h))
    return h


@nb.njit(cache=True)
def droplets(h, count, seed, inertia=.12, capacity=1.6, erode=.22, settle=.25, evaporate=.02, life=48):
    """Rain: each drop runs downhill picking up and dropping sediment. Adds the irregular gullies and fans that the
    large-scale model is too tidy to make."""
    np.random.seed(seed); H_, W_ = h.shape
    for _ in range(count):
        x, z = np.random.random() * (W_ - 3) + 1, np.random.random() * (H_ - 3) + 1
        if h[int(z), int(x)] <= 0: continue
        vx = vz = 0.0; speed = 1.0; water = 1.0; load = 0.0
        for _s in range(life):
            i, j = int(z), int(x); f, e = z - i, x - j
            a, b, c, d = h[i, j], h[i, j + 1], h[i + 1, j], h[i + 1, j + 1]
            gx = (b - a) * (1 - f) + (d - c) * f; gz = (c - a) * (1 - e) + (d - b) * e
            y = (a * (1 - e) + b * e) * (1 - f) + (c * (1 - e) + d * e) * f
            vx = vx * inertia - gx * (1 - inertia); vz = vz * inertia - gz * (1 - inertia); n = np.hypot(vx, vz)
            if n < 1e-6: break
            vx /= n; vz /= n; x += vx; z += vz
            if x < 1 or z < 1 or x >= W_ - 2 or z >= H_ - 2: break
            k, l = int(z), int(x); p, q = z - k, x - l
            dy = (h[k, l] * (1 - q) + h[k, l + 1] * q) * (1 - p) + (h[k + 1, l] * (1 - q) + h[k + 1, l + 1] * q) * p - y
            cap = max(-dy, .02) * min(speed, 3.0) * water * capacity
            if load > cap or dy > 0:
                m = min(dy, load) if dy > 0 else (load - cap) * settle
                load -= m
            else:
                m = -min((cap - load) * erode, -dy); load -= m
            h[i, j] += m * (1 - e) * (1 - f); h[i, j + 1] += m * e * (1 - f); h[i + 1, j] += m * (1 - e) * f; h[i + 1, j + 1] += m * e * f
            if h[int(z), int(x)] <= 0: break
            speed = np.sqrt(max(speed * speed - dy * 2, .01)); water *= 1 - evaporate


def roughen(h, sea, calm, seed):
    """Breaks up the clean slopes: bent ridgelines, rain gullies, and crags where the rock is steep. calm: 0..1 mask."""
    shape = h.shape; z, x = np.mgrid[0:shape[0], 0:shape[1]].astype(float); keep = 1 - calm
    wx, wz = (keep * (7 * fbm(shape, 46, seed + k, 3) + 2.2 * fbm(shape, 11, seed + k + 9, 2)) for k in (500, 520))
    w = ndi.map_coordinates(h, [z + wz, x + wx], order=1)
    h = np.where(sea, 0, np.where(w <= 0, np.minimum(h, 1.), w))
    r = h.copy(); droplets(r, int(.9 * (~sea).sum() / (~sea).mean()), seed + 540)
    h = np.where(sea, 0, h + (r - h) * (.2 + .5 * keep))
    gz, gx = np.gradient(ndi.gaussian_filter(h, 2.5)); steep = smooth(.7, 1.7, np.hypot(gx, gz)) * keep * smooth(6, 26, h)
    patchy = smooth(-.9, .7, fbm(shape, 70, seed + 550, 2))                      # some faces stay cleaner than others
    crag = lambda p, k: 1 - 2.2 * np.abs(fbm(shape, p, seed + k, 2))             # ridged: sharp ribs, rounded hollows
    h = h + steep * (.3 + .7 * patchy) * (3.8 * crag(30, 560) + 1.7 * crag(13, 570) + .6 * noise(shape, 5, seed + 580))
    # harder and softer beds: short walls and benches, warped and broken so that they never read as contour lines
    bed = 15 + 5 * fbm(shape, 90, seed + 585, 2); at = h + 14 * fbm(shape, 120, seed + 586, 2) + 7 * fbm(shape, 20, seed + 587, 3)
    h = h + .15 * bed * np.sin(2 * np.pi * at / bed) * steep * smooth(-.5, .6, fbm(shape, 48, seed + 588, 3)) + steep * 1.3 * noise(shape, 4, seed + 589)
    mid = ndi.median_filter(h, 3)                                                # no lone one-block needles or pits
    h = np.clip(h, mid - 1.5, mid + 1.5); mid = ndi.median_filter(h, 7)
    return np.where(sea, 0, np.clip(h, mid - 9, mid + 5))


# ---- the island ----------------------------------------------------------------------------------------------
def spine():
    """Control points (x, z, half width): asymmetric and curved, with a narrow waist and a long tail."""
    p = np.array([[262, 640, 38], [330, 606, 82], [430, 560, 128], [540, 500, 158], [650, 470, 150], [745, 486, 112],
                  [830, 522, 118], [930, 548, 160], [1030, 526, 150], [1120, 474, 112], [1200, 430, 78], [1276, 404, 40]], float)
    from scipy.interpolate import CubicSpline
    t = np.linspace(0, 1, 1200); s = CubicSpline(np.linspace(0, 1, len(p)), p)(t)
    s[:, 2] *= 1 + (WIDTH - 1) * smooth(0, .15, t) * smooth(1, .85, t)
    return s


def spine_coords(shape, cell, seed):
    s = spine(); z, x = np.mgrid[0:shape[0], 0:shape[1]] * float(cell)
    from scipy.spatial import cKDTree
    wx = fbm(shape, 170 / cell, seed, 4) * 26; wz = fbm(shape, 170 / cell, seed + 7, 4) * 26
    d, i = cKDTree(s[:, :2]).query(np.stack([x + wx, z + wz], -1))
    t = np.gradient(s[:, 0]), np.gradient(s[:, 1])
    side = np.sign((z + wz - s[i, 1]) * t[0][i] - (x + wx - s[i, 0]) * t[1][i])
    return i / (len(s) - 1), d * side, s[i, 2]


def real_dem(path, u, d):
    """Samples the DEM in spine coordinates: u along the ridge, d across it."""
    f = np.load(path); dem = np.maximum(f['h'], 0); res = float(f['res'])
    a, b = np.array([2215., 330.]), np.array([1130., 790.])  # (row, col) of the southern tip and the north end
    n = np.array([b[1] - a[1], -(b[0] - a[0])]); n /= np.linalg.norm(n)
    off = d * 14.0 / res  # 14 m per block across the ridge
    r = a[0] + (b[0] - a[0]) * u - n[0] * off; c = a[1] + (b[1] - a[1]) * u - n[1] * off
    return ndi.map_coordinates(ndi.gaussian_filter(dem, 2), [r, c], order=1) / 900.


# Landing places, the only breaks in the cliffs: a crescent bay with a small flat behind its beach.
# (position along the spine, side, offset from the spine, half length, half width, bay radius). Side -1 is north, +1 south.
PLAINS = [(.215, 1, .66, 32, 24, 44), (.345, -1, .70, 34, 24, 46), (.50, 1, .72, 32, 22, 46), (.71, 1, .70, 42, 28, 52), (.80, -1, .64, 34, 22, 46)]
SUMMITS = [(.10, 0, .8, 50), (.22, 4, .6, 48), (.37, -8, 1.5, 70), (.47, 6, .5, 48), (.56, 34, 1.5, 54), (.665, -14, 1.1, 56), (.775, 4, 1.35, 66), (.89, 0, .8, 50)]  # (u, d, strength, radius)
WIDTH = 1.12   # widens the middle of the island; the tips, and so the length, stay put
PLATEAU = dict(u=.61, d=-14, a=70, b=48, level=168)  # level: height above the pre-drowning base
STRIKE, BAND, JOINT, REACH, SWELL = 68, 108, 21, .60, (-.80, .60)   # direction the hard bands run (degrees from east), their spacing, that of the joints, how far they first stuck out, where the swell comes from (x, z)


def geology(shape, cell, seed):
    """Hard bands 0..1 (dykes and tough beds, all running the same way) and the distance to the nearest joint across them."""
    z, x = np.mgrid[0:shape[0], 0:shape[1]] * float(cell); a = np.radians(STRIKE)
    along = x * np.cos(a) - z * np.sin(a); across = x * np.sin(a) + z * np.cos(a)
    q = (across + 20 * fbm(shape, 240 / cell, seed + 600, 3)) / BAND + .30 * np.sin(across / 97. + 1)
    off = np.abs(q - np.round(q)) * BAND
    half = 13 + 4 * fbm(shape, 160 / cell, seed + 610, 2)
    j = (along + 7 * fbm(shape, 60 / cell, seed + 620, 2)) / JOINT + .22 * np.sin(along / 31.)
    return smooth(half + 4, half - 5, off), np.abs(j - np.round(j)) * JOINT


def plains(u, d, hw, cell, seed):
    """Weight 0..1 of the nearest plain, and its index."""
    w = np.zeros(u.shape); idx = np.zeros(u.shape, int); join = np.zeros(u.shape); bay = np.zeros(u.shape)
    wob = .40 * fbm(u.shape, 60 / cell, seed + 300, 3)
    for i, (u0, side, off, a, b, br) in enumerate(PLAINS):
        r = np.hypot((u - u0) * 1040 / a, (d - side * hw * off) / b) + wob
        v = smooth(1.3, .8, r); idx = np.where(v > w, i, idx); w = np.maximum(w, v)
        inner = d * side < hw * off                                # reaches further inland, to meet the mountain's foot
        r = np.hypot((u - u0) * 1040 / a, (d - side * hw * off) / np.where(inner, b * 2.6, b)) + wob
        join = np.maximum(join, smooth(1.12, .85, r))
        r = np.hypot((u - u0) * 1040, d - side * (hw * off + b * .8 + br * .75)) / br + .5 * wob
        bay = np.maximum(bay, smooth(1.15, .8, r))
    return w * (1 - bay), idx, join * (1 - bay), bay


def plateau(u, d, cell, seed):
    """Signed distance-like field in blocks: positive inside the plateau rim."""
    p = PLATEAU
    r = np.hypot((u - p['u']) * 1040 / p['a'], (d - p['d']) / p['b'])
    return (1 - r) * p['b'] + 15 * fbm(u.shape, 52 / cell, seed + 310, 4)


def build(dem_path, seed=52, k=.2, up=12., widen=1.25, steep=3.1, gentle=1.6, steps=(110, 45, 14), foot=.6, cap=3., soft=.45):
    """Returns height above the pre-drowning base level, and the sea mask."""
    seed_rng(seed); h = None
    for cell, n_steps in zip((4, 2, 1), steps):
        shape = (H // cell, W // cell)
        u, d, hw = spine_coords(shape, cell, seed)
        q = np.abs(d) / (hw * widen) + .20 * fbm(shape, 190 / cell, seed + 31, 3)
        band, _joint = geology(shape, cell, seed)
        low, _i, _j, bay = plains(u, d, hw, cell, seed); rim = plateau(u, d, cell, seed); top = smooth(-6, 6, rim)
        q = q - REACH * np.clip(.75 + 1.0 * fbm(shape, 130 / cell, seed + 605, 2), .1, 1.6) * band * smooth(.5, 1, q) * smooth(0, .12, u) * smooth(1, .88, u) - .5 * low; q = q + (1.6 - q) * smooth(.5, .9, bay)  # headlands stay, the bay is cut in between
        sea = q > 1
        real = ndi.gaussian_filter(real_dem(dem_path, u, d), 8 / cell)
        ends = smooth(0, .2, u) * smooth(1, .82, u)
        lift = (1 - smooth(0, 1.05, q)) ** .8 * (.35 + .65 * ends)
        lift *= (.25 + 1.5 * real) * (1 + .3 * fbm(shape, 90 / cell, seed + 50, 2))
        lift *= .55 + sum(k * np.exp(-(((u - u0) * 1040) ** 2 + (d - d0) ** 2) / r ** 2) for u0, d0, k, r in SUMMITS)
        lift = np.clip(lift, .04, None) * up
        hard = np.exp(.5 * fbm(shape, 60 / cell, seed + 77, 4)) * (1.15 - .75 * band)     # (erodibility) spurs grow along the bands
        # rock strength: steep crest, gentle skirts. This is what makes the profile concave.
        core = smooth(foot, foot - .52, q + .16 * fbm(shape, 110 / cell, seed + 90, 3) - .25 * (real - .45))
        smax = np.clip((gentle + (steep - gentle) * core) * (1 + .2 * fbm(shape, 40 / cell, seed + 95, 3)), .3, cap) * (1 + .25 * band)
        lift = lift * (1 - .93 * low) * (1 - top); smax = smax * (1 - low) + .10 * low
        smax = np.where(np.abs(rim) < 9, np.maximum(smax, 3.4), smax); hard = hard * (1 - .95 * top)
        if h is None: h = np.where(sea, 0, noise(shape, 3, seed) * .5 + 1 + 30 * lift * real / up)
        else: h = np.where(sea, 0, np.maximum(ndi.zoom(h, 2, order=1), .1))
        if cell < 4:  # the plateau: fill up to a cliffed shelf, and plane off what stands above it
            wall = 2.1 + .9 * fbm(shape, 50 / cell, seed + 325, 3)              # uneven, so spurs and gullies form below the rim
            p = PLATEAU['level'] + 3 * fbm(shape, 70 / cell, seed + 320, 3)
            h = np.where(sea, 0, np.maximum(h, p - wall * np.clip(-rim, 0, None)))
            h = np.where(h > p, h + (p - h) * smooth(-4, 16, rim) * .94, h)
        h = evolve(h, sea, lift, hard * k, smax, n_steps, 1.0, cell, soft - (soft - .06) * core)
    return h, sea, u, d, hw


def scarps(h, calm, seed):
    """Cliffs in the mountainside: here and there the slope is broken by a wall, with an easier ledge above and below."""
    shape = h.shape; add = 0
    for i, (level, tall) in enumerate(((52, 26), (96, 34), (146, 38), (196, 26))):
        at = level + 26 * fbm(shape, 120, seed + 700 + i, 3)
        where = smooth(-.15, .75, fbm(shape, 95, seed + 710 + i, 3)) * (1 - calm)
        add = add + tall * where * (smooth(at - 3, at + 5, h) - .55 * smooth(at - 40, at - 3, h) - .45 * smooth(at + 5, at + 50, h))
    return h + add


@nb.njit(cache=True, parallel=True)
def fetch(land, step=4, far=90):
    """How open each cell is to the swell, 0..1: rays over water in 24 directions, weighted towards where it comes from."""
    Hh, Ww = land.shape; out = np.zeros((Hh, Ww)); sx, sz = SWELL
    for i in nb.prange(Hh):
        for j in range(Ww):
            t = 0.0; n = 0.0
            for k in range(24):
                dx, dz = np.cos(k * np.pi / 12), np.sin(k * np.pi / 12); w = .22 + .78 * max(dx * sx + dz * sz, 0) ** 1.5; n += w; m = far
                for r in range(2, far):
                    a, b = int(i + dz * r), int(j + dx * r)
                    if a < 0 or b < 0 or a >= Hh or b >= Ww: break
                    if land[a, b]: m = r; break
                t += w * m / far
            out[i, j] = t / n
    return out


@nb.njit(cache=True)
def arrival(sea, cost, limit):
    """Time for the sea to reach each cell when it works through `cost` per block (Dijkstra, 8 neighbours)."""
    Hh, Ww = sea.shape; t = np.full(sea.size, 1e9); s = sea.ravel(); c = cost.ravel(); q = [(0.0, 0)]; q.pop()
    for i in range(1, Hh - 1):
        for j in range(1, Ww - 1):
            k = i * Ww + j
            if s[k]:
                t[k] = 0
                if not (s[k - 1] and s[k + 1] and s[k - Ww] and s[k + Ww]): heapq.heappush(q, (0.0, k))
    while q:
        v, k = heapq.heappop(q)
        if v > t[k] or v > limit: continue
        i, j = k // Ww, k % Ww
        if i < 1 or j < 1 or i > Hh - 2 or j > Ww - 2: continue
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                e = k + di * Ww + dj; w = v + c[e] * (1.41421356 if di and dj else 1.0)
                if w < t[e]: t[e] = w; heapq.heappush(q, (w, e))
    return t.reshape(sea.shape)


def biggest(m):
    lab, n = ndi.label(m); return lab == 1 + np.argmax(ndi.sum(m, lab, range(1, n + 1)))


def marine(g, quiet, band, joint, seed, retreat):
    """The sea cuts the coast back. Returns the new surface, wave exposure, arch ceilings, and masks of the fins, platform and open water."""
    shape = g.shape; edt = ndi.distance_transform_edt; land = g > 0
    main = biggest(land); land &= edt(~main) < 45; g = np.where(land, g, np.minimum(g, -6)); sea = biggest(~land)      # nothing starts out far from the island
    coarse = ndi.zoom(biggest(land).astype(np.uint8), .25, order=0) > 0; e = fetch(coarse)
    iz, ix = edt(ndi.binary_dilation(coarse), return_distances=False, return_indices=True); e = e[iz, ix]      # land takes the exposure of the nearest open water
    expo = ndi.gaussian_filter(ndi.zoom(e, 4, order=1), 5)
    expo = smooth(.12, .62, expo)
    # speed: soft rock on a facing coast goes about ten times faster than a hard band in the lee
    v = (.42 + .85 * expo) * (1 - .86 * band) * np.exp(.55 * fbm(shape, 34, seed + 630, 4)) * (1 - .93 * quiet)
    t = arrival(sea, 1 / np.maximum(v, .03), retreat); cut = land & (t < retreat); land = land & ~cut
    lab, n = ndi.label(land); size = ndi.sum(land, lab, range(n + 1)); land &= size[lab] > 24
    # what sticks out further than it is wide is a fin: the end of a hard band
    R = 15; core = biggest(edt(~(edt(land) > R)) <= R + .5) & land; fin = land & ~core & (quiet < .3)
    out = edt(~core)
    fin &= (ndi.maximum(out, (q := ndi.label(fin, np.ones((3, 3)))[0]), range(q.max() + 1)) > 9)[q]
    g = np.where(fin, np.minimum(g, 64 - .42 * out + 7 * noise(shape, 16, seed + 640)), g)      # outer parts have been falling down for longer
    roof = np.zeros(shape); tops = ndi.gaussian_filter(g, 2)
    lab, n = ndi.label(fin & (joint < 7), np.ones((3, 3))); idx = range(1, n + 1); arches = 0
    for k, o, y, sl in zip(idx, ndi.median(out, lab, idx), ndi.median(tops, lab, idx), ndi.find_objects(lab)):
        m = lab[sl] == k; j = joint[sl]
        if m.sum() < 20: continue
        if o < 19 and y > 17:                                                     # still bridged: an arch
            wide = 6.2; c = min(.66 * y, 27) * np.sqrt(np.clip(1 - (j / wide) ** 2, 0, 1)) * (1 + .12 * noise(shape, 9, seed)[sl])
            roof[sl] = np.where(m & (j < wide), np.maximum(roof[sl], c), roof[sl]); arches += 1
            g[sl] = np.where(m, g[sl] - 4 * (1 - j / 7), g[sl])                   # the bridge sags a little
        else:                                                                     # roof gone: a gap, wider further out
            gap = m & (j < np.clip(1.6 + (o - 10) * .13, 1.6, 6.5)); land[sl] &= ~gap; cut[sl] |= gap; fin[sl] &= ~gap
    # what is left standing: stacks, and right at the end stumps the waves wash over
    lab, n = ndi.label(fin & ~core & land, np.ones((3, 3))); idx = np.arange(n + 1); o = np.r_[0, ndi.mean(out, lab, idx[1:])]; near = np.r_[0, ndi.minimum(out, lab, idx[1:])]
    size_ = np.r_[0, ndi.sum(land, lab, idx[1:])]; stump = (near > 66) | (size_ < 22); g = np.where(stump[lab] & (lab > 0), np.minimum(g, 2.5 + 2 * noise(shape, 7, seed + 650)), g)
    stacks = (near > 1.6)[lab] & (lab > 0) & land
    print('exposure', np.percentile(expo[land], [5, 25, 50, 75, 95]).round(2), 'arches', arches, 'stacks', len(np.unique(lab[stacks])), 'of them stumps', int(stump[1:].sum()))
    # caves: joints in the headlands that the sea has only started on
    wet = edt(land); cave = land & core & (band > .4) & (joint < 3.4) & (wet < 13) & (expo > .3) & (quiet < .1) & (g > 16)
    lab, n = ndi.label(cave, np.ones((3, 3))); rng = np.random.default_rng(seed + 9); wild = np.r_[0, ndi.mean(expo, lab, range(1, n + 1))]
    cave &= (rng.random(n + 1) < .12 + .5 * wild ** 2)[lab]                      # most joints never open far enough
    roof = np.where(cave, np.maximum(roof, np.minimum(11 * np.sqrt(np.clip(1 - (joint / 3.4) ** 2, 0, 1)) * smooth(15, 3, wet), g - 5)), roof)
    print('caves', ndi.label(cave)[1])
    return np.where(land, g, np.minimum(g, 0)), land, cut, expo, roof, stacks, fin & land, core


def finish(h, sea, u, d, hw, seed=52, drown=8, plinth=20, retreat=44.):
    """Break the slopes with cliffs, let the sea at the coast, then shape beaches, seabed and plateau. Returns the surface as a float y."""
    shape = h.shape; edt = ndi.distance_transform_edt
    low, theme, join, bay = plains(u, d, hw, 1, seed); rim = plateau(u, d, 1, seed); band, joint = geology(shape, 1, seed)
    calm = np.maximum(low, smooth(-22, 6, rim)); h = np.where(sea, 0, np.maximum(scarps(h, np.maximum(calm, join), seed), .5))
    calm = np.maximum(low, smooth(5, 18, rim)); h = roughen(h, sea, calm, seed)
    quiet = np.clip(np.maximum(ndi.gaussian_filter(np.maximum(low, bay), 7) * 1.5, smooth(.2, .7, join)), 0, 1)       # the landing places
    g = np.where(sea, -6, h - drown + plinth * smooth(0, 14, edt(~sea)) * (1 - quiet))
    roll = np.clip(4.2 + 1.9 * fbm(shape, 75, seed + 330, 3) + .5 * fbm(shape, 9, seed + 331, 2), 1.5, 11)           # flats: a few blocks of roll
    g = np.where(sea, g, g + (roll - g) * smooth(.35, .95, low))
    g = np.where(sea | (join <= 0), g, np.maximum(g, (roll + 1) * smooth(0, .6, join) - 8 * (1 - smooth(0, .6, join))))
    g += (.5 + .5 * smooth(40, 150, h)) * fbm(shape, 14, seed + 200, 3) * smooth(2, 14, h) * (1 - .8 * np.maximum(low, smooth(-2, 8, rim)))   # block-scale roughness
    g = np.where(bay > .05, np.minimum(g, 16 - 19 * smooth(.05, .75, bay)), g)
    # stretch what stands above the plateau so that the summit is exactly PEAK
    L = PLATEAU['level'] - drown + plinth; y0 = L + 6.; g = np.where(g > y0, y0 + (g - y0) * (PEAK - y0) / (g.max() - y0), g)

    first = g > 0; first &= edt(~biggest(first)) < 45; g, land, cut, expo, roof, stacks, fin, core = marine(g, quiet, band, joint, seed, retreat)
    inland = edt(land); out = edt(~land); shelter = 1 - expo
    # no cliff is lower than this, away from the landing places
    least = (13 + 6 * fbm(shape, 50, seed + 660, 3)) * smooth(0, 2.5, inland) * (1 - quiet)
    g = np.where(land & ~fin, np.maximum(g, least), g)

    # sea cliffs lean back and break into buttresses, ledges and clefts instead of rising like a curtain; stacks taper to a rough top
    batter = 7.5 * np.exp(.55 * fbm(shape, 26, seed + 800, 2) + .45 * noise(shape, 6, seed + 801)); e = inland - .3
    face = e * batter + 5 * fbm(shape, 12, seed + 802, 2)
    ledge = 13 + 5 * fbm(shape, 60, seed + 803, 2); face = face + .33 * ledge * np.sin(2 * np.pi * face / ledge) * smooth(-.6, .5, fbm(shape, 40, seed + 804, 2))
    g = np.where(land & (inland < 14), np.minimum(g, np.maximum(face, 2.5 + 1.5 * noise(shape, 4, seed + 805)) + 400 * smooth(10, 14, inland) + 60 * quiet), g)

    through = (roof > 1) & fin & (g < roof + 5); land &= ~through; g = np.where(through, -3, g); roof[through] = 0      # an arch is open at the sides; only the thick middle bridges it

    gz, gx = np.gradient(ndi.gaussian_filter(g, 3)); slope = np.hypot(gx, gz)
    beach = smooth(.25, .8, ndi.maximum_filter(np.maximum(low, bay * .9), 9)) * np.exp(-(g / 6) ** 4) * (inland < 12 + 4 * noise(shape, 14, seed)) * smooth(26, 14, out)
    beach = ndi.gaussian_filter(beach * (slope < 1.3) * ~fin, 2) * ~fin
    ripple = .55 * beach * fbm(shape, 11, seed + 332, 2) * smooth(1.2, 3, g)      # wavy, broken steps instead of contour lines
    g = np.where(land, np.maximum(g * (1 - .8 * beach) + ripple, .6), g)

    # under water: the platform the waves have planed off, a talus of fallen blocks at the cliff's foot, then the slope to the sea floor
    old = edt(~first); fromcliff = np.where(cut, out, 99)
    shelf = -(2.2 + .13 * np.minimum(out, 60) + 1.3 * fbm(shape, 16, seed + 670, 3))
    rocks = 5.2 * fbm(shape, 6, seed + 680, 2) + 3 * noise(shape, 17, seed + 681) - 2.4 - .55 * np.maximum(out - 2, 0)
    plat = np.maximum(shelf, np.where(quiet < .3, np.minimum(rocks, 4.5), -99))
    sandy = np.clip(ndi.gaussian_filter(beach, 12) * 2.2, 0, 1)
    plat = plat * (1 - sandy) - (1.2 + .16 * out) * sandy
    fall = smooth(0, 1, (old + .25 * out - 4 + 7 * fbm(shape, 45, seed + 690, 3)) / (74 + 30 * sandy))
    bed = plat * (1 - fall) - DEEP * fall
    g = np.where(land, g, np.where(out > 230, -DEEP, bed)); land = g > 0

    # the plateau: a tarn fitted to whatever shelf erosion has left, so it needs no artificial dam
    level = float(L - 2)
    shelf = ndi.binary_opening(ndi.gaussian_filter(g, 2) > level - 1.5, np.ones((5, 5))) & (rim > -14) & (g < L + 11)
    shelf = biggest(shelf); inside = edt(shelf)
    lake = inside - .42 * inside.max() + 5.5 * fbm(shape, 30, seed + 350, 3)
    ice = biggest(lake > 0); shore = edt(~ice)
    knoll = np.clip(fbm(shape, 25, seed + 352, 3) + .15, 0, None) * 9 + 1.1 * noise(shape, 6, seed + 353)
    ground = level - .85 + .09 * np.clip(shore - 2, 0, None) + .5 * np.clip(fbm(shape, 12, seed + 354, 2), 0, None) * smooth(1, 4, shore) + np.clip(knoll, 0, None) * smooth(3, 14, shore)
    g = np.where(shelf & ~ice, np.maximum(ground, g * .35 + ground * .65), g)
    g = np.where(~ice & (shore < 5), np.maximum(g, level - .85), g)
    g = np.where(ice, level - np.clip(edt(ice) * .45, 0, 6) - .6, g)
    # scree aprons: nothing around the plateau drops faster than rubble (or broken rock, higher up) would stand
    around = smooth(34, 22, edt(~shelf)) * ~ice
    rest = 1.5 + .75 * fbm(shape, 13, seed + 355, 3); t = g.copy()
    for _ in range(26):
        for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            t = np.maximum(t, np.roll(t, (dz, dx), (0, 1)) - np.clip(rest, .7, 3) * np.hypot(dz, dx))
    t += (4.5 * (1 - 2.2 * np.abs(fbm(shape, 24, seed + 356, 3))) + 1.6 * fbm(shape, 8, seed + 357, 2)) * smooth(1, 9, t - level)
    g = np.where(shelf & ~ice | (g > level), g + (np.maximum(t, g) - g) * around * smooth(0, 4, shore), g)
    print('shelf', shelf.sum(), 'lake', ice.sum())
    g = np.where((g > 6) & ~stacks & ~fin, np.minimum(g, np.maximum(ndi.median_filter(g, 9) + 12, 6)), g)              # trim needle spires
    g = np.clip(g, None, PEAK)
    return g + SEA + .5, dict(beach=beach, shelter=shelter, stacks=stacks, fin=fin, roof=roof, band=band, quiet=quiet, low=low, rim=rim, lake=ice, shelf=shelf, lake_y=level + SEA)


if __name__ == '__main__':
    import json, time, preview
    out, opts = sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    t = time.time(); coast = {k: opts.pop(k) for k in ('drown', 'plinth', 'retreat') if k in opts}
    h, sea, u, d, hw = build(sys.argv[1], **opts)
    g, m = finish(h, sea, u, d, hw, opts.get('seed', 52), **coast)
    land = g >= SEA + .5
    lab, _n = ndi.label(land); main = lab == 1 + np.argmax(ndi.sum(land, lab, range(1, _n + 1)))
    print('%.1fs' % (time.time() - t), 'peak %d above the sea' % (g.max() - SEA), 'land', land.sum(), 'length', np.ptp(np.where(main.any(0))[0]) + 1, 'mean width %d' % main.sum(0)[main.any(0)].mean())
    np.savez(out + ".npz", g=g, u=u, d=d, hw=hw, **m)
    gz, gx = np.gradient(ndi.gaussian_filter(g, 1)); s = np.hypot(gx, gz)
    rgb = np.where((s < 1.05)[..., None], [.42, .55, .30], [.58, .57, .54])
    rgb = np.where((m['band'] > .5)[..., None] & (s > .8)[..., None], [.44, .44, .47], rgb); rgb = np.where((m['roof'] > 0)[..., None], [.9, .3, .2], rgb)
    rgb = np.where((m['beach'] > .35)[..., None] & (g < SEA + 5)[..., None], [.86, .80, .62], rgb)
    rgb = np.where(((g > SEA + 140) & (s < 2))[..., None], [.95, .97, 1], rgb)
    preview.topdown(g, rgb, SEA, out + '_top.png')
    preview.shot(g, rgb, SEA, (100, SEA + 210, 1040), (740, SEA + 50, 500), out + '_a.png', (1200, 540), fov=42)
    from PIL import Image
    im = Image.new('RGB', (1200, 1080)); im.paste(Image.open(out + '_top.png').crop((170, 250, 1370, 790)), (0, 0))
    im.paste(Image.open(out + '_a.png'), (0, 540)); im.save(out + '.png')
