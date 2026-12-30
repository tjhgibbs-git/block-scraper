"""Rivers: few, real channels. Each is traced from a spring to the sea, given a stepped profile (pools, rapids, falls), then carved."""
import numpy as np
from scipy import ndimage as ndi
from scipy.spatial import cKDTree
import terrain as T
from terrain import fbm, noise, smooth, SEA


def trace(g, sea, avoid, start_ok, extra, lake, seed, need=2600., spring=700., apart=46, most=13):
    """Follow the drainage. Returns polylines of (z, x), downstream order, with drained area; tributaries end on their main river."""
    shape = g.shape; Ww = shape[1]
    s = ndi.gaussian_filter(np.where(sea, SEA - 4, g), 2.5); slope = np.hypot(*np.gradient(s))
    route = s + (4 * fbm(shape, 24, seed + 900, 2)) * smooth(.45, .12, slope) + 80 * avoid      # wander on flat ground
    rec, order, _f = T.flow(np.where(sea, SEA - 4., np.maximum(route, SEA + .01)), sea, 0.0)
    a = 1 + extra.ravel().astype(float); don = {}
    for c in order[::-1]:
        r = rec[c]
        if r != c:
            a[r] += a[c]
            if a[c] >= spring: don.setdefault(r, []).append(c)
    S = sea.ravel(); L = lake.ravel(); ok = start_ok.ravel()
    mouths = sorted((c for c in np.nonzero(~S & (a >= need))[0] if S[rec[c]]), key=lambda c: -a[c]); used = []; out = []

    def climb(c):
        p = [c]
        while True:
            up = sorted(don.get(p[-1], []), key=lambda c: -a[c])
            if not up or L[p[-1]]: return p
            p.append(up[0])

    def trim(p):                                                                 # springs lie below the snow, unless the river drains the lake
        if L[p[-1]]: return p
        k = len(p)
        while k and not ok[p[k - 1]]: k -= 1
        return p[:k]

    for m in mouths:
        z, x = divmod(m, Ww)
        if len(used) >= most or any(np.hypot(z - v, x - w) < apart for v, w in used): continue
        p = trim(climb(m))
        if len(p) < 30: continue
        used.append((z, x)); onriver = set(p); q = p[0]; sea_tail = [rec[m]]
        out.append(dict(cells=(sea_tail[::-1] + p)[::-1], area=a, joins=None)); main = len(out) - 1; n = 0
        for i, c in enumerate(p[12:-12], 12):
            for b in don.get(c, []):
                if b in onriver or a[b] < spring * 1.6 or n >= 2: continue
                t = trim(climb(b))
                if len(t) > 34: out.append(dict(cells=([c] + t)[::-1], area=a, joins=main)); n += 1
    for r in out:
        c = np.array(r['cells']); r['a'] = a[c]; r['p'] = np.stack(np.divmod(c, Ww), 1).astype(float); r['lake'] = bool(L[c[0]]); del r['cells'], r['area']
    return out


