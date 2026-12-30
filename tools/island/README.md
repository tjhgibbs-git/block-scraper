# Island generator

Writes a playable Minecraft 26.4 world: a ~1,000-block-long, ~260-block-wide island whose mountain spine rises 250 blocks out of the sea, cliffed all round except for five landing bays. It replaces
Gaea → WorldPainter → Minecraft with one scripted pipeline that takes about a minute.

```sh
pip install -r requirements.txt
python3 fetch_dem.py moskenes.npz                     # real elevation: Moskenesøya, Lofoten
python3 terrain.py moskenes.npz island                # heightmap + masks (island.npz) and a preview (island.png)
python3 paint.py island.npz "Spine Island" preview    # blocks → world folder ("-" = previews only)
python3 check.py island.npz                           # nothing floating or about to flood; edges meet the ocean
../../block-scraper world --save "Spine Island"       # look at it in the game (joins a copy)
```

| Gaea / WorldPainter step | Here |
|---|---|
| Mountain + mask shapes | `spine()`, `SUMMITS`, `PLAINS` (landing places and their bays), `PLATEAU` in `terrain.py` |
| Real heightmap input | `real_dem()`: sampled along the spine, it drives *uplift*, so it places peaks and passes but isn't copied |
| Erosion node | `evolve()`: stream-power incision + slope limits + soil creep at 4, 2, then 1 block per cell |
| Cliffs in the slopes | `scarps()` and `roughen()`; `overhang()` in `paint.py` lets patches of high wall lean out |
| Coast | `geology()` lays hard rock bands and joints across the island; `marine()` lets the sea work at them (see below) |
| Snow masks | `couloirs()` traces the drainage lines below the caps and `paint()` cuts them into narrow snow-filled gullies (tune with `SNOW`) |
| Rivers | `rivers.py`: traced from spring to sea, bent, given a stepped profile (pools, cascades, falls), then carved with bars, boulders and banks |
| WorldPainter layers | `paint()`: rock tone follows ridges and gullies; cover follows slope |
| Export | `mcworld.py`: 26.4 region files, checked against a save written by the game |

`WIDTH` at the top of `terrain.py` widens the island without making it longer, `PEAK` is the height of the summit above the sea.
Look at the result on foot (`start --render-distance 12`) as well as from afar.

**Rivers** always reach the sea, over a beach or as a waterfall off a cliff. Pools are source blocks; each drop is at least two
blocks and built as Minecraft itself would leave it (`water[level=1]` at the lip, falling water below), so nothing moves when a
neighbour is changed. `check.py` follows every river to the sea and simulates the water rules.

**Why the arches and stacks are where they are.** Bands of harder rock run obliquely through the island, crossed by joints
(cracks). `fetch()` measures how open each piece of coast is to the swell, `arrival()` cuts the coast back at a speed set by
exposure and rock. Soft rock retreats into coves and the hard bands are left as headlands. The sea opens a headland's joints
into caves, then arches; further out the roofs have fallen, leaving stacks, and at the end wave-washed stumps. So they always
line up with a headland, and the exposed side has the most ragged coast. Tune with `STRIKE`, `BAND`, `JOINT`, `REACH`, `SWELL`.

Useful `terrain.py` options, as JSON in the third argument: `seed`, `up` (height), `k` (erosion strength), `steep` / `gentle`
(slope limits at the crest / on the skirts), `drown` (how far the sea rises). Example: `'{"seed": 23, "up": 6}'`.

World coordinates run from x -768 to 767 and z -512 to 511. The world type is an ordinary superflat (bedrock, 151 stone, 40
water), so whatever Minecraft generates beyond that matches exactly, without these scripts. The height is y -256 to 255 (512
blocks), set by the small `tall-world` data pack inside the save. The top water block is y -64 because superflat worlds always
take y -63 as sea level, and fish, rain and snow depend on it. Minecraft shows its "experimental settings" notice when
opening any world with a custom height.

**Distant Horizons:** set `generatorPlan = "CHUNKS_ONLY"`, otherwise the ocean outside the written area shows as bare seabed.
Headless, it needs the full JRE (not `-headless`), because it uses AWT.

Elevation data: Terrain Tiles (Mapzen/Tilezen), [attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md).
