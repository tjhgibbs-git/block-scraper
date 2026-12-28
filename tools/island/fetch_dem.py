"""Downloads real elevation (AWS Terrain Tiles, Terrarium encoding) for a lat/lon box into an .npz.

    python3 fetch_dem.py out.npz [south west north east zoom]     default: Moskenesoya, Lofoten
Data: Mapzen/Tilezen Terrain Tiles; attribution: https://github.com/tilezen/joerd/blob/master/docs/attribution.md
"""
import io, math, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image


def tile(z, x, y):
    u = f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
    a = np.asarray(Image.open(io.BytesIO(urllib.request.urlopen(u, timeout=60).read())).convert('RGB')).astype(float)
    return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768


def pixel(lat, lon, z):
    n = 256 * 2 ** z
    return (lon + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n


def fetch(out, south, west, north, east, z):
    x0, y1 = pixel(south, west, z); x1, y0 = pixel(north, east, z)
    X = range(int(x0) // 256, int(x1) // 256 + 1); Y = range(int(y0) // 256, int(y1) // 256 + 1)
    with ThreadPoolExecutor(16) as e: t = list(e.map(lambda p: tile(z, p[1], p[0]), [(y, x) for y in Y for x in X]))
    a = np.block([[t[i * len(X) + j] for j in range(len(X))] for i in range(len(Y))])
    a = a[int(y0) - Y[0] * 256:int(y1) - Y[0] * 256, int(x0) - X[0] * 256:int(x1) - X[0] * 256]
    res = 40075016 / (256 * 2 ** z) * math.cos(math.radians((south + north) / 2))
    np.savez(out, h=a.astype('f4'), res=res); print(out, a.shape, '%.1f m/px' % res, 'max %.0f m' % a.max())


if __name__ == '__main__':
    v = sys.argv[2:]
    fetch(sys.argv[1], *([float(k) for k in v[:4]] + [int(v[4])] if v else (67.79, 12.72, 68.12, 13.45, 12)))