def shape_path(r, slope, seed):
    """From a staircase of cells to a curve: smoothed, and swinging from side to side where the ground is flat."""
    p = r['p']; n = len(p); q = np.pad(p, ((9, 9), (0, 0)), 'reflect', reflect_type='odd')
    q = ndi.gaussian_filter1d(q, 3.2, axis=0)[9:-9]; ramp = np.minimum(np.arange(n), n - 1 - np.arange(n)); q = p + (q - p) * smooth(0, 5, ramp)[:, None]
    step = np.r_[0, np.cumsum(np.hypot(*np.diff(q, axis=0).T))]; s = np.arange(0, step[-1], .5); q = np.stack([np.interp(s, step, q[:, k]) for k in (0, 1)], 1)
    a = np.interp(s, step, r['a']); flat = smooth(.5, .15, ndi.map_coordinates(ndi.gaussian_filter(slope, 5), q.T, order=1))
    t = np.gradient(ndi.gaussian_filter1d(q, 8, axis=0), axis=0); t /= np.hypot(*t.T)[:, None] + 1e-9
    rng = np.random.default_rng(seed); jit = ndi.gaussian_filter1d(rng.normal(size=len(s) + 200), 24)[100:-100]; jit /= jit.std() + 1e-9
    phase = np.cumsum(2 * np.pi / (44 + 8 * jit) * .5) + rng.random() * 6.3; swing = 6.5 * np.sin(phase) * (1 + .35 * jit) * ndi.gaussian_filter1d(flat, 12)
    swing *= (1 if r['joins'] is None else .5) * smooth(0, 24, s) * smooth(0, 14 if r['joins'] is None else 24, s[-1] - s)
    r['q'] = q + np.stack([-t[:, 1], t[:, 0]], 1) * swing[:, None]; r['s'] = s; r['a'] = a
    if r['joins'] is None:                                                       # run on, well into the sea
        d = r['q'][-1] - r['q'][-10]; d /= np.hypot(*d) + 1e-9; k = np.arange(1, 17)[:, None] * .5
        r['q'] = np.r_[r['q'], r['q'][-1] + d * k]; r['s'] = np.r_[s, s[-1] + k[:, 0]]; r['a'] = np.r_[a, np.full(16, a[-1])]


def profile(r, g, sea, end=None):
    """Water level per point: level pools joined by steps. The steeper the ground, the higher the steps; cliffs are taken in one fall."""
    q = r['q'].T; n = len(r['s']); p = np.minimum.accumulate(ndi.map_coordinates(ndi.gaussian_filter(g, .8), q, order=1)); wet = ndi.map_coordinates(sea.astype(float), q, order=1) > .5
    if wet.any(): p[np.argmax(wet):] = SEA - 3
    steep = (np.r_[p[:1].repeat(5), p[:-5]] - np.r_[p[5:], p[-1:].repeat(5)]) / 5.0
    lev = np.zeros(n, int); fall = np.zeros(n); pool = np.zeros(n); i = 0; prev = 10 ** 6
    rng = np.random.default_rng(int(abs(q[0, 0] * 7 + q[1, 0])))
    while i < n:
        j = i; vary = rng.uniform(.7, 1.5)
        top = p[i]; most = rng.uniform(12, 24)
        while j < n and steep[j] > 2.0 and top - p[j] < most: j += 1                                   # the face of a cliff belongs to the pool at its foot
        if j - i < 4: j = i
        k = min(j, n - 1); sl = np.clip(steep[k:k + 12].mean(), 0, 4); tall = (1 if sl < .16 else 2 if sl < .45 else 3 if sl < .9 else 4 + 2 * sl) * vary
        long = int(2 * (5.5 if sl < .45 else 4 if sl < 1 else 3) * vary); e = k + 1                 # in half blocks
        while e < n and (p[k] - p[e] < tall or e - k < long) and (steep[e] <= 2.0 or e - k < 5): e += 1
        L = max(int(np.floor(p[i:e].min())) - 1, SEA) if p[e - 1] > SEA + 1.2 else SEA
        base = SEA if end is None else end; L = max(min(L, prev), base)
        if L == base + 1: L = base                                               # a one-block drop would creep once Minecraft updates it
        if prev - L == 1: L = prev
        lev[i:e] = L; drop = 0 if prev > 10 ** 5 else prev - L; w = np.linspace(0, 1, e - i)
        fall[i:e] = drop; pool[i:e] = np.sin(np.pi * np.clip(w * 1.1, 0, 1)) ** .7; prev = L; i = e
    r['lev'], r['fall'], r['pool'] = lev, fall, pool; r['cut'] = np.maximum(p - lev, 0)
    return r


