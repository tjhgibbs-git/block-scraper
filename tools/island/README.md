# Island generator

Writes a playable Minecraft 26.4 world: a ~1,060-block-long, ~150-block-wide island with a mountain spine. It replaces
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
| Coast | `finish()`: the eroded land is partly drowned, so valleys become bays and ridges headlands; then beaches, stacks, seabed |
| Snow / flow masks | `snowfall()` slides snow off steep rock and down the valleys (tune with `SNOW` in `paint.py`), then the snow fills the roughness under it; `rivers()` routes water |
| WorldPainter layers | `paint()`: rock tone follows ridges and gullies; cover follows slope |
| Export | `mcworld.py`: 26.4 region files, checked against a save written by the game |

The defaults make an island about 1,060 blocks long and 180 wide on average, peaking around y 227. `WIDTH` at the top of
`terrain.py` widens it without making it longer. `droplets()` and `roughen()` add the small irregular gullies and crags;
look at the result on foot (`start --render-distance 12`) as well as from afar, since they are what you see up close.

Useful `terrain.py` options, as JSON in the third argument: `seed`, `up` (height), `k` (erosion strength), `steep` / `gentle`
(slope limits at the crest / on the skirts), `drown` (how far the sea rises). Example: `'{"seed": 23, "up": 6}'`.

World coordinates run from x -768 to 767 and z -512 to 511. Beyond that Minecraft generates matching flat ocean.

**Distant Horizons:** set `generatorPlan = "CHUNKS_ONLY"`, otherwise the ocean outside the written area shows as bare seabed.
Headless, it needs the full JRE (not `-headless`), because it uses AWT.

Elevation data: Terrain Tiles (Mapzen/Tilezen), [attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md).
