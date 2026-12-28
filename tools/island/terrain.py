"""Heightmap for a long, thin, mountain-spined island (1 cell = 1 block).

A curved spine sets the uplift, a real DEM (Moskenesoya, Lofoten) decides where along it the peaks and passes go, and a
stream-power landscape-evolution model erodes it. The land is then partly drowned, so valleys become bays and
ridges become headlands.
"""
import heapq, sys
import numpy as np, numba as nb
from scipy import ndimage as ndi

W, H, SEA = 1536, 1024, 62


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


# Landing places: a crescent bay with a small flat behind its beach.
# (position along the spine, side, offset from the spine, half length, half width, bay radius). Side -1 is north, +1 south.
PLAINS = [(.13, 1, .42, 30, 18, 28), (.26, -1, .60, 38, 22, 38), (.345, 1, .62, 30, 18, 32),
          (.535, -1, .60, 34, 20, 36), (.69, 1, .62, 38, 22, 42), (.83, -1, .48, 32, 20, 32), (.905, 1, .50, 28, 18, 28)]
SUMMITS = [(.10, 0, .8, 45), (.22, 4, .5, 40), (.37, -8, 1.5, 62), (.47, 6, .5, 40), (.56, 34, 1.5, 46), (.665, -14, 1.1, 48), (.775, 4, 1.35, 58), (.89, 0, .8, 45)]  # (u, d, strength, radius)
WIDTH = 1.22   # widens the middle of the island; the tips, and so the length, stay put
PLATEAU = dict(u=.61, d=-14, a=66, b=44, level=114)  # level: height above the pre-drowning base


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