def carve(g, sea, avoid, start_ok, extra, lake, lake_y, quiet, seed=52, log=print):
    """Returns the carved surface and, per cell, the water level (-1: none), depth of the water, distance from the bank and how rough the water is."""
    shape = g.shape; slope = np.hypot(*np.gradient(ndi.gaussian_filter(g, 2)))
    R = trace(g, sea, avoid, start_ok, extra, lake, seed)
    for i, r in enumerate(R): shape_path(r, slope, seed + i)
    for r in R:
        if r['joins'] is None: profile(r, g, sea)
        else:
            m = R[r['joins']]; k = cKDTree(m['q']).query(r['q'])[1]; near = np.hypot(*(m['q'][k] - r['q']).T) < 1.5; cut = np.argmax(near) + 1 if near.any() else len(near)
            for key in ('q', 's', 'a'): r[key] = r[key][:cut]
            profile(r, g, sea, end=m['lev'][k[cut - 1]])
    P, V = [], []
    for r in R:
        s, a = r['s'], r['a']; w = 1.0 + .5 * np.sqrt(np.clip(a - 500, 0, None) / 2200)              # half width
        qt = ndi.map_coordinates(quiet, r['q'].T, order=1); w = np.clip(w, 1.0, 2.6) * (1 + .3 * qt)
        w *= .78 + .42 * r['pool'] + .10 * np.minimum(r['fall'], 8) * r['pool'] / 2; w *= .75 + .25 * smooth(0, 14, s)
        toend = s[-1] - s; w *= 1 + (.9 * smooth(22, 6, toend) * qt if r['joins'] is None else 0)       # opens out across a beach
        w = np.maximum(w, 1.15)
        dep = 1.0 + .45 * w * r['pool'] + .16 * np.minimum(r['fall'], 12) * r['pool']
        t = np.gradient(ndi.gaussian_filter1d(r['q'], 5, axis=0), axis=0); a_ = np.unwrap(np.arctan2(t[:, 0], t[:, 1])); bend = np.clip(ndi.gaussian_filter1d(np.gradient(a_), 6) * 22, -1, 1)
        P.append(r['q']); V.append(np.stack([w, r['lev'], dep, r['cut'], np.minimum(r['fall'], 20), np.clip(qt, 0, 1), np.cos(a_), np.sin(a_), bend], 1))
    P, V = np.concatenate(P), np.concatenate(V)
    zz, xx = np.mgrid[0:shape[0], 0:shape[1]]; close = ndi.distance_transform_edt(~_mark(P, shape)) < 24; c = np.argwhere(close)
    wob = np.stack([noise(shape, 4, seed + 910)[close], noise(shape, 4, seed + 911)[close]], 1) * .8     # ragged edges and steps
    d, k = cKDTree(P).query(c + wob, 24); e = d - V[k, 0]; b = np.argmin(e, 1); row = np.arange(len(c)); e, k = e[row, b], k[row, b]
    full = lambda v, fill: (lambda o: (o.__setitem__(close, v), o)[1])(np.full(shape, fill, float))
    e = full(e, 99.); w, lev, dep, cut, fall, qt, cx, cz, bend = (full(V[k, i], 0.) for i in range(9)); off = c - P[k]
    inner = full(cx[close] * off[:, 0] - cz[close] * off[:, 1], 0.); inner = np.sign(inner) * bend * smooth(.5, 2, np.abs(inner))          # +1 on the inside of a bend, -1 on the outside
    lev = np.where(close, lev, -1).astype(int)
    e += .45 * fbm(shape, 7, seed + 912, 2)
    core = ndi.binary_dilation(_mark(P, shape)); e = np.where(core, np.minimum(e, -.1), e)                # the middle always stays open
    river = (e <= 0) & ~lake & (~sea | (lev == SEA)); lev = np.where(river, lev, -1)
    lv = np.where(close, full(V[k, 1], 0.), -1)
    # banks: turf runs down to the water on flat ground, broken rock in the gorges
    rise = (1.0 + .9 * noise(shape, 9, seed + 913) * .5 + .22 * np.minimum(cut, 16)) * (1 - qt) + .30 * qt
    rise *= np.where(cut > 5, np.exp(.8 * fbm(shape, 8, seed + 917, 2)), 1)                               # gorge walls break up into buttresses and shelves
    rise = np.where(inner > 0, rise * (1 - .75 * inner), rise * (1 - 1.6 * inner * (qt > .3)))
    ledge = np.where(cut > 5, 2.6 * noise(shape, 5, seed + 918) * smooth(.8, 3, e), 0)
    bank = lv + .75 + ledge + np.clip(e, 0, None) * np.clip(rise, .22, 6) + .5 * fbm(shape, 6, seed + 914, 2) * smooth(1, 4, e)
    h = np.where((e > 0) & (e < 22) & ~lake & ~sea & close, np.minimum(g, bank), g)
    bed = lv - np.maximum(np.round(dep * np.clip(1 - ((e + w) / np.maximum(w, .5)) ** 2 * .75, .3, 1)), 1)
    h = np.where(river, np.where(sea, np.minimum(g, bed + .5), bed + .5), h)
    # the inside of a bend is shallow and builds a bar; so do wide, slow stretches
    bar = (inner > .3) & (e > -.45 * w) & (e < 1.5 + 3 * inner) & (cut < 6) & ~sea & ~lake & close
    bars = noise(shape, 6, seed + 919); high = bar & ~river; h = np.where(high, np.minimum(h, lv + .6 + (bars > .35) * 1.), h); h = np.where(bar & river, np.maximum(h, lev - .5), h)
    isle = river & (w > 2.6) & (qt > .5) & (fall < 2) & (bars > .72) & ~core & (e < -.9) & ~sea; river &= ~isle; h = np.where(isle, lv + .6, h); bar |= isle
    # boulders in the rough water
    rock = river & (fall >= 2) & (qt < .5) & (noise(shape, 3, seed + 915) > .5) & (e > -.6 * w) & (w > 1.4) & ~sea & ~core
    river &= ~rock; h = np.where(rock, lv + .5 + (noise(shape, 2, seed + 916) > .3), h); lev = np.where(river, lev, -1)
    # pools that touch differ by at least two blocks (see profile), also where two rivers meet
    for _ in range(6):
        done = True
        for l in np.unique(lev[river])[::-1]:
            lower = lev == l - 1
            if not lower.any(): continue
            lab, n = ndi.label(lev == l); hit = np.unique(lab[ndi.binary_dilation(lower)]); hit = hit[hit > 0]
            if len(hit): lev[np.isin(lab, hit)] = l - 1; done = False
        if done: break
    h = np.where(river, np.minimum(h, lev - .5), h)
    lip = np.zeros(shape, bool)
    for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)): lip |= river & (lambda o: (o >= 0) & (o < lev))(np.roll(lev, (dz, dx), (0, 1)))
    h = np.where(lip, lev - .5, h)
    # nothing may leak: whatever borders the water stands at least as high
    hold = np.full(shape, -1)
    for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)): hold = np.maximum(hold, np.roll(lev, (dz, dx), (0, 1)))
    beside = ~river & (e > 0) & (e < 3.5) & (noise(shape, 3, seed + 920) > .8 - .12 * np.minimum(fall, 3)) & ~sea & ~lake & close & (qt < .9)
    h = np.where(beside, np.maximum(h, np.minimum(h + 1, lv + 2.6)), h); rock |= beside
    low = ~river & (hold >= 0) & (np.floor(h) < hold) & ~lake & ~(sea & (hold <= SEA)); h = np.where(low, hold + .5, h)
    top = np.where(river, np.maximum(hold, lev), -1)                                                     # level the water arrives from
    log('rivers', sum(r['joins'] is None for r in R), 'tributaries', sum(r['joins'] is not None for r in R), 'length', [int(r['s'][-1]) for r in R], 'last drop', [int(r['lev'][r['lev'] > SEA][-1] - SEA) if (r['lev'] > SEA).any() else 0 for r in R if r['joins'] is None], 'cells', river.sum())
    return h, dict(lev=lev, top=top, river=river, e=e, fall=fall, qt=qt, depth=lv - np.floor(h), rock=rock, bar=bar, R=R)


def _mark(P, shape):
    m = np.zeros(shape, bool); q = np.round(P).astype(int); q = q[(q >= 0).all(1) & (q[:, 0] < shape[0]) & (q[:, 1] < shape[1])]; m[q[:, 0], q[:, 1]] = True; return m
