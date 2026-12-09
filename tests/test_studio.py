"""Theme Studio tests: it starts in both languages and survives random input.

Needs a display (on a headless Linux run it under xvfb-run) and the theme/
submodule (git clone --recursive).
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ROUNDS = int(os.environ.get("FUZZ_ROUNDS", "15"))
SEED = int(os.environ.get("FUZZ_SEED", str(random.randrange(1 << 30))))
TYPED = ["", " ", '"', "\\", "{", "}", "\n", "\x00", "死神核", "🔥", "-5", "1e999", "nan", "inf", "0",
         "3,5", "600", "abc", "12345678901234567890", "a" * 500, "#FF003C", "#GGGGGG"]


_ROOT = None


def studio_env(test: unittest.TestCase):
    """One shared Tk root per test run (re-creating Tk is flaky on Windows)."""
    global _ROOT
    try:
        import tkinter as tk
        if _ROOT is None:
            _ROOT = tk.Tk()
            _ROOT.withdraw()
    except Exception as exc:  # noqa: BLE001 - no display
        test.skipTest(f"no Tk display: {exc}")
    reset(_ROOT)
    import theme_studio as ts
    importlib.reload(ts)
    sys.path.insert(0, str(ts.ENGINE))
    import build_and_deploy_theme as builder
    return tk, _ROOT, ts, builder


def reset(root) -> None:
    """Cancel the Studio's pending timers, then remove its widgets."""
    for job in root.tk.splitlist(root.tk.call("after", "info")):
        root.after_cancel(job)
    for child in root.winfo_children():
        child.destroy()
    root.update()


def tearDownModule():
    if _ROOT is not None:
        _ROOT.destroy()


