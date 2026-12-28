"""Fast raymarched previews of a heightmap, so terrain can be judged without starting Minecraft."""
import numpy as np, numba as nb
from PIL import Image


@nb.njit(cache=True)
def _sample(h, x, z):
    H, W = h.shape
    if x < 0 or z < 0 or x >= W - 1 or z >= H - 1:
        return -100.0
    i, j = int(z), int(x); f, g = z - i, x - j
    return (h[i, j] * (1 - g) + h[i, j + 1] * g) * (1 - f) + (h[i + 1, j] * (1 - g) + h[i + 1, j + 1] * g) * f


@nb.njit(cache=True, parallel=True)
def _shadow(h, sx, sy, sz, top):
    H, W = h.shape; out = np.ones((H, W), np.float32)
    for i in nb.prange(H):
        for j in range(W):
            x, y, z = float(j), h[i, j] + 1.0, float(i)
            t = 1.0
            while y < top:
                x += sx * 1.5; y += sy * 1.5; z += sz * 1.5
                if x < 0 or z < 0 or x >= W - 1 or z >= H - 1: break
                d = y - _sample(h, x, z)
                if d < 0: t = 0.0; break
            out[i, j] = t
    return out


@nb.njit(cache=True, parallel=True)
def _render(h, col, sea, eye, fw, rt, up, w, hh, tan, top):
    img = np.empty((hh, w, 3), np.float32)
    for r in nb.prange(hh):
        for c in range(w):
            u = (2 * (c + .5) / w - 1) * tan * w / hh; v = (1 - 2 * (r + .5) / hh) * tan
            d = fw + u * rt + v * up; d /= np.sqrt((d * d).sum())
            t = 1.0; hit = 0; x = y = z = 0.0
            if eye[1] > top:
                if d[1] >= 0: t = 1e9
                else: t = (top - eye[1]) / d[1]
            while t < 3500:
                x = eye[0] + d[0] * t; y = eye[1] + d[1] * t; z = eye[2] + d[2] * t
                if y > top and d[1] > 0: break
                g = max(_sample(h, x, z), sea)
                if y <= g:
                    hit = 1; break
                t += max(0.35, (y - g) * 0.35)
            sky = np.array([.62, .76, .92]) * (1 - max(d[1], 0) * .5)
            if hit:
                g = _sample(h, x, z)
                if g <= sea:
                    dep = min(max(sea - g, 0), 30) / 30
                    b = np.array([.22, .55, .60]) * (1 - dep) ** 2 + np.array([.07, .20, .36]) * (1 - (1 - dep) ** 2)
                else:
                    b = np.array([col[int(z), int(x), 0], col[int(z), int(x), 1], col[int(z), int(x), 2]], np.float64)
                f = 1 - np.exp(-(t / 2600) ** 1.5)
                img[r, c] = b * (1 - f) + sky * f
            else:
                img[r, c] = sky
    return img


def sun(h, sea, direction=(-.62, .62, .48)):
    s = np.array(direction); s = s / np.linalg.norm(s)
    g = np.maximum(h, sea).astype(np.float32)
    gz, gx = np.gradient(g)
    lam = np.clip((-gx * s[0] + s[1] - gz * s[2]) / np.sqrt(1 + gx * gx + gz * gz), 0, 1)
    return .56 + .55 * lam * _shadow(g, *s, float(g.max()) + 2)


def shot(h, rgb, sea, eye, at, path, size=(1200, 620), fov=60):
    """rgb: unlit colour map in 0..1."""
    lit = (np.clip(rgb * sun(h, sea)[..., None], 0, 1)).astype(np.float64)
    eye = np.array(eye, float); f = np.array(at, float) - eye; f /= np.linalg.norm(f)
    r = np.cross(f, [0, 1, 0]); r /= np.linalg.norm(r); u = np.cross(r, f)
    im = _render(h.astype(np.float32), lit, float(sea), eye, f, r, u, *size, np.tan(np.radians(fov / 2)), float(h.max()) + 2)
    Image.fromarray((np.clip(im, 0, 1) * 255).astype('u1')).save(path)


def topdown(h, rgb, sea, path):
    lit = np.clip(rgb * sun(h, sea)[..., None], 0, 1)
    d = np.clip((sea - h) / 30, 0, 1)[..., None]
    water = np.array([.25, .58, .62]) * (1 - d) ** 2 + np.array([.07, .2, .36]) * (1 - (1 - d) ** 2)
    Image.fromarray((np.where(h[..., None] > sea, lit, water) * 255).astype('u1')).save(path)
