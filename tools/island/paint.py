"""Turns the heightmap into blocks: snow, rivers, rock, soil, vegetation, biomes. Writes a Minecraft 26.4 world."""
import sys, time, zlib
from multiprocessing import get_context
import numpy as np, numba as nb
from scipy import ndimage as ndi
import mcworld as mc, terrain as T, rivers
from terrain import fbm, noise, smooth, W, H, SEA, DEEP, BOTTOM, PEAK

X0, Z0, TOP = -W // 2, -H // 2, 512       # the world runs from y -256 to 255; heights here count from its bottom
FLOOR = SEA - DEEP                     # y of the open sea floor's top block; under it only stone, then bedrock
NAMES = ['air']


def S(name):
    if name not in NAMES: NAMES.append(name)
    return NAMES.index(name)


# line: snow line (y). cap: how far above it the snow closes up; fringe: how ragged its edge is. The gullies: how much snow starts one
# (gather), half width, depth, the y where they give out (foot), spacing (apart).
SNOW = dict(line=SEA + 146, cap=7, fringe=14, foot=SEA + 62, gather=9., melt=.22, width=1., depth=4.5, apart=3)


# ---- snow and water ------------------------------------------------------------------------------------------
@nb.njit(cache=True)
def couloirs(g, sea, supply, melt):
    """Snow sheds into the drainage lines and creeps down them, melting as it goes: how much passes through each cell."""
    rec, order, _ = T.flow(g, sea, 0.0); a = supply.ravel().copy(); m = melt.ravel()
    for k in range(len(order) - 1, -1, -1):
        c = order[k]; a[c] = max(a[c] - m[c], 0.0)
        if rec[c] != c: a[rec[c]] += a[c]
    return a.reshape(g.shape)


