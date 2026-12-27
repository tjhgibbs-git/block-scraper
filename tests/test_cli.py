"""CLI tests against tests/fake_mod.py. Run: python3 -m unittest discover tests"""

import json
import struct
import shutil
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "block-scraper"
FAKE = Path(__file__).resolve().parent / "fake_mod.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(*args, port, cwd=None, env=None):
    e = dict(os.environ, BLOCK_SCRAPER_PORT=str(port), DISPLAY=":99")
    e.update(env or {})
    return subprocess.run([sys.executable, str(CLI), *args], capture_output=True, text=True, cwd=cwd, env=e, timeout=60)


def wait_for(port):
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("fake mod did not start")


class AgainstFakeMod(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.proc = subprocess.Popen([sys.executable, str(FAKE), f"-Pblockscraper.port={self.port}"])
        wait_for(self.port)
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        self.proc.kill()
        self.proc.wait()

    def cli(self, *args):
        return run(*args, port=self.port, cwd=self.tmp)

    def test_status_human_and_json(self):
        r = self.cli("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("minecraft: 26.4", r.stdout)
        r = self.cli("status", "--json")
        self.assertEqual(json.loads(r.stdout)["screen"], "net.minecraft.client.gui.screens.TitleScreen")

    def test_open_passes_args(self):
        r = self.cli("--json", "open", "sample-config", "--arg", "name=Steve", "--arg", "x=a=b")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["args"], {"name": "Steve", "x": "a=b"})

    def test_error_reply_exits_1_with_message(self):
        r = self.cli("open", "nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown screen 'nope'", r.stderr)

    def test_usage_errors_exit_2(self):
        self.assertEqual(self.cli("size", "big").returncode, 2)
        self.assertEqual(self.cli("click").returncode, 2)

    def test_shot_resolves_relative_path_and_prints_it(self):
        r = self.cli("shot", "out/a.png")
        self.assertEqual(r.returncode, 0, r.stderr)
        path = str(self.tmp / "out" / "a.png")
        self.assertTrue(r.stdout.startswith(path + " 128x72"), r.stdout)
        self.assertTrue(Path(path).exists())

    def test_click_changes_second_shot(self):
        self.cli("shot", "a.png")
        self.cli("click", "--text", "Clicked 0 times")
        self.cli("shot", "b.png")
        same = self.cli("diff", "a.png", "a.png")
        self.assertEqual(same.returncode, 0, same.stderr)
        changed = self.cli("diff", "a.png", "b.png")
        self.assertEqual(changed.returncode, 1)
        self.assertIn("images differ", changed.stderr)

    def test_record_takes_a_frame_per_step_and_restores_size(self):
        script = self.tmp / "steps.txt"
        script.write_text("# demo\ndrag 10 10 50 10 --steps 4\nwait 8\nclick 1 1\n")
        r = self.cli("--json", "record", "demo.gif", str(script), "--tick-step", "4", "--hold", "2", "--size", "854x480")
        self.assertEqual(r.returncode, 0, r.stderr)
        result = json.loads(r.stdout)
        # 1 initial + 7 drag messages (hover, down, 4 moves, up) + 2 waits + 1 click + 2 held.
        frames = sorted((self.tmp / "demo.gif.frames").glob("*.png"))
        self.assertEqual(result["frames"], 13)
        self.assertEqual(len(frames), 13)
        self.assertTrue(frames[0].read_bytes()[16:24] == struct.pack(">II", 85, 48), "frames use --size")
        if shutil.which("ffmpeg"):
            self.assertTrue((self.tmp / "demo.gif").stat().st_size > 0)
        status = json.loads(self.cli("--json", "status").stdout)
        self.assertEqual((status["width"], status["height"]), (1280, 720))

    def test_record_rejects_shot_and_reload(self):
        script = self.tmp / "steps.txt"
        script.write_text("reload\n")
        r = self.cli("record", "x.gif", str(script))
        self.assertEqual(r.returncode, 2)
        self.assertIn("can't be recorded", r.stderr)

    def received(self, *names):
        with socket.create_connection(("127.0.0.1", self.port)) as s:
            s.sendall(b'{"id": 1, "cmd": "received", "args": {}}\n')
            log = json.loads(s.makefile().readline())["result"]
        return [(c, a) for c, a in log if c in names]

    def write(self, name, spec):
        (self.tmp / name).write_text(spec if isinstance(spec, str) else json.dumps(spec))
        return name

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_video_records_scenes_in_game_time(self):
        story = self.write("story.json", {
            "output": "out/demo.mp4", "size": "854x480", "setup": ["open sample-config", "wait 50"],
            "scenes": [{"name": "Walk", "do": ["hold w", "look 90 0 --ticks 10", "release w"]},
                       {"name": "Rest", "do": [{"pause": 1.5}, {"sh": "echo hi > side.txt"}]}]})
        r = self.cli("--json", "video", story, "--fps", "40")
        self.assertEqual(r.returncode, 0, r.stderr)
        result = json.loads(r.stdout)
        # 1 starting tick + 10 + 30 ticks at 2 frames each; the setup isn't recorded.
        self.assertEqual((result["frames"], result["fps"]), (82, 40))
        self.assertEqual([(s["name"], s["frame"]) for s in result["scenes"]], [("Walk", 2), ("Rest", 22)])
        self.assertGreater((self.tmp / "out" / "demo.mp4").stat().st_size, 0)
        self.assertTrue((self.tmp / "out" / "demo.sheet.png").exists())
        self.assertEqual((result["sheetFrames"][0], result["sheetFrames"][-1], len(result["sheetFrames"])), (0, 81, 9))
        self.assertTrue((self.tmp / "side.txt").exists())
        self.assertEqual([a["width"] for _, a in self.received("size")], [854, 1280], "size is restored")

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_video_failure_stops_recording_and_keeps_what_it_has(self):
        self.write("steps.txt", "hold w\nwait 5\nwait-for --text never\nwait 5\n")
        r = self.cli("video", "steps.txt", "-o", "fail.gif", "--no-frames")
        self.assertEqual(r.returncode, 1)
        self.assertIn("step 3: wait-for --text never", r.stderr)
        self.assertTrue((self.tmp / "fail.gif").exists())
        self.assertFalse((self.tmp / "fail.gif.frames").exists())
        self.assertEqual(len(self.received("record-stop")), 1)
        self.assertEqual(self.received("release"), [("release", {"key": "all"})])

    def test_video_checks_the_whole_storyboard_before_touching_the_game(self):
        for spec, message in (({"output": "a.mp4", "scenes": [{"do": ["wait 5", "clik 1 2"]}]}, "step 2: bad command: clik 1 2"),
                              ({"output": "a.mp4", "scenes": [{"do": ["record a b"]}]}, "can't be used here"),
                              ({"output": "a.mp4", "scenes": [{"do": ["look 5"]}]}, "look needs YAW PITCH"),
                              ({"output": "a.mp4", "fps": 30, "scenes": [{"do": ["wait 5"]}]}, "fps 30"),
                              ({"output": "a.avi", "scenes": [{"do": ["wait 5"]}]}, ".mp4, .webm or .gif"),
                              ({"output": "a.mp4", "sceens": []}, "unknown key sceens"),
                              ({"scenes": [{"do": ["wait 5"]}]}, "no `output:`")):
            r = self.cli("video", self.write("s.json", spec))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(message, r.stderr)
        self.assertEqual(self.received("wait", "size", "record-start", "status"), [])

    def test_multi_matrix_skips_impossible_scales_and_restores(self):
        shots = self.write("shots.json", [{"output": "m/{size}-{scale}-{lang}.png", "open": "sample-config", "args": {"n": 1},
                                           "size": ["854x480", "1920x1080"], "scale": [2, 4], "lang": ["en_us", "de_de"]},
                                          {"output": "crop.png", "text": "Done", "padding": 3}])
        r = self.cli("--json", "multi", shots)
        self.assertEqual(r.returncode, 0, r.stderr)
        result = json.loads(r.stdout)
        self.assertEqual((len(result["shots"]), len(result["skipped"])), (7, 2))
        self.assertTrue((self.tmp / "m" / "1920x1080-4-de_de.png").exists())
        crop = self.received("shot")[-1][1]
        self.assertEqual((crop["text"], crop["padding"]), ("Done", 3))
        status = json.loads(self.cli("--json", "status").stdout)
        self.assertEqual((status["width"], status["guiScaleSetting"], status["lang"]), (1280, 0, "en_us"))

        r = self.cli("--json", "multi", shots, "-n", "-o", "crop.png")
        self.assertEqual(json.loads(r.stdout)["skipped"], [{"output": "crop.png", "why": "exists"}])
        self.assertEqual(self.cli("multi", shots, "-o", "nope.png").returncode, 2)

    def test_multi_rejects_outputs_that_overwrite_each_other(self):
        r = self.cli("multi", self.write("s.json", [{"output": "a.png", "scale": [1, 2]}]))
        self.assertEqual(r.returncode, 2)
        self.assertIn("written twice", r.stderr)

    def test_yaml_specs(self):
        spec = self.write("s.yml", "- output: a.png\n  open: sample-config\n  do:\n    - pause: 1\n")
        r = self.cli("multi", spec)
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.assertIn("PyYAML", r.stderr)
            return
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.received("wait"), [("wait", {"ticks": 20})])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_sheet_mixes_sizes(self):
        self.cli("shot", "a.png")
        self.cli("shot", "b.png", "--size", "400x900")
        r = self.cli("sheet", "sheet.png", "a.png", "b.png", "a.png", "b.png")
        self.assertEqual(r.returncode, 0, r.stderr)
        header = (self.tmp / "sheet.png").read_bytes()[16:24]
        self.assertEqual(struct.unpack(">II", header), (3 * 488, 2 * 278))

    def test_command_check(self):
        self.assertIn("said", self.cli("command", "say hi", "--check").stdout)
        self.assertEqual(self.cli("command", "execute if entity @e").returncode, 0)
        self.assertEqual(self.cli("command", "execute if entity @e", "--check").returncode, 1)

    def test_datapack_and_problems_exit_codes(self):
        self.assertIn("file/good loaded", self.cli("datapack", "good").stdout)
        r = self.cli("datapack", "bad")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ERROR [ServerFunctionLibrary] Failed to load function demo:bad", r.stderr)
        self.assertEqual(self.cli("problems", "--fail").returncode, 1)
        self.assertEqual(self.cli("problems", "--fail", "--errors").returncode, 0)

    def test_input_arguments(self):
        self.cli("look", "-90", "10", "--ticks", "5")
        self.cli("look", "--at", "-1", "64", "2.5")
        self.cli("wait-for", "--command", "execute if entity @p", "--timeout", "7")
        self.assertEqual(self.received("look", "wait-for"), [
            ("look", {"yaw": -90.0, "pitch": 10.0, "ticks": 5}), ("look", {"at": "-1.0 64.0 2.5", "ticks": 0}),
            ("wait-for", {"kind": "command", "value": "execute if entity @p", "timeout": 7})])

    def test_widgets_table(self):
        r = self.cli("widgets")
        self.assertIn("Button", r.stdout)
        self.assertIn("value='Steve' [focused]", r.stdout)

    def test_stats_and_blank_check(self):
        self.cli("shot", "a.png")
        r = self.cli("--json", "stats", "a.png")
        stats = json.loads(r.stdout)
        self.assertEqual((stats["width"], stats["height"], stats["stddev"]), (128, 72, 0.0))
        r = self.cli("stats", "a.png", "--min-stddev", "5")
        self.assertEqual(r.returncode, 1)
        self.assertIn("looks blank", r.stderr)

    def test_reload_without_build(self):
        r = self.cli("reload", "--no-build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("redefined: dev.blockscraper.sample.SampleConfigScreen", r.stdout)

    def test_reload_reports_build_failure(self):
        r = self.cli("reload", "--build-cmd", "echo 'error: ; expected' && false")
        self.assertEqual(r.returncode, 1)
        self.assertIn("build failed", r.stderr)
        self.assertIn("; expected", r.stderr)

    def test_run_script_stops_at_first_error(self):
        script = self.tmp / "s.txt"
        script.write_text("# comment\nopen sample-config\n\nshot one.png\nopen missing\nshot two.png\n")
        r = self.cli("run", str(script))
        self.assertEqual(r.returncode, 1)
        self.assertIn("$ shot one.png", r.stdout)
        self.assertIn(":5: open missing: unknown screen 'missing'", r.stderr)
        self.assertTrue((self.tmp / "one.png").exists())
        self.assertFalse((self.tmp / "two.png").exists())


class NotRunning(unittest.TestCase):
    def test_exit_3_when_no_client(self):
        r = run("status", port=free_port())
        self.assertEqual(r.returncode, 3)
        self.assertIn("block-scraper start", r.stderr)


class Lifecycle(unittest.TestCase):
    """start/stop with a fake gradlew that runs the fake mod."""

    def setUp(self):
        self.port = free_port()
        self.project = Path(tempfile.mkdtemp())
        (self.project / "settings.gradle").write_text("")
        gradlew = self.project / "gradlew"
        gradlew.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
        gradlew.chmod(0o755)

    def cli(self, *args):
        return run(*args, port=self.port, cwd=self.project)

    def tearDown(self):
        self.cli("stop")

    def test_start_twice_then_stop(self):
        r = self.cli("start", "--timeout", "30")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("minecraft: 26.4", r.stdout)
        state = json.loads((self.project / ".block-scraper" / "client.json").read_text())
        self.assertEqual(state["port"], self.port)
        self.assertIsNotNone(state["gamePid"])

        again = self.cli("start", "--timeout", "30")
        self.assertEqual(again.returncode, 1)
        self.assertIn("already running", again.stderr)

        r = self.cli("stop")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "stopped"))
        self.assertFalse((self.project / ".block-scraper" / "client.json").exists())
        self.assertEqual(self.cli("status").returncode, 3)
        self.assertEqual(self.cli("stop").stdout.strip(), "not running")

    def test_start_reports_early_exit_with_log(self):
        (self.project / "gradlew").write_text("#!/bin/sh\necho 'Could not resolve net.fabricmc:fabric-loom'\nexit 1\n")
        r = self.cli("start", "--timeout", "30")
        self.assertEqual(r.returncode, 1)
        self.assertIn("exited with code 1", r.stderr)
        self.assertIn("Could not resolve", r.stderr)


if __name__ == "__main__":
    unittest.main()