class StudioTests(unittest.TestCase):
    def test_engine_is_found(self):
        import theme_studio as ts
        self.assertTrue(ts.BUILDER.is_file(), f"theme engine missing - clone with --recursive ({ts.BUILDER})")
        self.assertTrue(ts.THEMES_DIR.is_dir())

    def test_starts_in_both_languages(self):
        for lang in ("en", "pl"):
            os.environ["GHOUL_LANG"] = lang
            tk, root, ts, builder = studio_env(self)
            with tempfile.TemporaryDirectory() as raw:
                ts.CONFIG_PATH = Path(raw) / "boot-config.json"
                errors: list[str] = []
                root.report_callback_exception = lambda *exc: errors.append(repr(exc[1]))
                try:
                    studio = ts.Studio(root, ts.load_themes(), builder)
                    root.report_callback_exception = lambda *exc: errors.append(repr(exc[1]))
                    for i in range(studio.notebook.index("end")):
                        studio.notebook.select(i)
                        root.update()
                    tabs = [studio.notebook.tab(i, "text") for i in range(studio.notebook.index("end"))]
                    self.assertIn("Install" if lang == "en" else "Instalacja", tabs)
                finally:
                    reset(root)
                self.assertEqual(errors, [])
        os.environ.pop("GHOUL_LANG", None)

    def test_random_input_never_breaks_the_studio(self):
        tk, root, ts, builder = studio_env(self)
        rng = random.Random(f"{SEED}-studio")
        crashes: list[str] = []
        root.report_callback_exception = lambda *exc: crashes.append(repr(exc[1]))
        print(f"\n[fuzz] seed={SEED} rounds={ROUNDS}")
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                root.report_callback_exception = lambda *exc: crashes.append(repr(exc[1]))
                specs = {spec.key: spec for spec in builder.OPTION_SPECS}
                for i in range(ROUNDS * 8):
                    key = rng.choice(list(studio.fields))
                    spec, field = specs[key], studio.fields[key]
                    if spec.kind in {"int", "float", "text", "color", "choice"}:
                        value = rng.choice(TYPED)
                    elif spec.kind == "bool":
                        value = rng.choice([True, False])
                    elif spec.kind in {"multi", "order"}:
                        value = tuple(c for c in spec.choices if rng.random() < 0.5)
                    elif spec.kind == "lines":
                        value = tuple(rng.choice(TYPED) for _ in range(rng.randrange(0, 6)))
                    else:
                        continue
                    with self.subTest(case=i, key=key, value=repr(value)[:60], seed=SEED):
                        field["set"](value)
                        studio.on_change()
                        studio._flush_save()  # saving is debounced; write it now to check the file
                        root.update()
                        if not studio.errors and ts.CONFIG_PATH.exists():
                            saved = json.loads(ts.CONFIG_PATH.read_text(encoding="utf-8"))
                            self.assertEqual(builder.validate_options(saved)[1], [])
            finally:
                reset(root)
        self.assertEqual(crashes, [])

    def test_rust_engine_runs_studio_commands(self):
        """The Rust engine, when present, takes the Studio's commands like the Python one."""
        import theme_studio as ts
        if not ts.ENGINE_EXE.is_file():
            self.skipTest(f"no Rust engine at {ts.ENGINE_EXE}")
        self.assertEqual(ts.engine_command(), [str(ts.ENGINE_EXE)])
        env = dict(os.environ, GHOUL_CYBER_HOME=str(ts.ENGINE))

        def run(args):
            return subprocess.run(args, cwd=ts.ENGINE, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=300)

        with tempfile.TemporaryDirectory() as raw:  # never build into the tracked theme/dist
            raw = Path(raw)
            command = ts.build_command("ghoul-cyber", install=False, dry_run=True, config=None)
            done = run(command + ["--output-dir", str(raw / "plain")])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertTrue((raw / "plain" / "theme.conf").is_file())
            # the Studio always passes the config file it saved
            sys.path.insert(0, str(ts.ENGINE))
            import build_and_deploy_theme as builder
            config = raw / "boot-config.json"
            options = dict(builder.default_options(), **{"layout.resolution": "1920x1080", "refind.timeout": 7})
            ts.save_config(builder, options, config, theme="night-city")
            checked = run([str(ts.ENGINE_EXE), "--config", str(config), "--check-config"])
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            self.assertIn("resolution 1920 1080", checked.stdout)
            self.assertIn("timeout 7", checked.stdout)
            command = ts.build_command("night-city", install=False, dry_run=True, config=config)
            done = run(command + ["--output-dir", str(raw / "custom")])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("1920x1080", done.stdout)
            self.assertTrue((raw / "custom" / "theme.conf").is_file())
        listed = subprocess.run([str(ts.ENGINE_EXE), "--list-themes"], env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        for info in ts.load_themes():
            self.assertIn(info.key, listed.stdout)

    def test_english_text_covers_every_option(self):
        import studio_i18n
        import theme_studio as ts
        sys.path.insert(0, str(ts.ENGINE))
        import build_and_deploy_theme as builder
        self.assertEqual(set(studio_i18n.OPTION_EN), {spec.key for spec in builder.OPTION_SPECS})

    def test_save_config_keeps_the_rust_boot_manager_key(self):
        import theme_studio as ts
        sys.path.insert(0, str(ts.ENGINE))
        import build_and_deploy_theme as builder
        with tempfile.TemporaryDirectory() as raw:
            config = Path(raw) / "boot-config.json"
            config.write_text('{"version": 1, "boot_manager": "native"}', encoding="utf-8")
            ts.save_config(builder, builder.default_options(), config, theme="ghoul-cyber")
            saved = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual((saved["boot_manager"], saved["theme"]), ("native", "ghoul-cyber"))
            self.assertEqual(builder.validate_options(saved)[1], [])
            ts.CONFIG_PATH = config
            try:
                remove = ts.remove_command(dry_run=False)
                expected = "--remove-native" if remove[0] == str(ts.ENGINE_EXE) else "--remove-refind"
                self.assertEqual(remove[-1], expected)
            finally:
                importlib.reload(ts)

    def test_boot_manager_choice_reaches_the_commands(self):
        import theme_studio as ts
        rust, python = [str(ts.ENGINE_EXE)], [sys.executable, "-u", str(ts.BUILDER)]
        try:
            ts.engine_command = lambda: rust
            native = ts.build_command("ghoul-cyber", install=True, dry_run=False, config=None, boot_manager="native")
            self.assertEqual(native[-2:], ["--boot-manager", "native"])
            for command in (ts.build_command("ghoul-cyber", install=True, dry_run=True, config=None),
                            ts.build_command("ghoul-cyber", install=True, dry_run=True, config=None, boot_manager="refind")):
                self.assertNotIn("--boot-manager", command)  # rEFInd is the engine's default
            dry = ts.build_command("ghoul-cyber", install=True, dry_run=True, config=None, boot_manager="native")
            self.assertEqual(dry[-3:], ["--boot-manager", "native", "--dry-run"])
            self.assertEqual(ts.remove_command(dry_run=False, boot_manager="native")[-1], "--remove-native")
            self.assertEqual(ts.remove_command(dry_run=True, boot_manager="native")[-2:], ["--remove-native", "--dry-run"])
            self.assertEqual(ts.remove_command(dry_run=False, boot_manager="refind")[-1], "--remove-refind")
            ts.engine_command = lambda: python  # the Python engine has neither flag
            self.assertNotIn("--boot-manager", ts.build_command("ghoul-cyber", install=True, dry_run=False, config=None,
                                                                boot_manager="native"))
            self.assertEqual(ts.remove_command(dry_run=False, boot_manager="native")[-1], "--remove-refind")
        finally:
            importlib.reload(ts)

    def test_save_config_sets_or_drops_the_boot_manager(self):
        import theme_studio as ts
        sys.path.insert(0, str(ts.ENGINE))
        import build_and_deploy_theme as builder
        with tempfile.TemporaryDirectory() as raw:
            config = Path(raw) / "boot-config.json"
            for choice, expected in (("native", "native"), (None, "native"), ("refind", None)):
                ts.save_config(builder, builder.default_options(), config, theme="ghoul-cyber", boot_manager=choice)
                self.assertEqual(json.loads(config.read_text(encoding="utf-8")).get("boot_manager"), expected, choice)

    def test_native_image_missing_is_recognised(self):
        import theme_studio as ts
        message = ("ghoul-cyber: the native boot manager image is not part of this build of the program "
                   "(build rust/bootmgr first)\n")
        self.assertTrue(ts.native_image_missing(message))
        self.assertFalse(ts.native_image_missing("ghoul-cyber: elevated installer exited with 2\n"))

    def test_boot_manager_texts_exist_in_both_languages(self):
        import studio_i18n
        self.assertEqual(set(studio_i18n.TEXT["pl"]), set(studio_i18n.TEXT["en"]))
        for key in ("boot.label", "boot.refind", "boot.native", "boot.native_hint", "boot.python_only",
                    "status.no_native_image", "install.remove_native", "remove.native_question",
                    "status.removing_native", "status.removed_native", "status.installed_native"):
            for lang in ("pl", "en"):
                self.assertTrue(studio_i18n.TEXT[lang].get(key, "").strip(), (key, lang))

    def test_studio_boot_manager_choice_is_saved_and_gated_by_the_engine(self):
        tk, root, ts, builder = studio_env(self)
        ts.IS_WINDOWS = True
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            ts.engine_command = lambda: [str(ts.ENGINE_EXE)]
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                self.assertEqual(studio.boot_manager.get(), "refind")
                self.assertEqual(studio.remove_button.cget("text"), studio.t("install.remove"))
                studio.boot_manager.set("native")
                studio._boot_changed()
                studio._flush_save()
                self.assertEqual(json.loads(ts.CONFIG_PATH.read_text(encoding="utf-8"))["boot_manager"], "native")
                self.assertEqual(studio.remove_button.cget("text"), studio.t("install.remove_native"))
                reset(root)
                again = ts.Studio(root, ts.load_themes(), builder)  # a new window (language switch) keeps the choice
                self.assertEqual(again.boot_manager.get(), "native")
                reset(root)
                ts.engine_command = lambda: [sys.executable, "-u", str(ts.BUILDER)]
                python = ts.Studio(root, ts.load_themes(), builder)  # the Python engine: rEFInd only, file untouched
                self.assertEqual(python.boot_manager.get(), "refind")
                python._flush_save()
                self.assertEqual(json.loads(ts.CONFIG_PATH.read_text(encoding="utf-8"))["boot_manager"], "native")
            finally:
                reset(root)

    def test_opening_the_studio_never_rewrites_a_broken_config(self):
        tk, root, ts, builder = studio_env(self)
        broken = '{"version": 1, "refind": {"timeout": 5,}}'
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            ts.CONFIG_PATH.write_text(broken, encoding="utf-8")
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                root.update()
                self.assertEqual(ts.CONFIG_PATH.read_text(encoding="utf-8"), broken)
                self.assertNotEqual(studio.config_status.cget("text"), studio.t("config.saved", name="boot-config.json"))
                studio._flush_save()  # the first real save keeps a copy of what it overwrites
                backup = ts.CONFIG_PATH.with_name("boot-config.json.bak")
                self.assertEqual(backup.read_text(encoding="utf-8"), broken)
            finally:
                reset(root)

    def test_stop_says_the_efi_partition_may_have_changed_only_after_an_install(self):
        tk, root, ts, builder = studio_env(self)
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                for kind, dry, key in (("install", False, "status.stopped_install"), ("remove", False, "status.stopped_install"),
                                       ("install", True, "status.stopped"), ("build", False, "status.stopped")):
                    studio.run_kind, studio.run_dry, studio.stopped = kind, dry, True
                    studio.process = type("Done", (), {"returncode": -15})()
                    studio.lines.put(None)
                    studio._drain_queues()
                    self.assertEqual(studio.status.cget("text"), studio.t(key), (kind, dry))
                # once the engine asks Windows for admin rights the elevated child can no longer be stopped
                studio.process = type("Run", (), {"returncode": None})()
                studio.stopped = False
                studio.lines.put("asking Windows for administrator rights (UAC)...\n")
                studio._drain_queues()
                self.assertTrue(studio.elevated)
                self.assertEqual(str(studio.stop_button.cget("state")), "disabled")
                studio.stop()
                self.assertFalse(studio.stopped)
            finally:
                reset(root)

    def test_preview_renders_one_at_a_time_and_remembers_the_result(self):
        tk, root, ts, builder = studio_env(self)
        from PIL import Image
        gate, calls = threading.Event(), []

        def slow(theme, options, *, width):
            calls.append(width)
            gate.wait(10)
            return Image.new("RGB", (width, width * 9 // 16), (10, 20, 30))
        real, real_rust = builder.render_preview, ts.rust_preview
        builder.render_preview = slow
        ts.rust_preview = False  # this test counts the Python renders
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                root.after_cancel(studio.preview_job)
                studio.preview_job = None
                studio._render_width = lambda: 960  # the withdrawn window's layout must not change the key
                studio._start_preview()
                studio._start_preview()  # while the first is still running: waits, no second thread
                time.sleep(0.2)
                self.assertEqual(len(calls), 1)
                self.assertTrue(studio.preview_pending)
                gate.set()
                for _ in range(100):
                    root.update()
                    if not studio.preview_busy and not studio.preview_pending and studio.preview_job is None:
                        break
                    time.sleep(0.03)
                for _ in range(10):  # the queued follow-up request is served from the cache
                    root.update()
                    time.sleep(0.03)
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(studio.render_cache), 1)
                self.assertEqual(studio.preview_source.getpixel((0, 0)), (10, 20, 30))
            finally:
                gate.set()
                builder.render_preview, ts.rust_preview = real, real_rust
                reset(root)

    def test_preview_uses_the_rust_engine_or_falls_back(self):
        import theme_studio as ts
        sys.path.insert(0, str(ts.ENGINE))
        builder = importlib.import_module("build_and_deploy_theme")
        from PIL import Image
        fallback = Image.new("RGB", (960, 540), (1, 2, 3))
        real, real_rust, real_exe = builder.render_preview, ts.rust_preview, ts.ENGINE_EXE
        builder.render_preview = lambda theme, options, *, width: fallback
        try:
            with tempfile.TemporaryDirectory() as raw:  # a binary that fails: the Python preview takes over for good
                ts.ENGINE_EXE, ts.rust_preview = Path(raw) / "missing.exe", True
                self.assertIs(ts.render_preview(builder, "ghoul-cyber", {}, 960), fallback)
                self.assertFalse(ts.rust_preview)
            ts.ENGINE_EXE = real_exe
            if not real_exe.is_file():
                self.skipTest("no Rust engine")
            env = dict(os.environ, GHOUL_CYBER_HOME=str(ts.ENGINE))
            with tempfile.TemporaryDirectory() as raw:  # probe once: older binaries do not know --_preview
                probe = subprocess.run([str(real_exe), "--theme", "ghoul-cyber", "--_preview", str(Path(raw) / "p.png"),
                                        "--_preview-width", "960"], cwd=ts.ENGINE, env=env, capture_output=True, timeout=60)
                if probe.returncode != 0:
                    self.skipTest("the Rust engine has no --_preview yet")
            ts.rust_preview = True
            image = ts.render_preview(builder, "ghoul-cyber", {}, 960)
            self.assertTrue(ts.rust_preview)
            self.assertIsNot(image, fallback)
            self.assertEqual(image.width, 960)
        finally:
            builder.render_preview, ts.rust_preview, ts.ENGINE_EXE = real, real_rust, real_exe

    def test_windows_one_click_commands(self):
        import theme_studio as ts
        sys.path.insert(0, str(ts.ENGINE))
        import build_and_deploy_theme as builder

        remove = ts.remove_command(dry_run=True)
        self.assertEqual(remove[-2:], ["--remove-refind", "--dry-run"])
        self.assertTrue(builder.create_parser(ts.ENGINE).parse_args(remove[len(ts.engine_command()):]).remove_refind)
        # the Studio recognises the engine's own Secure Boot message
        builder.windows_firmware_is_uefi = lambda: True
        builder.windows_secure_boot_enabled = lambda: True
        with self.assertRaises(builder.ThemeError) as caught:
            builder.install_refind_windows([Path(".")], dry_run=True)
        self.assertTrue(ts.needs_secure_boot_off(f"ghoul-cyber: {caught.exception}\n"))
        self.assertFalse(ts.needs_secure_boot_off("ghoul-cyber: elevated installer exited with 2\n"))

    def test_secure_boot_failure_offers_a_firmware_restart(self):
        tk, root, ts, builder = studio_env(self)
        ts.IS_WINDOWS = True
        with tempfile.TemporaryDirectory() as raw:
            ts.CONFIG_PATH = Path(raw) / "boot-config.json"
            try:
                studio = ts.Studio(root, ts.load_themes(), builder)
                self.assertIsNotNone(studio.remove_button)
                offered: list[bool] = []
                studio._offer_firmware_restart = lambda: offered.append(True)
                studio.run_kind = "install"
                studio.process = type("Done", (), {"returncode": 2})()
                studio.lines.put("ghoul-cyber: Secure Boot is ON ... restart with: shutdown /r /fw /t 0\n")
                studio.lines.put(None)
                studio._drain_queues()
                for _ in range(20):
                    root.update()
                    if offered:
                        break
                    import time
                    time.sleep(0.02)
                self.assertEqual(offered, [True])
                self.assertEqual(studio.status.cget("text"), studio.t("status.secure_boot"))
                self.assertEqual(str(studio.remove_button.cget("state")), "normal")
            finally:
                reset(root)


if __name__ == "__main__":
    unittest.main()