# ---- columns -------------------------------------------------------------------------------------------------
@nb.njit(cache=True, parallel=True)
def fill(vol, G, top, sub, depth, face, tone, tilt, grain, pal, stone, bedrock, water, seed):
    """Rock types only where they can be seen (`face`: how far down a column shows); the inside is plain stone."""
    n = len(pal)
    for i in nb.prange(G.shape[0]):
        for j in range(G.shape[1]):
            h = G[i, j]; vol[0, i, j] = bedrock; lo = max(h - face[i, j], FLOOR)
            for y in range(1, lo + 1): vol[y, i, j] = stone
            for y in range(lo + 1, h + 1):
                k = h - y
                if k == 0 and top[i, j]: vol[y, i, j] = top[i, j]; continue
                if k <= depth[i, j] and sub[i, j]: vol[y, i, j] = sub[i, j]; continue
                r = ((i * 73856093) ^ (j * 19349663) ^ (y * 83492791) ^ seed) & 1023
                b = y + tilt[i, j]
                v = tone[i, j] + .45 * np.sin(b * .47) + .6 * np.sin(b * .19 + 1.3) + .9 * grain[(i + 2 * y) % H, (j + 3 * y // 2) % W] + (r / 1023 - .5) * .45
                if y < SEA + 5: v -= .3 * min(SEA + 5 - y, 5)                       # wet, weedy rock at the waterline
                vol[y, i, j] = pal[min(max(int(np.floor(v + n / 2)), 0), n - 1)]
            for y in range(h + 1, SEA + 1): vol[y, i, j] = water


@nb.njit(cache=True, parallel=True)
def overhang(vol, G, base, crown, reach, nz, nx, tilt, soft, rock):
    """Lets the upper part of a cliff lean out: at height y the rock comes from up to `reach` blocks further into the slope."""
    H_, W_ = G.shape; count = np.zeros(H_, np.int64)
    for i in nb.prange(12, H_ - 12):                                                    # columns only ever read rock that was there before
        for j in range(12, W_ - 12):
            if reach[i, j] < .8: continue
            lo, hi = base[i, j], crown[i, j]
            for y in range(max(G[i, j] + 1, lo + 5, SEA + 5), hi + 1):
                if vol[y, i, j]: continue
                t = min(max(((y - lo) / (hi - lo) - .34) / .3, 0.), 1.)
                o = reach[i, j] * t * t * (3 - 2 * t) * (1 + .07 * np.sin((y + tilt[i, j]) * .6))
                a, b = int(round(i + nz[i, j] * o)), int(round(j + nx[i, j] * o))
                if (a != i or b != j) and G[a, b] >= y:
                    v = vol[y, a, b]
                    if v == 0: continue
                    vol[y, i, j] = rock if soft[v] else v; count[i] += 1
    return count.sum()


def paint(f, seed=52, log=print):
    rng = np.random.default_rng(seed); shape = (H, W); t0 = time.time()
    g = f['g'].copy(); low, rim, beach, shelter = (f[k] for k in ('low', 'rim', 'beach', 'shelter'))
    lake, lake_y, shelf = f['lake'], int(f['lake_y']), f['shelf']
    edge = np.minimum.reduce([np.arange(W)[None] + 0 * g, W - 1 - np.arange(W)[None] + 0 * g, np.arange(H)[:, None] + 0 * g, H - 1 - np.arange(H)[:, None] + 0 * g])
    g = FLOOR + .5 + (g - FLOOR - .5) * smooth(2, 40, edge)                                  # meet the generated ocean exactly
    G = np.floor(g).astype(np.int32)
    gz, gx = np.gradient(ndi.gaussian_filter(g, 1.2)); slope = np.hypot(gx, gz)
    broad = ndi.gaussian_filter(g, 7); hollow = broad - g                         # > 0 in gullies, < 0 on ridges
    land = G > SEA; n1, n2, n3 = (fbm(shape, p, seed + k, 4) for p, k in ((38, 400), (14, 401), (90, 402)))
    speck = np.random.default_rng(seed + 9).random(shape)

    # snow
    # Two parts: caps that break up along every rib and hollow, and narrow gullies below them that carry the snow down.
    gs = ndi.gaussian_filter(g, 1.6); steep = np.hypot(*np.gradient(ndi.gaussian_filter(g, 3))); fold = ndi.gaussian_filter(g, 6) - gs
    rimd = ndi.distance_transform_edt(~(lake | shelf)) + 2 * n2
    line = SNOW['line'] + 7 * n3 - 5 * (gz > 0) - 30 * smooth(6, 1, rimd); up = gs - line
    away = smooth(3, 9, ndi.distance_transform_edt(~(lake | shelf)))
    load = couloirs(gs + .9 * n2 + .5 * fbm(shape, 6, seed + 410, 2), ~land, smooth(-6, 10, up) * land, SNOW['melt'] * smooth(2, -90, up) + .02)
    size = np.clip((load / SNOW['gather']) ** .4, 0, 2.6) * smooth(SNOW['foot'] - 8 + 14 * n1, SNOW['foot'] + 62 + 14 * n1, gs) ** .6      # thinning out downhill
    main = (size >= 1) & (load >= .8 * ndi.maximum_filter(load, SNOW['apart']))                                    # the strongest line wins, so rock shows between
    main &= ndi.sum(main, (q := ndi.label(main, np.ones((3, 3))))[0], range(q[1] + 1))[q[0]] > 7
    d, (iz, ix) = ndi.distance_transform_edt(~main, return_indices=True)
    wide = SNOW['width'] * size[iz, ix] * (1 + .35 * n2 + .35 * noise(shape, 5, seed + 411)) - .3; cut = smooth(1, 0, d / (wide + 1.6)) * away * (steep > .5) * land
    g -= SNOW['depth'] * cut * np.clip(size[iz, ix] - .4, 0, 1.3); G = np.floor(g).astype(np.int32)      # a narrow V for the snow to lie in
    snow = ((d <= wide) | (up > SNOW['cap'] - SNOW['fringe'] * np.clip(fold, np.interp(up, [4, 26], [-2, -.3]), 2) + 6 * smooth(1.6, 3, steep) * smooth(24, 8, up) + 4 * n2) | ((rimd < 3) & (up > 0))) & land
    bare = shelf & (g - lake_y > 5.2 + 1.5 * n2) & (n2 + .6 * n1 > -.2)          # wind-scoured knolls on the plateau
    snow &= ~lake; lab, k = ndi.label(~snow); snow |= (ndi.sum(~snow, lab, range(k + 1)) < 6)[lab] & land & ~lake
    lab, k = ndi.label(snow, np.ones((3, 3))); snow &= (ndi.sum(snow, lab, range(k + 1)) > 60)[lab]
    snow &= ~bare

    # rivers: extra water from the lake and the snowfields
    extra = np.zeros(shape); extra[lake] = 3.; extra += .8 * snow
    avoid = ndi.gaussian_filter((f['stacks'] | f['fin'] | (f['roof'] > 1)).astype(float), 3) * 2
    g, rv = rivers.carve(g, ~land, avoid, land & ~snow & (gs < line - 16), extra, lake, lake_y, f['quiet'], seed, log)
    river, lev, fall = rv['river'], rv['lev'], rv['top']; G = np.floor(g).astype(np.int32); land = (G > SEA) | (river & (lev > SEA)); snow &= ~river
    snow &= ~((ndi.distance_transform_edt(~river) < 32) & (g < line - 45))         # no scraps of snow around the spring heads
    lab, k = ndi.label(snow, np.ones((3, 3))); snow &= (ndi.sum(snow, lab, range(k + 1)) > 60)[lab]
    gz, gx = np.gradient(ndi.gaussian_filter(g, 1.2)); slope = np.hypot(gx, gz); broad = ndi.gaussian_filter(g, 7); hollow = broad - g
    frozen = river & (ndi.distance_transform_edt(~snow) < 2.5) & (gs > line - 10)
    near = np.where(river, 0, ndi.distance_transform_edt(~river)); wetness = smooth(5, 1, near)
    log('snow+rivers %.0fs' % (time.time() - t0), snow.sum(), river.sum())

    # surface
    s_grass, s_snowy, s_dirt = S('grass_block'), S('grass_block[snowy=true]'), S('dirt')
    s_stone, s_bed = S('stone'), S('bedrock'); s_sand, s_gravel, s_water, s_snow = S('sand'), S('gravel'), S('water'), S('snow_block')
    top = np.zeros(shape, np.uint8); sub = np.zeros(shape, np.uint8); depth = np.zeros(shape, np.int32)
    def put(m, a, b=0, dep=2): top[m] = a; sub[m] = b; depth[m] = dep
    alt = g - SEA; quiet = f['quiet']                                            # turf only on ledges, in valleys and at the landing places
    soil = land & (slope < .52 + .25 * n1 + .2 * n2 + .85 * quiet - .35 * smooth(50, 150, alt)) & (~f['stacks'] | (alt > 9)) & (alt > 4)
    put(soil, s_grass, s_dirt, 2)
    scree = land & (slope > .75) & (slope < 1.5) & (ndi.gaussian_filter(slope, 9) > 1.25 - .2 * n1) & (hollow > -.4)
    put(scree & (speck < .75), S('andesite'), S('cobblestone'), 1); put(scree & (speck < .45) & (slope < 1.2), s_gravel, S('cobblestone'), 1)
    
    put(soil & (speck < smooth(.5, .95, slope + .15 * n2)), S('moss_block'), S('moss_block'), 1)   # no brown sides on steep turf
    put(soil & (n1 > .75) & (slope < .9) & (alt < 120), S('moss_block'), s_dirt, 1)
    sand = (beach > .30 + .10 * n2) & (G < SEA + 6) & (slope < 1.1) & (G > SEA - 17)
    put(sand, s_sand, S('sandstone'), 4); put(sand & (n1 > .7), s_gravel, S('stone'), 2)
    wetd = SEA - g; under = ~land & ~sand & (wetd < DEEP - 5 + 3 * n2)              # sediment near the island; the open sea floor is bare stone
    put(under & (slope < 1.1) & (n2 + .4 * n1 > -.35), s_gravel, s_stone, 2); put(under & (n1 + .5 * n2 > .35) & (slope < .8), s_sand, S('sandstone'), 2)
    put(land & (up > -12 + 5 * n2) & ~snow, 0); put(bare, 0); put(snow, s_snow, s_snow, 1); put(snow & (slope < .8) & (up < 4), s_snowy, s_dirt, 2)
    # stream beds: gravel, sand and clay where the water is slow, cobbles and bare rock where it is fast; banks only in patches
    calm = rv['qt'] > .4; fast = rv['fall'] >= 2; bar = ndi.gaussian_filter(noise(shape, 7, seed + 440), 1)
    put(river & ~snow, s_gravel, S('cobblestone'), 2); put(river & calm & (bar > .1), s_sand, S('sandstone'), 2); put(river & calm & (rv['depth'] > 2) & (bar < -.25), S('clay'), S('clay'), 1)
    put(river & fast & ~calm, S('cobblestone'), S('stone'), 2); put(river & fast & ~calm & (speck < .3), S('mossy_cobblestone'), S('stone'), 1); put(river & fast & ~calm & (speck > .75), S('andesite'), S('stone'), 1)
    mix = np.random.default_rng(seed + 13).random(shape); bed_ = river & ~snow
    put(bed_ & (mix < .16), S('andesite'), s_stone, 1); put(bed_ & (mix > .93), S('diorite'), s_stone, 1); put(bed_ & (mix > .16) & (mix < .26), S('mossy_cobblestone'), s_stone, 1)      # a mottled bed reads through the water
    put(rv['bar'] & land & ~snow, s_gravel, S('cobblestone'), 2); put(rv['bar'] & land & calm & ~snow & (bar > -.1), s_sand, S('sandstone'), 2); put(rv['bar'] & land & ~snow & (mix < .12), S('andesite'), S('cobblestone'), 1)
    put(rv['rock'], S('mossy_cobblestone'), S('cobblestone'), 2); put(rv['rock'] & (speck < .5), S('stone'), S('stone'), 2)
    shore = land & ~river & ~snow & ~sand & (rv['e'] < 1.6 + 1.6 * bar) & (rv['e'] > 0) & ~rv['rock'] & ~rv['bar']
    put(shore & (bar > .25) & (slope < 1.6), s_gravel, S('cobblestone'), 1); put(shore & ~calm & (slope > 1.0) & (speck < .4), S('mossy_cobblestone'), S('cobblestone'), 1)
    put(land & ~river & ~snow & ~sand & ~shore & ~rv['bar'] & ~rv['rock'] & (rv['e'] < 5 + 4 * bar) & (slope < 1.5) & (alt < 130) & (bar < .35), S('moss_block'), s_dirt, 1)
    put(land & ~river & ~snow & ~sand & ~rv['bar'] & ~rv['rock'] & (rv['e'] < 7) & (rv['e'] > .6 + bar) & (slope < .75) & (alt < 130), s_grass, s_dirt, 2)
    stream = river | (near < 2)

    # cover reaches as deep as the drop to the lowest neighbour, so steps never show what is underneath
    drop = np.clip(G - ndi.minimum_filter(G, 3), 0, 9)
    face = np.clip(G - ndi.minimum_filter(G, 3), 0, None) + 5
    depth = np.where(snow & ~stream, np.maximum(drop, 1), depth); sub[snow & ~stream & (drop > 1)] = s_snow; top[snow & ~stream & (drop > 1)] = s_snow
    turfy = (top == s_grass) & (drop > 1); sub[turfy] = S('moss_block'); depth[turfy] = np.minimum(drop[turfy], 3)

    # where cliffs lean out: patches of high wall, away from water, snow, arches and the landing places
    base, crown = ndi.minimum_filter(G, 13), ndi.maximum_filter(G, 13); wall = crown - np.maximum(base, SEA)
    clear = ndi.distance_transform_edt(~(stream | snow | lake | sand | (f['roof'] > 1))); away = smooth(5, 9, clear) * (1 - smooth(.1, .4, quiet))
    reach = np.clip(2.2 + .1 * wall, 0, 6.5) * smooth(14, 22, wall) * smooth(0, .55, fbm(shape, 34, seed + 430, 3) + .12) * away * (1 - .35 * smooth(30, 60, base - SEA)) * smooth(2, 9, ndi.distance_transform_edt(~(f['stacks'] | f['fin'])))
    reach = ndi.gaussian_filter(reach, 1.5)
    uz, ux = np.gradient(ndi.gaussian_filter(g, 5)); un = np.hypot(uz, ux) + 1e-6; reach *= smooth(1.2, 2.2, un)
    face = np.where(ndi.maximum_filter(reach, 17) > .5, np.maximum(face, G - base + 4), face)

    # rock: one tonal ramp dark -> light, chosen by strata, height and wetness, so neighbours always blend
    pal = np.array([S(x) for x in ['deepslate[axis=y]', 'cobbled_deepslate', 'tuff', 'tuff', 'stone', 'stone', 'stone', 'andesite', 'andesite', 'diorite']], np.uint8)
    form = np.clip(-1.0 * (ndi.gaussian_filter(g, 3) - g) - .35 * hollow, -2.6, 2.6)      # ridges light, gullies dark
    tone = .8 + .7 * n3 + .35 * n1 + .2 * n2 + .75 * form + 1.0 * smooth(60, 190, alt) - .8 * smooth(6, 1, near) - 1.5 * f['band'] * smooth(.2, .5, f['band'])   # the hard bands are darker: follow one from the mountain out to its stacks
    vol = np.zeros((TOP, H, W), np.uint8)
    fill(vol, G, top, sub, depth, face, tone, 9 * fbm(shape, 130, seed + 403, 3), fbm(shape, 18, seed + 404, 3), pal, s_stone, s_bed, s_water, seed)

    # snow layers smooth out the one-block steps
    zz, xx = np.nonzero(snow & ~river); L = np.clip(np.floor((g - G)[zz, xx] * 8).astype(int), 0, 7)
    layer = np.array([0] + [S(f'snow[layers={k}]') for k in range(1, 8)], np.uint8); L = np.where(top[zz, xx] == s_snowy, np.maximum(L, 1), L)
    vol[G[zz, xx] + 1, zz, xx] = layer[L]

    # water: pools of source blocks; under each lip one flowing block and then falling water, which is what Minecraft itself would settle on
    s_lip, s_fall, s_ice, s_blue = S('water[level=1]'), S('water[level=8]'), S('packed_ice'), S('blue_ice')
    for z, x in np.argwhere(river):
        a, b = lev[z, x], fall[z, x]; ice = frozen[z, x]
        vol[G[z, x] + 1:a + 1, z, x] = s_water
        if ice: vol[a, z, x] = s_ice
        if b > a: vol[a + 1:b, z, x] = s_ice if ice else s_fall; vol[b, z, x] = s_ice if ice else s_lip
    # lake ice: plates of packed ice between blue cracks, drifted with snow towards the shore
    q = np.argwhere(lake); c = q[rng.choice(len(q), max(len(q) // 130, 4), replace=False)]
    from scipy.spatial import cKDTree
    e = cKDTree(c).query(q + np.stack([2.5 * n2[lake], 2.5 * n1[lake]], 1), 2)[0]; crack = e[:, 1] - e[:, 0] < 1.1
    edge_d = ndi.distance_transform_edt(lake)
    for (z, x), k in zip(q, crack):
        vol[G[z, x] + 1:lake_y, z, x] = s_water; drift = edge_d[z, x] < 2.2 + 3.5 * n2[z, x] or n1[z, x] > 1.05
        vol[lake_y, z, x] = s_snow if drift else s_blue if k else (S('ice') if n3[z, x] + n2[z, x] > .5 else s_ice)

    # arches and caves: cut the joints through at sea level
    for z, x in np.argwhere(f['roof'] > 1):
        c = min(int(SEA + f['roof'][z, x]), G[z, x] - 3); vol[SEA - 3:SEA + 1, z, x] = s_water; vol[SEA + 1:c + 1, z, x] = 0
    for sl in ndi.find_objects(ndi.label(ndi.binary_dilation(f['roof'] > 1, iterations=3))[0]):          # drop what lost its support
        box = vol[(slice(SEA - 4, SEA + 100), *sl)]; lab, _n = ndi.label((box > 0) & (box != s_water)); held = np.unique(lab[0]); box[(lab > 0) & ~np.isin(lab, held)] = 0

    soft = np.array([n.startswith(('sand', 'gravel', 'water', 'snow', 'short', 'air')) for n in NAMES] + [False] * (256 - len(NAMES)))
    leaning = overhang(vol, G, base, crown, reach, uz / un, ux / un, 9 * fbm(shape, 60, seed + 431, 2), soft, S('stone'))
    box = vol[SEA - 4:SEA + PEAK + 8]; lab, _n = ndi.label((box > 0) & ~np.isin(box, [s_water, s_lip, s_fall])); held = np.zeros(_n + 1, bool); held[lab[0]] = True; held[0] = True
    box[~held[lab]] = 0; del lab                                                 # crumbs that hang on to nothing
    log('blocks in leaning cliffs', leaning)

    # ground cover
    open_ = land & (G > SEA) & (vol[np.minimum(G + 1, TOP - 1), np.arange(H)[:, None], np.arange(W)[None]] == 0) & ~river & ~lake
    turf = open_ & np.isin(vol[G, np.arange(H)[:, None], np.arange(W)[None]], [s_grass, S('moss_block')])
    r2 = np.random.default_rng(seed + 11).random(shape); patch = fbm(shape, 11, seed + 420, 2)
    def plant(m, name): zz, xx = np.nonzero(m & turf & (vol[G + 1, np.arange(H)[:, None], np.arange(W)[None]] == 0)); vol[G[zz, xx] + 1, zz, xx] = S(name)
    plant((r2 < .10 + .22 * (patch > 0)) & (alt < 140), 'short_grass')

    plant((near < 7) & (patch > .1) & (r2 > .955) & (alt < 90), 'bush'); plant((near < 4) & (r2 < .02) & (alt < 60), 'firefly_bush')
    plant((near < 6) & (r2 > .5) & (r2 < .72) & (alt < 130), 'short_grass'); plant((near > 1) & (near < 9) & (r2 > .9) & (alt < 130), 'fern')

    # under water
    depth_w = SEA - G; bed = ~land & np.isin(top, [s_sand, s_gravel])
    zz, xx = np.nonzero(bed & (depth_w > 1) & (depth_w < 22) & (n1 > -.1) & (r2 < .28)); vol[G[zz, xx] + 1, zz, xx] = S('seagrass')
    for z, x in np.argwhere(bed & (depth_w > 7) & (depth_w < 30) & (n2 > .75) & (n3 > 0) & (r2 > .90) & (edge > 60)):
        h = int((depth_w[z, x] - 2) * (.25 + .5 * speck[z, x])); vol[G[z, x] + 1:G[z, x] + h, z, x] = S('kelp_plant'); vol[G[z, x] + h, z, x] = S('kelp[age=25]')

    zz, xx = np.nonzero(river & ~frozen & (lev - G > 1) & (rv['fall'] < 3) & (r2 < .3) & (n2 > -.2) & (fall == lev)); vol[G[zz, xx] + 1, zz, xx] = S('seagrass')

    # biomes, one per column
    bn = ['ocean', 'lukewarm_ocean', 'beach', 'taiga', 'meadow', 'snowy_slopes', 'grove', 'frozen_peaks']
    bi = np.zeros(shape, np.uint8); B = lambda k: bn.index(k)
    bi[(ndi.distance_transform_edt(~land) + 8 * n1 < 62)] = B('lukewarm_ocean'); bi[land] = B('meadow')
    bi[sand & land] = B('beach'); bi[land & (g > line - 16)] = B('grove'); bi[snow | (rim > 0)] = B('snowy_slopes'); bi[snow & (alt > 190)] = B('frozen_peaks')
    bi[(near < 4) & ~snow & ~frozen] = B('lukewarm_ocean')                       # the same clear blue as the sea, and it never freezes
    log('painted %.0fs' % (time.time() - t0), 'states', len(NAMES))
    return vol, bi, ['minecraft:' + b for b in bn], dict(G=G, snow=snow, river=river, slope=slope, lev=lev, R=rv['R'], frozen=frozen)


# ---- export --------------------------------------------------------------------------------------------------
_job = {}


def _region(key):
    vol, bi, bn, out = _job['a']; rx, rz = key; chunks = {}
    for cz in range(rz * 32, rz * 32 + 32):
        for cx in range(rx * 32, rx * 32 + 32):
            z, x = cz * 16 - Z0, cx * 16 - X0
            if 0 <= z < H and 0 <= x < W:
                v = vol[:, z:z + 16, x:x + 16]; b = np.broadcast_to(bi[z:z + 16, x:x + 16], (TOP, 16, 16))
                chunks[cx, cz] = zlib.compress(mc.nbt(mc.chunk(cx, cz, v, BOTTOM, NAMES, b, bn)), 6)
    if chunks: mc.write_region(f'{out}/dimensions/minecraft/overworld/region/r.{rx}.{rz}.mca', chunks)
    return len(chunks)


def export(vol, bi, bn, out, title, spawn, yaw):
    layers = [('bedrock', 1), ('stone', FLOOR), ('water', DEEP)]                       # an ordinary superflat world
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
    s, ids, rgb = palette_rgb(vol); g = f['g']; tops = np.where((ids == S('water')) & (g < SEA + 1), g, s + 1.)
    pv = sys.argv[3]
    preview.topdown(tops, rgb, SEA + .4, pv + '_top.png')
    for k, (eye, at) in dict(a=((60, 230, 1060), (740, 60, 490)), b=((1440, 210, 60), (760, 60, 480)), c=((820, 130, 1010), (800, 90, 500)), d=((500, 45, 860), (560, 50, 620))).items():
        preview.shot(tops, rgb, SEA + .4, (eye[0], eye[1] + SEA, eye[2]), (at[0], at[1] + SEA, at[2]), f'{pv}_{k}.png', (1200, 600), fov=50)
    if out != '-':
        if os.path.exists(out): shutil.rmtree(out)
        q = np.argwhere((np.abs(f['u'] - T.PLAINS[3][0]) < .02) & (f['low'] > .9) & (m['G'] > SEA + 1) & (f['d'] > 0)); z, x = q[len(q) // 2]
        print('chunks', export(vol, bi, bn, out, 'Spine Island', [int(x) + X0, int(m['G'][z, x]) + 1 + BOTTOM, int(z) + Z0], 180.), '%.0fs' % (time.time() - t))
