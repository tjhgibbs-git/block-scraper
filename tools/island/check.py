"""Checks a painted island: no water that would spill, nothing floating, seabed meets the generated ocean."""
import sys, numpy as np, paint as P
f = dict(np.load(sys.argv[1])); vol, bi, bn, m = P.paint(f, log=lambda *a: None); n = np.array(P.NAMES)
w = vol == P.S('water'); air = vol == 0; bad = np.zeros_like(w)
for ax, s in ((1, 1), (1, -1), (2, 1), (2, -1)): bad |= w & np.roll(air, s, ax)
bad[1:] |= w[1:] & air[:-1]; bad[:, [0, -1]] = False; bad[:, :, [0, -1]] = False
y, z, x = np.nonzero(bad); print('source water beside air:', len(y), 'of', w.sum(), 'by height', np.unique(y // 20 * 20 - P.SEA, return_counts=True), [(int(x[i]) + P.X0, int(y[i]) + P.BOTTOM, int(z[i]) + P.Z0) for i in range(0, len(y), max(1, len(y) // 5))][:6])
print('sand/gravel over air:', int((np.isin(vol[1:], [P.S('sand'), P.S('gravel')]) & air[:-1]).sum()))
e = np.concatenate([vol[:, 0], vol[:, -1], vol[:, :, 0], vol[:, :, -1]], 1); print('edge ok:', bool((e[0] == P.S('bedrock')).all() and (e[1:P.FLOOR + 1] == P.S('stone')).all() and (e[P.FLOOR + 1:P.SEA + 1] == P.S('water')).all() and (e[P.SEA + 1:] == 0).all()))
from scipy import ndimage as ndi
solid = vol[P.SEA - 30:P.SEA + 255, 20:1000, 60:1480]; plants = [i for i, k in enumerate(P.NAMES) if k.startswith(('water', 'air', 'short_grass', 'fern', 'bush', 'firefly', 'seagrass', 'kelp', 'snow['))]
lab, k = ndi.label(~np.isin(solid, plants)); size = np.bincount(lab.ravel()); grounded = np.unique(lab[0]); loose = [i for i in range(1, k + 1) if i not in grounded]
print('floating pieces:', len(loose), 'blocks', int(size[loose].sum()) if loose else 0)

# rivers: can the water be followed from every spring to the sea, and would Minecraft leave it as it is?
import numba as nb
S = P.S; lo = P.SEA - 6; names = P.NAMES + ['?'] * (256 - len(P.NAMES)); r, lev = m['river'], m['lev']
kind = np.array([1 if k in ('water', 'seagrass') else 2 if k == 'water[level=1]' else 3 if k == 'water[level=8]' else 4 if k == 'packed_ice' else 0 if k.startswith(('air', 'short_grass', 'fern', 'bush', 'firefly_bush', 'snow[')) else 5 for k in names], np.uint8)      # source, lip, falling, ice, soft, firm
del lab, solid, w, air, bad; K = kind[vol[lo:P.SEA + 200]]; lab = ndi.label((K > 0) & (K < 5))[0]; ocean = lab[6, 0, 0]; zz, xx = np.nonzero(r); joined = lab[lev[zz, xx] - lo, zz, xx] == ocean
cutoff = [q for q in m['R'] if not any(r[z, x] and lab[lev[z, x] - lo, z, x] == ocean for z, x in np.round(q['q'][:16]).astype(int))]
print('river columns joined to the sea:', int(joined.sum()), 'of', len(zz), '| rivers cut off:', len(cutoff), 'of', len(m['R']))
for q in cutoff:
    i = max([i for i, (z, x) in enumerate(np.round(q['q']).astype(int)) if r[z, x] and lab[lev[z, x] - lo, z, x] != ocean], default=0); z, x = q['q'][i].astype(int); print('   breaks at', x + P.X0, q['lev'][i] + P.BOTTOM, z + P.Z0)


@nb.njit
def unstable(K, r):
    """Cells next to rivers that would change on a water update: spill, drip, flowing water turning into a source, water without supply."""
    n = [0, 0, 0, 0]; at = [(0, 0, 0)] * 4
    for y in range(1, K.shape[0] - 1):
        for z in range(3, K.shape[1] - 3):
            for x in range(3, K.shape[2] - 3):
                k = K[y, z, x]
                if k > 3 or k == 1 or not r[z - 2:z + 3, x - 2:x + 3].any(): continue
                src = 0; wet = False
                for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                    o = K[y, z + dz, x + dx]; src += o == 1; wet |= o == 1 or (o in (2, 3) and K[y - 1, z + dz, x + dx] == 5)
                t = -1
                if k == 0 and 0 < K[y + 1, z, x] < 4: t = 1
                elif k == 0 and wet: t = 0
                elif k in (2, 3) and src >= 2 and K[y - 1, z, x] in (1, 5): t = 2
                elif (k == 2 and src == 0) or (k == 3 and not 0 < K[y + 1, z, x] < 4): t = 3
                if t >= 0: n[t] += 1; at[t] = (x, y, z)
    return n, at


n, at = unstable(K, r); print('water that would move:', {k: (c, (x + P.X0, y + lo + P.BOTTOM, z + P.Z0) if c else '') for k, c, (x, y, z) in zip(('spill', 'drip', 'turn to source', 'dry up'), n, at)})
