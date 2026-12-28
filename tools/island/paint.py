"""Turns the heightmap into blocks: snow, rivers, rock, soil, vegetation, biomes. Writes a Minecraft 26.4 world."""
import sys, time, zlib
from multiprocessing import get_context
import numpy as np, numba as nb
from scipy import ndimage as ndi
import mcworld as mc, terrain as T
from terrain import fbm, noise, smooth, W, H, SEA

X0, Z0, TOP = -W // 2, -H // 2, 320
NAMES = ['air']


def S(name):
    if name not in NAMES: NAMES.append(name)
    return NAMES.index(name)


SNOW = dict(line=144, scale=4., melt=.3, ridge=.8)   # snow line (y), how broad the tongues are, how soon they melt below the line


# ---- snow and water ------------------------------------------------------------------------------------------
@nb.njit(cache=True)
def snowfall(g, supply, hold, melt):
    """Snow lands high up, slides off faces too steep to hold it, and runs downhill until it settles or melts."""
    Hh, Ww = g.shape; load = supply.copy(); rest = np.zeros_like(g); order = np.argsort(-g.ravel())
    for c in order:
        i, j = c // Ww, c % Ww
        if load[i, j] <= 0 or i < 1 or j < 1 or i > Hh - 2 or j > Ww - 2: continue
        s = max(load[i, j] - melt[i, j], 0.0)
        rest[i, j] = min(s, hold[i, j]); s -= rest[i, j]
        if s <= 0: continue
        tot = 0.0
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                d = g[i, j] - g[i + di, j + dj]
                if d > 0: tot += d ** 4
        if tot > 0:
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    d = g[i, j] - g[i + di, j + dj]
                    if d > 0: load[i + di, j + dj] += s * d ** 4 / tot
    return rest


@nb.njit(cache=True)
def rivers(G, sea, extra, need):
    """Water level per river cell (or -1) and the level it falls from. Rivers are never higher than their banks."""
    Hh, Ww = G.shape; rec, order, f = T.flow(G.astype(np.float64), sea, 0.0)
    a = np.zeros(G.size); e = extra.ravel(); g = G.ravel()
    for c in order: a[c] = 1 + e[c]
    for m in range(len(order) - 1, -1, -1):
        c = order[m]
        if rec[c] != c: a[rec[c]] += a[c]
    lev = np.full(G.size, -1, np.int32); top = np.full(G.size, -1, np.int32)
    for m in range(len(order) - 1, -1, -1):
        c = order[m]
        if a[c] < need or g[c] <= 62: continue
        i, j = c // Ww, c % Ww
        lo = g[c] - 1
        if top[c] >= 0: lo = min(lo, top[c])
        lev[c] = max(lo, 62); r = rec[c]
        if top[c] < 0: top[c] = lev[c]
        if r != c: top[r] = lev[c] if top[r] < 0 else min(top[r], lev[c])
    return lev.reshape(G.shape), top.reshape(G.shape), a.reshape(G.shape)


# ---- columns -------------------------------------------------------------------------------------------------
@nb.njit(cache=True, parallel=True)
def fill(vol, G, top, sub, depth, tone, tilt, pal, deep, water, seed):
    n = len(pal)
    for i in nb.prange(G.shape[0]):
        for j in range(G.shape[1]):
            h = G[i, j]
            for y in range(h + 1):
                k = h - y
                if k == 0 and top[i, j]: vol[y, i, j] = top[i, j]; continue
                if k <= depth[i, j] and sub[i, j]: vol[y, i, j] = sub[i, j]; continue
                r = ((i * 73856093) ^ (j * 19349663) ^ (y * 83492791) ^ seed) & 1023
                b = y + tilt[i, j]
                v = tone[i, j] + .35 * np.sin(b * .47) + .45 * np.sin(b * .19 + 1.3) + (r / 1023 - .5) * .45
                if y < 14: v -= (14 - y) * .5
                q = int(np.floor(v + n / 2)); vol[y, i, j] = deep if q < 0 else pal[min(q, n - 1)]
            for y in range(h + 1, 63): vol[y, i, j] = water


