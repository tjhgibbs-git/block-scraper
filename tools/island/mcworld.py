"""Minimal writer for Minecraft 26.4 worlds (DataVersion 5136), checked against a world the game itself saved.

26.x differs from older formats: regions live in dimensions/minecraft/overworld/region, chunk palettes use id/properties,
biomes are stored per block, and world generation settings are in data/minecraft/world_gen_settings.dat.
"""
import gzip, struct, time, zlib, shutil
from pathlib import Path
import numpy as np

DATA_VERSION = 5136


# ---- NBT: python dict/list/str plus the small wrappers below ---------------------------------------------------
class B(int): pass
class I(int): pass
class L(int): pass
class F(float): pass
class LA:                                     # long array, given as uint64
    def __init__(self, a): self.a = a
class IA:
    def __init__(self, a): self.a = np.asarray(a)


def tag(v):
    return {B: 1, I: 3, L: 4, F: 5, str: 8, list: 9, dict: 10, IA: 11, LA: 12}[type(v)]


def name(s):
    b = s.encode(); return struct.pack('>H', len(b)) + b


def body(v):
    t = tag(v)
    if t == 1: return struct.pack('>b', v)
    if t == 3: return struct.pack('>i', v)
    if t == 4: return struct.pack('>q', v)
    if t == 5: return struct.pack('>f', v)
    if t == 8: return name(v)
    if t == 11: return struct.pack('>i', v.a.size) + v.a.astype('>i4').tobytes()
    if t == 12: return struct.pack('>i', v.a.size) + v.a.astype('>u8').tobytes()
    if t == 9:
        k = tag(v[0]) if v else 0
        return struct.pack('>bi', k, len(v)) + b''.join(body(x) for x in v)
    return b''.join(struct.pack('>b', tag(x)) + name(k) + body(x) for k, x in v.items()) + b'\0'


def nbt(v): return b'\x0a\0\0' + body(v)


# ---- chunks --------------------------------------------------------------------------------------------------
def state(s):
    """'oak_log[axis=y]' -> palette entry."""
    s, _, p = s.partition('[')
    o = {'id': 'minecraft:' + s}
    if p: o['properties'] = dict(kv.split('=') for kv in p[:-1].split(','))
    return o


def container(a, names, min_bits, compound):
    """a: 4096 ids in YZX order."""
    ids, inv = np.unique(a, return_inverse=True)
    pal = [names[i] for i in ids]
    if compound: pal = [state(p) for p in pal]
    out = {'palette': pal}
    if len(ids) > 1:
        bits = max(min_bits, int(len(ids) - 1).bit_length()); per = 64 // bits
        v = np.zeros(-(-4096 // per) * per, np.uint64); v[:4096] = inv.ravel()
        out['data'] = LA(np.bitwise_or.reduce(v.reshape(-1, per) << (np.arange(per, dtype=np.uint64) * np.uint64(bits)), axis=1))
    return out


def chunk(cx, cz, vol, y0, names, biome, biome_names, block_entities=()):
    """vol: [y, 16, 16] ids starting at y0 (a multiple of 16); below it is deepslate over bedrock. biome: same shape."""
    sections = []
    for sy in range(-4, 20):
        i = sy * 16 - y0
        if i < 0:
            a = ['deepslate[axis=y]']; bs = {'palette': [state(a[0])]}
            if sy == -4:
                v = np.zeros((16, 16, 16), int); v[0] = 1
                bs = container(v.ravel(), ['deepslate[axis=y]', 'bedrock'], 4, True)
            bi = biome[0:16]
        elif i < vol.shape[0]:
            bs = container(vol[i:i + 16].ravel(), names, 4, True); bi = biome[i:i + 16]
        else:
            bs = {'palette': [state('air')]}; bi = np.broadcast_to(biome[-1:], (16, 16, 16))
        sections.append({'Y': B(sy), 'block_states': bs, 'biomes': container(bi.ravel(), biome_names, 1, False)})
    return {'DataVersion': I(DATA_VERSION), 'xPos': I(cx), 'yPos': I(-4), 'zPos': I(cz), 'status': 'minecraft:full',
            'LastUpdate': L(0), 'InhabitedTime': L(0), 'sections': sections, 'block_entities': list(block_entities),
            'block_ticks': [], 'fluid_ticks': [], 'structures': {'References': {}, 'starts': {}}, 'isLightOn': B(0)}


def write_region(path, chunks):
    """chunks: {(cx, cz): zlib-compressed nbt}."""
    head = bytearray(8192); out = []; at = 2
    for (cx, cz), z in chunks.items():
        i = (cx & 31) + (cz & 31) * 32
        d = struct.pack('>IB', len(z) + 1, 2) + z; n = -(-len(d) // 4096)
        head[i * 4:i * 4 + 4] = struct.pack('>I', at << 8 | n); head[4096 + i * 4:4100 + i * 4] = struct.pack('>I', int(time.time()))
        out.append(d.ljust(n * 4096, b'\0')); at += n
    Path(path).write_bytes(bytes(head) + b''.join(out))


def write_meta(root, title, layers, biome, spawn, yaw=0.0):
    root = Path(root); (root / 'data/minecraft').mkdir(parents=True, exist_ok=True)
    (root / 'dimensions/minecraft/overworld/region').mkdir(parents=True, exist_ok=True)
    def save(p, v): (root / p).write_bytes(gzip.compress(nbt(v)))
    save('level.dat', {'Data': {
        'DataVersion': I(DATA_VERSION), 'version': I(19133), 'LevelName': title, 'GameType': I(1), 'allowCommands': B(1),
        'initialized': B(1), 'Time': L(0), 'LastPlayed': L(int(time.time() * 1000)), 'WasModded': B(0),
        'difficulty_settings': {'difficulty': 'peaceful', 'hardcore': B(0), 'locked': B(0)},
        'spawn': {'pos': IA(spawn), 'pitch': F(0), 'yaw': F(yaw), 'dimension': 'minecraft:overworld'},
        'Version': {'Id': I(DATA_VERSION), 'Name': '26.4', 'Series': 'main', 'Snapshot': B(0)},
        'DataPacks': {'Enabled': ['vanilla'], 'Disabled': []}}})
    noise = lambda k: {'type': 'minecraft:the_' + k, 'generator': {'type': 'minecraft:noise', 'settings': 'minecraft:' + ('nether' if k == 'nether' else 'end'),
             'biome_source': {'type': 'minecraft:multi_noise', 'preset': 'minecraft:nether'} if k == 'nether' else {'type': 'minecraft:the_end'}}}
    save('data/minecraft/world_gen_settings.dat', {'DataVersion': I(DATA_VERSION), 'data': {
        'seed': L(1), 'bonus_chest': B(0), 'generate_structures': B(0), 'dimensions': {
            'minecraft:overworld': {'type': 'minecraft:overworld', 'generator': {'type': 'minecraft:flat', 'settings': {
                'biome': biome, 'features': B(0), 'lakes': B(0), 'structure_overrides': [],
                'layers': [{'block': 'minecraft:' + b, 'height': I(n)} for b, n in layers]}}},
            'minecraft:the_nether': noise('nether'), 'minecraft:the_end': noise('end')}}})
