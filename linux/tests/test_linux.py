"""Exercise the packaged app and the real upstream profile corpus without a desktop."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
APP = BASE / "build/iterm2"
sys.path.insert(0, str(APP))

from iterm import arrangements, data
from iterm.keys import ALT, CMD, CTRL, META, SHIFT, load_splits, save_split, shortcut
from iterm.profiles import COLORS, PRESETS, Settings
from iterm.quick import score
from iterm.tabs import neighbor
from iterm.ui import Gdk
from iterm.window import branch_name


class Sandbox(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        environment = patch.dict(os.environ, HOME=home.name, XDG_CONFIG_HOME=home.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.settings = Settings("tests")


class Profiles(Sandbox):
    def test_native_presets(self):
        self.assertEqual(len(PRESETS), 11)
        for light in [True, False]:
            self.settings.flags["light"] = light
            for name in PRESETS:
                colors = self.settings.profile(name).colors
                self.assertEqual(set(COLORS), set(colors))
                for value in colors.values():
                    self.assertRegex(value, "^#[a-f0-9]{6}$")
        self.assertEqual(self.settings.profile().colors["Background"], "#15191f")
        self.assertEqual(self.settings.profile().colors["Foreground"], "#dcdcdc")

    def test_upstream_export_corpus(self):
        for version in ("3.4.0", "3.5.0", "3.6.0", "3.7.8"):
            with self.subTest(version=version):
                fixture = (
                    BASE.parent
                    / "tests/stored-state-corpus"
                    / version
                    / "home/corpus-fake/fake-all-profiles.json"
                )
                names = self.settings.import_file(fixture)
                self.assertEqual(len(names), 5)
                profile = Settings("tests").profile(names[0])
                self.assertEqual(profile.font, "Monospace 14")
                self.assertEqual(profile.lines, 4321)
                self.assertEqual(profile.cursor, 1)
                self.assertEqual(len(profile.colors), 23)
                self.assertEqual(self.settings.profile(names[1]).cursor, 0)
        self.assertEqual(len(self.settings.names), len(PRESETS) + 20)

    def test_native_itermcolors_xml_and_binary(self):
        file = self.home / "Regular.itermcolors"
        for index, fmt in enumerate((plistlib.FMT_XML, plistlib.FMT_BINARY)):
            file.write_bytes(plistlib.dumps(PRESETS["Solarized Dark"], fmt=fmt))
            (name,) = self.settings.import_file(file)
            self.assertEqual(name, f"Regular ({index + 2})")
            self.assertEqual(
                self.settings.profile(name).colors, self.settings.profile("Solarized Dark").colors
            )
        self.assertEqual(self.settings.path.stat().st_mode & 0o777, 0o600)

    def test_preference_plist_skips_commands_and_private_content(self):
        file = self.home / "com.googlecode.iterm2.plist"
        evil = "NEVER_EXECUTE_OR_COPY"
        root = {
            "Default Bookmark Guid": "b",
            "New Bookmarks": [
                {"Name": "A", "Guid": "a", "Normal Font": "Monaco 11"},
                {
                    **PRESETS["Regular"],
                    "Use Separate Colors for Light and Dark Mode": True,
                    "Name": "B",
                    "Guid": "b",
                    "Custom Command": "Yes",
                    "Command": evil,
                    "Initial Text": evil,
                    "Environment": {"test": evil},
                    "Triggers": [evil],
                    "Keyboard Map": {"x": evil},
                    "Working Directory": evil,
                },
            ],
        }
        file.write_bytes(plistlib.dumps(root))
        self.assertEqual(self.settings.import_file(file), ["B", "A"])
        self.assertNotIn(evil, self.settings.path.read_text())
        self.assertEqual(self.settings.profile("B").colors["Background"], "#15191f")
        self.settings.flags["light"] = True
        self.assertNotEqual(self.settings.profile("B").colors["Background"], "#15191f")

    def test_atomic_failure(self):
        file = self.home / "bad.json"
        for invalid in (
            b"???",
            b"<?xml version='1.0'?><plist>",
            b"<?xml version='1.0'?><plist><key>x</key></plist>",
            b"<?xml version='1.0'?><plist><date>Oops</date></plist>",
            b"<?xml version='1.0' encoding='unknown-abc'?><plist/>",
            b"[]",
            b'{"Profiles":[null]}',
            b'{"Foreground Color": {"Red Component":0}}',
            b'{"Profiles":[{"Normal Font":"Monaco 11"}, {}]}',
        ):
            file.write_bytes(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.settings.import_file(file)
            self.assertFalse(self.settings.path.exists())
            self.assertFalse(self.settings.custom)

    def test_bad_settings_are_preserved(self):
        self.settings.save()
        self.settings.path.write_bytes(b'{"invalid":')
        broken = Settings("tests")
        self.assertEqual(broken.profile().name, "Regular")
        with self.assertRaises(OSError):
            broken.save()
        self.assertEqual(broken.path.read_bytes(), b'{"invalid":')

    def test_per_profile_overrides(self):
        self.settings.default = "Tango Dark"
        self.settings.overrides["Tango Dark"] = {
            "font": "Noto Sans Mono 13",
            "cursor": 1,
            "blink": True,
            "lines": 15000,
        }
        self.settings.save()
        other = Settings("tests")
        self.assertEqual(other.profile(), self.settings.profile())
        self.assertEqual(other.profile().font, "Noto Sans Mono 13")
        self.assertEqual(other.profile().cursor, 1)
        self.assertEqual(other.profile().lines, 15000)
        self.assertTrue(other.profile().blink)
        self.assertFalse(other.profile("Regular").blink)
        self.assertEqual(Settings().default, "Regular")


class Behaviors(Sandbox):
    def test_shell_keys_are_free(self):
        for letter in "acdefgjklnorstuvwz":
            self.assertIsNone(shortcut(ord(letter), CTRL))
        self.assertIsNone(shortcut(Gdk.KEY_Left, ALT))
        self.assertIsNone(shortcut(Gdk.KEY_d, ALT))
        self.assertIsNone(shortcut(Gdk.KEY_Return, 0))

    def test_mac_and_linux_bindings(self):
        for key, state, action in (
            ("d", CMD, "split-right"),
            ("d", META, "split-right"),
            ("D", META | SHIFT, "split-down"),
            ("D", META | CMD | Gdk.ModifierType.LOCK_MASK, "split-right"),
            ("D", CMD | SHIFT, "split-down"),
            ("D", CTRL | SHIFT, "split-right"),
            ("E", CTRL | SHIFT, "split-down"),
            ("O", CTRL | SHIFT, "quick"),
            ("?", CTRL | SHIFT, "shortcuts"),
            ("<", CTRL | SHIFT, "settings"),
            ("+", CTRL | SHIFT, "zoom-in"),
            ("}", CTRL | SHIFT, "next-pane"),
            ("{", CMD | SHIFT, "prev-tab"),
            ("4", ALT, 3),
            ("1", CMD, 0),
        ):
            self.assertEqual(shortcut(ord(key), state), action)
        self.assertEqual(shortcut(Gdk.KEY_ISO_Left_Tab, CTRL | SHIFT), "mru-back")
        self.assertEqual(shortcut(Gdk.KEY_Return, CMD | SHIFT), "maximize")

    def test_split_aliases_are_explicit_and_preserve_builtins(self):
        ctrl_d = (Gdk.KEY_d, CTRL)
        alt_d = (Gdk.KEY_d, ALT)
        self.assertFalse(load_splits(self.settings))
        save_split(self.settings, "split-right", ctrl_d)
        save_split(self.settings, "split-down", alt_d)
        saved = load_splits(Settings("tests"))
        self.assertEqual(shortcut(*ctrl_d, saved), "split-right")
        self.assertEqual(shortcut(*alt_d, saved), "split-down")
        self.assertEqual(shortcut(Gdk.KEY_D, CTRL | SHIFT, saved), "split-right")
        self.assertEqual(shortcut(Gdk.KEY_D, CMD | SHIFT, saved), "split-down")
        self.assertFalse(load_splits(Settings()))
        for invalid in (ctrl_d, (Gdk.KEY_d, 0), (Gdk.KEY_D, SHIFT), (Gdk.KEY_t, CMD), (Gdk.KEY_d, META)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                save_split(self.settings, "split-down", invalid)
        self.assertEqual(load_splits(self.settings), saved)
        self.assertEqual(save_split(self.settings, "split-right", None), {alt_d: "split-down"})
        self.assertEqual(save_split(self.settings, "split-down", (Gdk.KEY_D, CMD | SHIFT)), {})
        self.assertFalse(self.settings.path.exists())

    def test_linux_control_pair_preserves_mac_split_directions(self):
        save_split(self.settings, "split-right", (Gdk.KEY_d, CTRL))
        save_split(self.settings, "split-down", (Gdk.KEY_D, CTRL | SHIFT))
        saved = load_splits(Settings("tests"))
        for modifier, key, expected in ((0, Gdk.KEY_d, "split-right"), (SHIFT, Gdk.KEY_D, "split-down")):
            self.assertEqual(shortcut(key, CTRL | modifier, saved), expected)
            self.assertEqual(shortcut(key, CMD | modifier, saved), expected)
        self.assertEqual(
            shortcut(Gdk.KEY_d, CTRL | SHIFT | Gdk.ModifierType.LOCK_MASK, saved), "split-down"
        )
        self.assertEqual(shortcut(Gdk.KEY_e, CTRL | SHIFT, saved), "split-down")
        self.assertIsNone(shortcut(Gdk.KEY_d, CTRL, saved, terminal=False))
        self.assertEqual(shortcut(Gdk.KEY_D, CTRL | SHIFT, saved, terminal=False), "split-down")
        with self.assertRaises(ValueError):
            save_split(self.settings, "split-right", (Gdk.KEY_d, CTRL | SHIFT))
        self.assertEqual(load_splits(self.settings), saved)
        reset = save_split(self.settings, "split-down", None)
        self.assertEqual(shortcut(Gdk.KEY_D, CTRL | SHIFT, reset), "split-right")

    def test_invalid_split_shortcuts_are_preserved(self):
        path = self.settings.base / "split-shortcuts.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        for value in (
            [],
            {"close": "<Control>d"},
            {"split-down": "d"},
            {"split-right": "<Super>t"},
            {"split-right": "<Control>d", "split-down": "<Control>d"},
            {"split-right": "<Control><Shift>d", "split-down": "<Shift><Control>d"},
        ):
            with self.subTest(value=value):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    save_split(self.settings, "split-right", None)
                self.assertEqual(json.loads(path.read_text()), value)

    def test_neighbor_prefers_recent_adjacent_pane_and_wraps(self):
        class Pane:
            def __init__(self, order):
                self.active_order = order

        a, b, c = Pane(1), Pane(3), Pane(2)
        bounds = {a: (0, 0, 50, 100), b: (51, 0, 100, 40), c: (51, 41, 100, 100)}
        self.assertIs(neighbor(bounds, a, "right"), b)
        self.assertIs(neighbor(bounds, a, "left"), b)
        self.assertIs(neighbor(bounds, b, "down"), c)
        self.assertIs(neighbor(bounds, c, "right"), a)
        self.assertIs(neighbor(bounds, a, "up"), a)
        c.active_order = 4
        self.assertIs(neighbor(bounds, a, "right"), c)

    def test_quick_match(self):
        self.assertEqual(score("tab", "Tab"), 1)
        self.assertEqual(score("tab", "Tabs"), 0.9)
        self.assertEqual(score("tab", "New Tab"), 0.5)
        self.assertAlmostEqual(score("nt", "New Tab"), 1 / 3)
        self.assertEqual(score("nt", "A New Tab"), 0.25)
        self.assertEqual(score("x", "tab"), 0)
        self.assertEqual(score("sp", "session profile: split"), 0.5)

    def test_arrangements_restore_paths_without_commands(self):
        first = {"cwd": str(self.home), "profile": "Tango Light", "active": True, "argv": ["false"]}
        second = {"cwd": "/does/not/exist", "profile": "unknown", "command": "whoami"}
        spec = {
            "tabs": [
                {"title": "Pair", "root": {"vertical": True, "ratio": 0.33, "children": [first, second]}}
            ],
            "selected": 45,
        }
        saved = arrangements.validated(self.settings, spec)
        self.assertEqual(saved["selected"], 0)
        children = saved["tabs"][0]["root"]["children"]
        self.assertEqual(children[0], {"cwd": str(self.home), "profile": "Tango Light", "active": True})
        self.assertEqual(children[1]["profile"], "Regular")
        self.assertEqual(children[1]["cwd"], str(self.home))
        self.assertNotIn("whoami", json.dumps(saved))
        arrangements.store(self.settings, {"demo": saved})
        self.assertEqual(arrangements.load(self.settings), {"demo": saved})

    def test_invalid_arrangement(self):
        for item in (
            {},
            [],
            {"tabs": []},
            {"tabs": [{"root": {"children": []}}]},
            {"tabs": [{"root": {"cwd": "/tmp"}}] * 129},
        ):
            with self.assertRaises(ValueError):
                arrangements.validated(self.settings, item)

    def test_git_branch_uses_shell_directory(self):
        subprocess.run(["git", "init", "-q", "-b", "test/branch", str(self.home)], check=True)
        self.assertEqual(branch_name(str(self.home)), "test/branch")
        self.assertEqual(branch_name(str(self.home / "missing")), "")

    def test_catalogs(self):
        catalog = json.loads(data("strings.json"))
        self.assertGreaterEqual(len(catalog), 40)
        self.assertEqual(catalog["en"]["new-tab"], "New Tab")
        self.assertNotEqual(catalog["de"]["new-tab"], catalog["en"]["new-tab"])

    def test_install_and_uninstall_protect_existing_tools(self):
        binary = self.home / "bin/iterm2"
        binary.parent.mkdir()
        binary.write_text("unrelated")
        command = [sys.executable, "-I", str(BASE / "build.py")]
        for verb in ("install", "uninstall"):
            result = subprocess.run([*command, verb, str(self.home)], capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(binary.read_text(), "unrelated")
        binary.unlink()
        for verb in ("install", "install", "uninstall"):
            subprocess.run([*command, verb, str(self.home)], capture_output=True, check=True)
            self.assertEqual(binary.is_file(), verb == "install")

    def test_missing_display(self):
        env = os.environ | {"GDK_BACKEND": "wayland", "WAYLAND_DISPLAY": str(self.home / "absent")}
        result = subprocess.run(
            [str(APP), "-suite", "tests"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Wayland or X11", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("CRITICAL", result.stderr)

    def test_headless_cli(self):
        result = subprocess.run(
            [str(APP), "-suite", "tests", "--list-profiles"], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.splitlines(), list(PRESETS))
        for args in (
            ["-e"],
            ["-suite", "../bad"],
            ["--bind-split", "--tab"],
            ["-d", str(self.home / "missing")],
            ["-d", "~missing_user_xyz/foo"],
            ["--import-profile", "~missing_user_xyz/bar"],
            ["--tmux", "unsafe:name"],
        ):
            result = subprocess.run([str(APP), *args], capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
