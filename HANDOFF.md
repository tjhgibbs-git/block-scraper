# Handoff: state of block-scraper

**Status: all milestones pass headless on GitHub Actions** (run 8, commit 429286e, ubuntu-latest, Temurin 25,
Xvfb + Mesa llvmpipe). The first session's sandbox could not reach maven.fabricmc.net or Mojang, so the
Fabric side was compiled and debugged entirely through CI; core, agent and CLI were also tested locally.

## Verified (CI run 8)

| Milestone | Result |
|---|---|
| M1 | `start` answers in 22 s (warm Gradle cache), 1280x720 title shot in ~240 ms, non-blank (stddev 62), repeat shot pixel-identical |
| M2 | registry + `--arg`, `widgets`, `click --text` changes the counter (`Clicked 0 times` → `Clicked 1 times`), hover tooltip, `scale 2`, `lang de_de`, `reopen` |
| M3 | edit colour → `reload` → new PNG in **3.9 s** (build 3.1 s, hot swap 0.2 s); the PNG changes; revert reload 1.9 s |
| M4 | `world --flat`, `hud off` changes the shot, inventory shot non-blank |
| Unit | 6 core + 2 agent Java tests, 14 CLI tests |

Shots take 200–600 ms. The spec's "done when" list: CI runs M1–M4 and uploads PNGs ✓; same commands give
the same pixels ✓ (title screen); README + AGENTS.md ✓; inert without the flag ✓ by construction (see below).

## Verified locally (2026-10-29, WSL2 + WSLg, Temurin 25 and JBR 25)

First run on a real machine with a visible window, and the first time anyone looked at the PNGs. All of
M1-M4 pass (`scripts/e2e.sh`); title, tooltip, de_de and inventory shots look right. Also driven for an hour
against a real mod (Sylvan, tjhgibbs-git/tree-generator-fabric) through `:fabric:runBlockScraper`.

Bugs found and fixed in that session:
- The CLI passed `-Pblock-scraper.port/size/idleTick/javaHome` but Gradle reads `blockscraper.*`, so `--size`,
  `--port`, `--idle-tick` and `--java-home` were silently ignored (the default port hid it). Same mismatch in
  `-Pblockscraper.coreOnly` docs/CI.
- `key ctrl+a` (any modifier) did nothing in widgets: Fabric's TestInput builds KeyEvents with modifiers = 0.
  With a screen open, block-scraper now hands the screen a KeyEvent carrying SDL modifier bits. e2e covers it.
- `reload` ran `gradle classes`, which skips Loom's split `client` source set, so client-side edits were never
  swapped. It now runs `blockScraperClasses` (every non-test source set).
- `shot --size` cropped instead of re-laying-out (TestScreenshotOptions.withSize only changes the render
  target). It now resizes the window, shoots and restores.
- JetBrains Runtime (`start --java-home <jbr>`): verified; adding/removing methods hot swaps in ~2 s.

Added: `mouse down|up`, `drag`, `record` (GIF/MP4 via ffmpeg), `world --creative|--cheats`, `command`.

## Things learned about Minecraft 26.3 (all handled in the code)

- Screens live on `Gui`: `client.gui.screen()/setScreen()/overlay()/toastManager()`; `resizeDisplay()` is `resizeGui()`.
- Rendering: `render(GuiGraphics…)` → `extractRenderState(GuiGraphicsExtractor…)`; `fill`, `outline`,
  `centeredText`, `text`.
- Windowing is SDL3: **mouse buttons start at 1** (`InputConstants.MOUSE_BUTTON_LEFT`). Sending 0 is silently
  ignored by widgets while `Screen.mouseClicked` still returns true (it does whenever a child is under the cursor).
- No public HUD-hidden flag; `hud on|off` presses F1 and block-scraper tracks the state.
- The renderer is Vulkan-capable ("renderpearl"); under Xvfb it logs harmless swapchain warnings.
- Fabric's gametest runner crashes the game if the session doesn't end on the title screen with no world,
  so `Commands.cleanUp` restores that before returning.