def build(dem_path, seed=52, k=.2, up=6.4, widen=1.25, steep=2.6, gentle=.7, steps=(110, 45, 14), foot=.6, cap=3., soft=.45):
    """Returns height above the pre-drowning base level, and the sea mask."""
    seed_rng(seed); h = None
    for cell, n_steps in zip((4, 2, 1), steps):
        shape = (H // cell, W // cell)
        u, d, hw = spine_coords(shape, cell, seed)
        q = np.abs(d) / (hw * widen) + .20 * fbm(shape, 190 / cell, seed + 31, 3)
        low, _i, _j, bay = plains(u, d, hw, cell, seed); rim = plateau(u, d, cell, seed); top = smooth(-6, 6, rim)
        q = q - .5 * low; q = q + (1.6 - q) * smooth(.5, .9, bay)  # headlands stay, the bay is cut in between
        sea = q > 1
        real = ndi.gaussian_filter(real_dem(dem_path, u, d), 8 / cell)
        ends = smooth(0, .2, u) * smooth(1, .82, u)
        lift = (1 - smooth(0, 1.05, q)) ** .8 * (.35 + .65 * ends)
        lift *= (.25 + 1.5 * real) * (1 + .3 * fbm(shape, 90 / cell, seed + 50, 2))
        lift *= .55 + sum(k * np.exp(-(((u - u0) * 1040) ** 2 + (d - d0) ** 2) / r ** 2) for u0, d0, k, r in SUMMITS)
        lift = np.clip(lift, .04, None) * up
        hard = np.exp(.5 * fbm(shape, 60 / cell, seed + 77, 4))
        # rock strength: steep crest, gentle skirts. This is what makes the profile concave.
        core = smooth(foot, foot - .52, q + .16 * fbm(shape, 110 / cell, seed + 90, 3) - .25 * (real - .45))
        smax = np.clip((gentle + (steep - gentle) * core) * (1 + .2 * fbm(shape, 40 / cell, seed + 95, 3)), .3, cap)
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


def finish(h, sea, u, d, hw, seed=52, drown=14):
    """Drown the valleys, then shape the shore, seabed and sea stacks. Returns surface height as a float y."""
    shape = h.shape
    low, theme, join, bay = plains(u, d, hw, 1, seed); rim = plateau(u, d, 1, seed)
    calm = np.maximum(low, smooth(5, 18, rim)); h = roughen(h, sea, calm, seed)
    g = np.where(sea, -6, h) - drown
    roll = 4.2 + 1.9 * fbm(shape, 75, seed + 330, 3) + .5 * fbm(shape, 9, seed + 331, 2)                             # plains: a few blocks of roll
    g = np.where(sea, g, g + (np.clip(roll, 1.5, 11) - g) * smooth(.35, .95, low))
    foot = np.clip(roll, 1.5, 11) + 1; g = np.where(sea | (join <= 0), g, np.maximum(g, foot * smooth(0, .6, join) - 8 * (1 - smooth(0, .6, join))))
    g += (.5 + .5 * smooth(30, 110, h)) * fbm(shape, 14, seed + 200, 3) * smooth(2, 14, h) * (1 - .8 * np.maximum(low, smooth(-2, 8, rim)))   # block-scale roughness
    near = np.exp(-(g / 9) ** 2)                                                 # calm the shoreline itself
    g += near * .85 * (ndi.gaussian_filter(g, 5) - g)
    g = np.where(bay > .05, np.minimum(g, 16 - 19 * smooth(.05, .75, bay)), g)
    lab, n = ndi.label(g > 0); size = ndi.sum(g > 0, lab, range(n + 1))          # drop specks, keep real islets
    g = np.where((lab > 0) & (size[lab] < 60), -2, g)
    land = g > 0
    shelter = ndi.gaussian_filter(land.astype(float), 38)
    gz, gx = np.gradient(ndi.gaussian_filter(g, 3)); slope = np.hypot(gx, gz)
    beach = smooth(.40, .56, shelter + .06 * fbm(shape, 60, seed + 210, 2)) * smooth(.85, .45, slope) * np.exp(-(g / 9) ** 4)
    beach *= np.where(land, smooth(16, 7, ndi.distance_transform_edt(land) + 5 * fbm(shape, 30, seed + 215, 2)), 1)
    beach = ndi.gaussian_filter(np.maximum(beach, smooth(.3, .8, ndi.maximum_filter(low, 9)) * np.exp(-(g / 5) ** 4) * (ndi.distance_transform_edt(land) < 9 + 3 * noise(shape, 14, seed))), 2)
    ripple = .55 * beach * fbm(shape, 11, seed + 332, 2) * smooth(1.2, 3, g)          # wavy, broken steps instead of contour lines
    g = np.where(g > 0, g * (1 - .8 * beach) + ripple, g * (1 - .6 * beach))
    out = ndi.distance_transform_edt(~land)
    cliff = smooth(.44, .30, shelter) * (1 - beach) * (1 - .85 * low)                              # exposed shores: undercut into cliffs
    g = np.where(land, g + cliff * 7 * smooth(0, 5, ndi.distance_transform_edt(land)) * smooth(26, 4, g), g)
    deep = 3 + 10 * smooth(0, 55, out) + 20 * smooth(45, 190, out) + 1.6 * fbm(shape, 40, seed + 220, 4) * smooth(4, 30, out) * smooth(260, 170, out)
    sandy = np.clip(ndi.gaussian_filter(beach, 12) * 2.2, 0, 1)
    bed = g * (1 - smooth(4 + 14 * sandy, 45 + 25 * sandy, out)) - deep * smooth(4 + 14 * sandy, 45 + 25 * sandy, out) - (1 - sandy) * 2 * smooth(0, 8, out)
    g = np.where(land, g, np.minimum(bed, -.6))
    # the plateau: a tarn fitted to whatever shelf erosion has left, so it needs no artificial dam
    L = PLATEAU['level'] - drown; level = float(L - 2)
    shelf = ndi.binary_opening(ndi.gaussian_filter(g, 2) > level - 1.5, np.ones((5, 5))) & (rim > -14) & (g < L + 9)
    lab, n = ndi.label(shelf); shelf = lab == 1 + np.argmax(ndi.sum(shelf, lab, range(1, n + 1)))
    inside = ndi.distance_transform_edt(shelf)
    lake = inside - .42 * inside.max() + 5.5 * fbm(shape, 30, seed + 350, 3)
    lab, n = ndi.label(lake > 0); size = ndi.sum(lake > 0, lab, range(n + 1)); lake = np.where(lab == np.argmax(size), lake, -1.)
    shore = ndi.distance_transform_edt(lake <= 0); ice = lake > 0
    knoll = np.clip(fbm(shape, 25, seed + 352, 3) + .15, 0, None) * 9 + 1.1 * noise(shape, 6, seed + 353)
    ground = level - .85 + .09 * np.clip(shore - 2, 0, None) + .5 * np.clip(fbm(shape, 12, seed + 354, 2), 0, None) * smooth(1, 4, shore) + np.clip(knoll, 0, None) * smooth(3, 14, shore)
    g = np.where(shelf & ~ice, np.maximum(ground, g * .35 + ground * .65), g)
    g = np.where(~ice & (shore < 5), np.maximum(g, level - .85), g)
    g = np.where(ice, level - np.clip(ndi.distance_transform_edt(ice) * .45, 0, 6) - .6, g)
    # scree aprons: nothing around the plateau drops faster than rubble (or broken rock, higher up) would stand
    around = smooth(34, 22, ndi.distance_transform_edt(~shelf)) * ~ice
    rest = 1.5 + .75 * fbm(shape, 13, seed + 355, 3); t = g.copy()
    for _ in range(26):
        for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            t = np.maximum(t, np.roll(t, (dz, dx), (0, 1)) - np.clip(rest, .7, 3) * np.hypot(dz, dx))
    t += (4.5 * (1 - 2.2 * np.abs(fbm(shape, 24, seed + 356, 3))) + 1.6 * fbm(shape, 8, seed + 357, 2)) * smooth(1, 9, t - level)
    g = np.where(shelf & ~ice | (g > level), g + (np.maximum(t, g) - g) * around * smooth(0, 4, shore), g)
    print('shelf', shelf.sum(), 'lake', ice.sum())
    g = np.where(g > 6, np.minimum(g, np.maximum(ndi.median_filter(g, 9) + 7, 6)), g)              # trim needle spires

    # sea stacks: off exposed headlands
    rng = np.random.default_rng(seed + 5); stacks = np.zeros(shape, bool); zz, xx = np.mgrid[0:shape[0], 0:shape[1]]
    ok = np.argwhere((out > 9) & (out < 34) & (shelter < .30) & (shelter > .08)); rng.shuffle(ok); chosen = []
    for z, x in ok:
        if all((z - a) ** 2 + (x - b) ** 2 > (20 if rng.random() < .45 else 110) ** 2 for a, b in chosen): chosen.append((z, x))
        if len(chosen) >= 20: break
    warp = 1 + .45 * fbm(shape, 9, seed + 230, 2)
    for z, x in chosen:
        R = rng.uniform(2.5, 7.5); top = R * rng.uniform(1.6, 3.6); a = rng.uniform(0, 3.14); e = rng.uniform(.6, 1)
        w = slice(max(z - 30, 0), z + 30), slice(max(x - 30, 0), x + 30)
        p = (xx[w] - x) * np.cos(a) + (zz[w] - z) * np.sin(a); r = -(xx[w] - x) * np.sin(a) + (zz[w] - z) * np.cos(a)
        rr = np.hypot(p * e, r) / R * warp[w]
        s_ = top * (1 - rr ** 5 * .5) - 28 * np.clip(rr - 1, 0, None)
        stacks[w] |= (s_ > g[w]) & (rr < 1.4); g[w] = np.maximum(g[w], s_)
    return g + SEA + .5, dict(beach=beach, shelter=shelter, stacks=stacks, low=low, rim=rim, lake=ice, shelf=shelf, lake_y=level + SEA)


if __name__ == '__main__':
    import json, time, preview
    out, opts = sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    t = time.time(); drown = opts.pop('drown', 14)
    h, sea, u, d, hw = build(sys.argv[1], **opts)
    g, m = finish(h, sea, u, d, hw, opts.get('seed', 52), drown)
    land = g >= SEA + .5
    lab, _n = ndi.label(land); main = lab == 1 + np.argmax(ndi.sum(land, lab, range(1, _n + 1)))
    print('%.1fs' % (time.time() - t), 'max y %d' % g.max(), 'land', land.sum(), 'length', np.ptp(np.where(main.any(0))[0]) + 1, 'mean width %d' % main.sum(0)[main.any(0)].mean())
    np.savez(out + ".npz", g=g, u=u, d=d, hw=hw, **m)
    gz, gx = np.gradient(ndi.gaussian_filter(g, 1)); s = np.hypot(gx, gz)
    rgb = np.where((s < 1.05)[..., None], [.42, .55, .30], [.58, .57, .54])
    rgb = np.where((m['beach'] > .35)[..., None] & (g < SEA + 5)[..., None], [.86, .80, .62], rgb)
    rgb = np.where(((g > 160) & (s < 1.3))[..., None], [.95, .97, 1], rgb)
    preview.topdown(g, rgb, SEA, out + '_top.png')
    preview.shot(g, rgb, SEA, (150, 200, 1000), (740, 80, 500), out + '_a.png', (1200, 540), fov=42)
    from PIL import Image
    im = Image.new('RGB', (1200, 1080)); im.paste(Image.open(out + '_top.png').crop((170, 250, 1370, 790)), (0, 0))
    im.paste(Image.open(out + '_a.png'), (0, 540)); im.save(out + '.png')
