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
solid = vol[P.SEA - 30:P.SEA + 255, 20:1000, 60:1480]; plants = [i for i, k in enumerate(P.NAMES) if k.startswith(('water', 'air', 'short_grass', 'seagrass', 'kelp', 'snow['))]
lab, k = ndi.label(~np.isin(solid, plants)); size = np.bincount(lab.ravel()); grounded = np.unique(lab[0]); loose = [i for i in range(1, k + 1) if i not in grounded]
print('floating pieces:', len(loose), 'blocks', int(size[loose].sum()) if loose else 0)