## Things learned porting to Minecraft 26.4

- `KeyEvent` gained a fourth component: `new KeyEvent(key, keycode, modifiers, repeat)`.
- `AbstractWidget.visible` is now `protected`; read it with `isVisible()`.

## Video, storyboards and datapacks (2026-12-27)

Modelled on shot-scraper: `video` (storyboards), `multi`, selector crops with padding (`shot --text/--region`), `wait-for`
and `sh:` steps. Its console log, JavaScript return values and accessibility dump map to `problems`, `command` output with
`--check`, and `player` / `messages` / container slots in `widgets`. Not carried over: HAR, PDF, auth, `server:` (no Minecraft equivalent).

- `takeScreenshot` in the gametest API **ticks the game until the GPU readback arrives**, so calling it per frame skips
  game time. `Recorder` renders the same way but doesn't wait; readbacks finish during later ticks. e2e M5 checks that
  frames equal game ticks.
- All ticks a command causes must go through `Commands.tick`, or they are missing from videos. Only loading waits use
  `context.waitTick()` directly.
- That is also why clicks and keys use `holdKey`, `tick(1)`, `releaseKey`: Fabric's `pressKey`/`pressMouse` tick internally, unseen.
- `/title ... actionbar` fires no Fabric message event; `hearActionBar` reads the HUD's private fields each tick.
- A function without `return` never calls the command's result callback, hence `success: null`.
- 26.4 command parsing goes through `Commands.parseBox()`; `Result.unpack()` throws the syntax error.
- In a Claude cloud container, GLX under Xvfb failed with "Couldn't find matching GLX visual" and the client hung on the
  error. `start` now sets `SDL_VIDEO_FORCE_EGL=1` when headless.

## Not verified yet

- Running with the enable flag unset: inert by construction (Fabric only calls gametest entrypoints with
  `-Dfabric.client.gametest`; block-scraper also checks `-Dblockscraper.enabled`), but there's no test for it.
- `video` and `multi` on macOS and Windows, and at 1080p in a heavy world.
- macOS and Windows, `--idle-tick`, and the `options` / `pause` screens. (`open class:<fqcn>`, `chat`,
  a visible WSLg window and JBR now work.)
- `record` with no ffmpeg installed (it keeps the frames; covered by a CLI test only).
- A cold-Gradle `reload` takes ~11 s; e2e warms Gradle first because the target is the steady-state loop.

## Possible next steps

- Wrap the CLI as an MCP server (the protocol is already JSON-lines).
- Publish `block-scraper-mod`/`block-scraper-agent` (or a Gradle plugin) so other mod repos can depend on it instead of
  copying `gradle/block-scraper.gradle`.
- e2e coverage for `key`/`type`, `class:`, and the flag-unset check.
- Baselines: keep approved shots and fail when `multi` output drifts from them.
- Captions or pressed keys drawn into videos; sound.
- CI cleanup: remove the javap probe steps once nobody needs them; bump actions off Node 20.

## Design decisions (and why)

- **Built on Fabric's client gametest API** rather than our own mixins: it's maintained per MC version, pauses the
  game for determinism, and already does screenshots, input, resizing and worlds. Cost: the session must be a
  gametest, so `runBlockScraper` sets `-Dfabric.client.gametest` with a modid filter so other mods' gametests don't run.
- **Hot reload via a `-javaagent`**, not JDWP: no debugger port, works on any JDK, and the agent can diff class
  files itself. JBR is optional for schema changes.
- **CLI in Python** (stdlib): no build step, starts in ~50 ms, and can decode PNGs for blank/diff checks.
- **Spec deviations:** added `screens`, `leave`, `wait`, `restart`, `log`, `stats`, `diff`, `click --text`;
  `world` defaults to flat (`--normal` for vanilla); screen factories get a `ScreenArgs` (parent + `--arg` map)
  and can also be registered through a `"block-scraper"` entrypoint so nothing loads outside block-scraper runs.