def arch(vol, foot, d, rng, ids, warp):
    """A sea arch: one foot on the headland, the other in the water."""
    span, rise, thick = rng.uniform(17, 21), rng.uniform(20, 27), rng.uniform(4.2, 5.4)
    cx, cz = foot[1] + d[1] * span * .8, foot[0] + d[0] * span * .8
    th = np.linspace(0, np.pi, 80); along = np.cos(th) * span; up = 62 + np.sin(th) * rise
    legs = np.arange(26, 62, 2.); th = np.r_[0 * legs, th, 0 * legs + np.pi]           # both legs stand on the sea floor
    along = np.r_[0 * legs + span, along, 0 * legs - span]; up = np.r_[legs, up, legs]
    for k, (a, u) in enumerate(zip(along, up)):
        r = thick * (1.55 - .65 * max(np.sin(th[k]), 0)); px, pz = cx + d[1] * a, cz + d[0] * a; R = int(r) + 3
        yy, zz, xx = np.mgrid[int(u) - R:int(u) + R, int(pz) - R:int(pz) + R, int(px) - R:int(px) + R]
        ok = (yy > 20) & (zz >= 0) & (zz < H) & (xx >= 0) & (xx < W); yy, zz, xx = yy[ok], zz[ok], xx[ok]
        m = np.sqrt((yy - u) ** 2 + (zz - pz) ** 2 + (xx - px) ** 2) < r + 1.5 * warp[(zz + yy) % H, (xx + yy * 2) % W]
        yy, zz, xx = yy[m], zz[m], xx[m]; vol[yy, zz, xx] = ids[((yy + warp[zz, xx] * 6) // 3).astype(int) % len(ids)]


def paint(f, seed=52, log=print):
    rng = np.random.default_rng(seed); shape = (H, W); t0 = time.time()
    g = f['g'].copy(); low, rim, beach, shelter = (f[k] for k in ('low', 'rim', 'beach', 'shelter'))
    lake, lake_y, shelf = f['lake'], int(f['lake_y']), f['shelf']
    edge = np.minimum.reduce([np.arange(W)[None] + 0 * g, W - 1 - np.arange(W)[None] + 0 * g, np.arange(H)[:, None] + 0 * g, H - 1 - np.arange(H)[:, None] + 0 * g])
    g = 29.5 + (g - 29.5) * smooth(2, 40, edge)                                  # meet the generated ocean exactly
    G = np.floor(g).astype(np.int32)
    gz, gx = np.gradient(ndi.gaussian_filter(g, 1.2)); slope = np.hypot(gx, gz)
    broad = ndi.gaussian_filter(g, 7); hollow = broad - g                         # > 0 in gullies, < 0 on ridges
    land = G >= SEA; n1, n2, n3 = (fbm(shape, p, seed + k, 4) for p, k in ((38, 400), (14, 401), (90, 402)))
    speck = np.random.default_rng(seed + 9).random(shape)

    # snow
    # It flows over a smoothed copy of the land: valleys steer it, not every little gully, so caps stay whole and tongues broad.
    gs = ndi.gaussian_filter(g, SNOW['scale']); sz, sx = np.gradient(gs); steep = np.hypot(sx, sz); valley = ndi.gaussian_filter(g, 10) - gs
    line = SNOW['line'] + 7 * n3 - 5 * (sz > 0) - 34 * smooth(-16, 4, rim)
    supply = 1.6 * smooth(-10, 14, gs - line) * land
    cap = smooth(2, 26, gs - line)
    hold = 2.4 * smooth(1.9 + 1.2 * cap, .8 + 1.2 * cap, steep) + 1.0 * smooth(.3, 4, valley) + .1 + .7 * cap
    melt = .015 + SNOW['melt'] * smooth(4, -80, gs - line) ** 1.5 + SNOW['ridge'] * smooth(1.1, -1.7, valley) * smooth(30, -7, gs - line)
    sn = ndi.gaussian_filter(snowfall(gs, supply, hold, melt), 1.6)
    ribs = (steep > 1.1) & (valley + .5 * n2 < -2.5) & (gs < SNOW['line'] + 6 + 8 * n1) & (rim < 2)     # rock ribs between the tongues
    snow = (sn > .26 + .04 * n2) & land & ~ribs
    bare = shelf & (g - lake_y > 5.2 + 1.5 * n2) & (n2 + .6 * n1 > -.2)          # wind-scoured knolls on the plateau
    snow = (ndi.gaussian_filter(snow.astype(float), 1.8) > .5) & land & ~lake
    lab, k = ndi.label(~snow); snow |= (ndi.sum(~snow, lab, range(k + 1)) < 500)[lab] & land & ~lake            # no stray holes
    lab, k = ndi.label(snow, np.ones((3, 3))); high = ndi.maximum(g - line, lab, range(k + 1)); size = ndi.sum(snow, lab, range(k + 1))
    snow &= ((np.asarray(high) > 4) & (np.asarray(size) > 150))[lab]              # every patch must hang from a snowfield

    snow &= ~bare
    # deep snow buries the roughness under it: fill hollows, feathering out to nothing at the edge
    inside = smooth(0, 5, ndi.distance_transform_edt(snow)) * smooth(0, 4, ndi.distance_transform_edt(~lake)) * ~shelf
    g += inside * np.clip(ndi.gaussian_filter(g, 3) + .8 - g, 0, 7); G = np.floor(g).astype(np.int32)

    # rivers: extra water from the lake and the snowfields
    extra = np.zeros(shape); extra[lake] = 1.2; extra += .8 * snow
    lev, fall, area = rivers(G, G < SEA, extra, 2300.)
    for dz, dx in ((0, 1), (1, 0)):                                              # two or three blocks wide
        a, b = np.roll(lev, (dz, dx), (0, 1)), np.roll(fall, (dz, dx), (0, 1)); m = (lev < 0) & (a >= 0) & (G > a) & (G < a + 5) & ~lake
        lev = np.where(m, a, lev); fall = np.where(m, b, fall)
    river = lev >= 0; frozen = river & (snow | (rim > 0))
    near = ndi.distance_transform_edt(~river)
    log('snow+rivers %.0fs' % (time.time() - t0), snow.sum(), river.sum())

    # surface
    s_grass, s_snowy, s_dirt = S('grass_block'), S('grass_block[snowy=true]'), S('dirt')
    s_sand, s_gravel, s_water, s_snow = S('sand'), S('gravel'), S('water'), S('snow_block')
    top = np.zeros(shape, np.uint8); sub = np.zeros(shape, np.uint8); depth = np.zeros(shape, np.int32)
    def put(m, a, b=0, dep=2): top[m] = a; sub[m] = b; depth[m] = dep
    soil = land & (slope < 1.36 + .20 * n1 + .1 * n2 - .45 * smooth(85, 165, g))
    put(soil, s_grass, s_dirt, 2)
    scree = land & (slope > .75) & (slope < 1.5) & (ndi.gaussian_filter(slope, 9) > 1.25 - .2 * n1) & (hollow > -.4)
    put(scree & (speck < .75), S('andesite'), S('cobblestone'), 1); put(scree & (speck < .45) & (slope < 1.2), s_gravel, S('cobblestone'), 1)
    
    put(soil & (speck < smooth(.5, .95, slope + .15 * n2)), S('moss_block'), S('moss_block'), 1)   # no brown sides on steep turf
    put(soil & (n1 > .75) & (slope < .9) & (g < 140), S('moss_block'), s_dirt, 1)
    sand = (beach > .30 + .10 * n2) & (G < SEA + 5) & (slope < 1.1) & (G > 45)
    put(sand, s_sand, S('sandstone'), 4); put(sand & (n1 > .7), s_gravel, S('stone'), 2)
    under = ~land & ~sand
    put(under, s_gravel, S('stone'), 2); put(under & (n1 + .5 * n2 > .35) & (slope < .8) & (g > 40), s_sand, S('sandstone'), 2)
    put(under & (n1 < -.9) & (g > 40), S('clay'), S('clay'), 1); put(under & (slope > 1.4), 0)
    put(under & (edge < 45), s_gravel, s_gravel, 2)
    put(bare, 0); put(snow, s_snow, s_snow, 1); put(snow & (slope < .8) & (sn < .75) & (g < line + 4), s_snowy, s_dirt, 2)
    stream = river | ((near <= 1.5) & land & (G - ndi.minimum_filter(np.where(river, G, 999), 3) <= 1))
    put(stream & ~snow, S('gravel'), S('cobblestone'), 1); put(stream & ~snow & (speck < .35), S('mossy_cobblestone'), S('cobblestone'), 1)

    # cover reaches as deep as the drop to the lowest neighbour, so steps never show what is underneath
    drop = np.clip(G - ndi.minimum_filter(G, 3), 0, 9)
    depth = np.where(snow & ~stream, np.maximum(drop, 1), depth); sub[snow & ~stream & (drop > 1)] = s_snow; top[snow & ~stream & (drop > 1)] = s_snow
    turfy = (top == s_grass) & (drop > 1); sub[turfy] = S('moss_block'); depth[turfy] = np.minimum(drop[turfy], 3)

    # rock: one tonal ramp dark -> light, chosen by strata, height and wetness, so neighbours always blend
    pal = np.array([S(x) for x in ['deepslate[axis=y]', 'cobbled_deepslate', 'tuff', 'tuff', 'stone', 'stone', 'stone', 'andesite', 'andesite', 'diorite']], np.uint8)
    form = np.clip(-1.0 * (ndi.gaussian_filter(g, 3) - g) - .35 * hollow, -2.6, 2.6)      # ridges light, gullies dark
    tone = 1.0 + .7 * n3 + .7 * n1 + .55 * n2 + .75 * form + 1.0 * smooth(100, 190, g) - 1.6 * smooth(70, 60, g) - .8 * smooth(6, 1, near)
    tone = np.where(ndi.binary_dilation(f['stacks'], iterations=2), .4 + .5 * n1 + .8 * n2, tone)
    vol = np.zeros((TOP, H, W), np.uint8)
    fill(vol, G, top, sub, depth, tone, 9 * fbm(shape, 130, seed + 403, 3), pal, pal[0], s_water, seed)

    # snow layers smooth out the one-block steps
    zz, xx = np.nonzero(snow & ~river); L = np.clip(np.floor((g - G)[zz, xx] * 8).astype(int), 0, 7)
    layer = np.array([0] + [S(f'snow[layers={k}]') for k in range(1, 8)], np.uint8); L = np.where(top[zz, xx] == s_snowy, np.maximum(L, 1), L)
    vol[G[zz, xx] + 1, zz, xx] = layer[L]

    # water: rivers step down with their bed; where the bed drops, falling water fills the gap
    s_fall, s_ice, s_blue = S('water[level=8]'), S('packed_ice'), S('blue_ice')
    for z, x in np.argwhere(river):
        a, b = lev[z, x], max(lev[z, x], fall[z, x]); ice = frozen[z, x]
        vol[a + 1:max(b, G[z, x]) + 1, z, x] = 0
        vol[a, z, x] = s_ice if ice else s_water; vol[a + 1:b + 1, z, x] = (s_blue if speck[z, x] < .4 else s_ice) if ice else s_fall
        for dz, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):                         # raise low banks
            zz_, xx_ = z + dz, x + dx
            if not river[zz_, xx_] and G[zz_, xx_] < a: vol[G[zz_, xx_]:a + 1, zz_, xx_] = s_gravel if not ice else s_snow
    # lake ice: plates of packed ice between blue cracks, drifted with snow towards the shore
    q = np.argwhere(lake); c = q[rng.choice(len(q), max(len(q) // 130, 4), replace=False)]
    from scipy.spatial import cKDTree
    e = cKDTree(c).query(q + np.stack([2.5 * n2[lake], 2.5 * n1[lake]], 1), 2)[0]; crack = e[:, 1] - e[:, 0] < 1.1
    edge_d = ndi.distance_transform_edt(lake)
    for (z, x), k in zip(q, crack):
        vol[G[z, x] + 1:lake_y, z, x] = s_water; drift = edge_d[z, x] < 2.2 + 3.5 * n2[z, x] or n1[z, x] > 1.05
        vol[lake_y, z, x] = s_snow if drift else s_blue if k else (S('ice') if n3[z, x] + n2[z, x] > .5 else s_ice)

    # arches off exposed headlands
    out = ndi.distance_transform_edt(~land); shore = np.argwhere(land & (G > 70) & (G < 92) & (shelter < .30) & (ndi.minimum_filter(G, 9) < 60)); rng.shuffle(shore); done = []
    oz, ox = np.gradient(ndi.gaussian_filter(out - ndi.distance_transform_edt(land), 6)); ids = np.array([S(x) for x in ['stone', 'andesite', 'tuff', 'stone', 'cobblestone']], np.uint8)
    for z, x in shore:
        v = np.array([oz[z, x], ox[z, x]]); v /= np.linalg.norm(v) + 1e-9; e = (np.array([z, x]) + v * 32).astype(int)
        if len(done) < 4 and out[e[0], e[1]] > 18 and all(np.hypot(z - a, x - b) > 170 for a, b in done):
            done.append((z, x)); arch(vol, (z, x), v, rng, ids, n2)
    log('arches at', [(int(x) + X0, int(z) + Z0) for z, x in done])

    # ground cover
    open_ = land & (G > SEA - 1) & (vol[np.minimum(G + 1, TOP - 1), np.arange(H)[:, None], np.arange(W)[None]] == 0) & ~river & ~lake
    turf = open_ & np.isin(vol[G, np.arange(H)[:, None], np.arange(W)[None]], [s_grass, S('moss_block')])
    r2 = np.random.default_rng(seed + 11).random(shape); patch = fbm(shape, 11, seed + 420, 2)
    def plant(m, name): zz, xx = np.nonzero(m & turf & (vol[G + 1, np.arange(H)[:, None], np.arange(W)[None]] == 0)); vol[G[zz, xx] + 1, zz, xx] = S(name)
    plant((r2 < .10 + .22 * (patch > 0)) & (g < 150), 'short_grass')

    # under water
    depth_w = SEA - G; bed = ~land & np.isin(top, [s_sand, s_gravel, S('clay')])
    zz, xx = np.nonzero(bed & (depth_w > 1) & (depth_w < 22) & (n1 > -.1) & (r2 < .28)); vol[G[zz, xx] + 1, zz, xx] = S('seagrass')
    for z, x in np.argwhere(bed & (depth_w > 7) & (depth_w < 30) & (n2 > .75) & (n3 > 0) & (r2 > .90) & (edge > 60)):
        h = int((depth_w[z, x] - 2) * (.25 + .5 * speck[z, x])); vol[G[z, x] + 1:G[z, x] + h, z, x] = S('kelp_plant'); vol[G[z, x] + h, z, x] = S('kelp[age=25]')

    # biomes, one per column
    bn = ['ocean', 'lukewarm_ocean', 'beach', 'taiga', 'meadow', 'snowy_slopes', 'grove', 'frozen_peaks']
    bi = np.zeros(shape, np.uint8); B = lambda k: bn.index(k)
    bi[(ndi.distance_transform_edt(~land) + 8 * n1 < 62)] = B('lukewarm_ocean'); bi[land] = B('meadow')
    bi[sand & land] = B('beach'); bi[land & (g > line - 16)] = B('grove'); bi[snow | (rim > 0)] = B('snowy_slopes'); bi[snow & (g > 195)] = B('frozen_peaks')
    log('painted %.0fs' % (time.time() - t0), 'states', len(NAMES))
    return vol, bi, ['minecraft:' + b for b in bn], dict(G=G, snow=snow, river=river, slope=slope)


# ---- export --------------------------------------------------------------------------------------------------
_job = {}


def _region(key):
    vol, bi, bn, out = _job['a']; rx, rz = key; chunks = {}
    for cz in range(rz * 32, rz * 32 + 32):
        for cx in range(rx * 32, rx * 32 + 32):
            z, x = cz * 16 - Z0, cx * 16 - X0
            if 0 <= z < H and 0 <= x < W:
                v = vol[:, z:z + 16, x:x + 16]; b = np.broadcast_to(bi[z:z + 16, x:x + 16], (TOP, 16, 16))
                chunks[cx, cz] = zlib.compress(mc.nbt(mc.chunk(cx, cz, v, 0, NAMES, b, bn)), 6)
    if chunks: mc.write_region(f'{out}/dimensions/minecraft/overworld/region/r.{rx}.{rz}.mca', chunks)
    return len(chunks)


def export(vol, bi, bn, out, title, spawn, yaw):
    layers = [('bedrock', 1), ('deepslate', 63), ('stone', 27), ('gravel', 3), ('water', 33)]    # sea floor at y 29
    mc.write_meta(out, title, layers, 'minecraft:ocean', spawn, yaw)
    _job['a'] = (vol, bi, bn, out)
    keys = [(x, z) for z in range(Z0 // 512, (Z0 + H - 1) // 512 + 1) for x in range(X0 // 512, (X0 + W - 1) // 512 + 1)]
    with get_context('fork').Pool(4) as p: return sum(p.map(_region, keys, 1))


def palette_rgb(vol):
    """Rough top-down block colours for previews."""
    c = dict(grass_block=(.40, .56, .27), snow=(.95, .97, 1), sand=(.86, .81, .64), gravel=(.52, .50, .49), stone=(.49, .49, .49), andesite=(.53, .53, .54), tuff=(.42, .43, .40),
             deepslate=(.31, .31, .33), cobbled=(.30, .30, .31), cobblestone=(.50, .50, .50), mossy=(.43, .47, .37), diorite=(.74, .74, .74), moss=(.35, .43, .18), coarse=(.47, .33, .23), spruce_leaves=(.20, .32, .20),
             cherry=(.90, .68, .78), pink=(.95, .70, .83), yellow_pop=(.88, .70, .18), orange_pop=(.86, .47, .14), red_pop=(.70, .20, .14), birch=(.45, .58, .30), oak=(.31, .47, .19), flowering=(.55, .48, .50), packed=(.56, .71, .95), blue=(.45, .65, .97), ice=(.60, .75, .97), water=(.25, .45, .85))
    lut = np.full((256, 3), .45)
    for i, n in enumerate(NAMES):
        for k, v in c.items():
            if n.startswith(k): lut[i] = v
    s = TOP - 1 - np.argmax(vol[::-1] > 0, axis=0); ids = vol[s, np.arange(H)[:, None], np.arange(W)[None]]
    plants = np.array([i for i, n in enumerate(NAMES) if lut[i, 0] == .45 and i]); rgb = lut[ids]
    rgb[np.isin(ids, plants)] = (.42, .56, .30)
    return s, ids, rgb


if __name__ == '__main__':
    import preview, shutil, os
    src, out = sys.argv[1], sys.argv[2]; f = dict(np.load(src)); t = time.time()
    vol, bi, bn, m = paint(f)
    s, ids, rgb = palette_rgb(vol); g = f['g']; tops = np.where((ids == S('water')) & (g < SEA + .5), g, s + 1.)
    pv = sys.argv[3]
    preview.topdown(tops, rgb, SEA + .4, pv + '_top.png')
    for k, (eye, at) in dict(a=((150, 200, 1000), (740, 80, 500)), b=((1350, 170, 130), (760, 100, 480)), c=((980, 225, 250), (870, 130, 480)), d=((640, 90, 760), (760, 120, 520))).items(): preview.shot(tops, rgb, SEA + .4, eye, at, f'{pv}_{k}.png', (1200, 600), fov=42)
    if out != '-':
        if os.path.exists(out): shutil.rmtree(out)
        q = np.argwhere((np.abs(f['u'] - T.PLAINS[4][0]) < .02) & (f['low'] > .9) & (f['d'] > 0)); z, x = q[len(q) // 2]
        print('chunks', export(vol, bi, bn, out, 'Spine Island', [int(x) + X0, int(m['G'][z, x]) + 1, int(z) + Z0], 180.), '%.0fs' % (time.time() - t))
