"""Run with make test-gui. Only the test process's own widgets and PTYs are used."""

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from pathlib import Path

cli = argparse.ArgumentParser()
cli.add_argument("-suite", required=True)
args, others = cli.parse_known_args()
base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base / "build/iterm2"))
sandbox = tempfile.TemporaryDirectory()
home = Path(sandbox.name)
# Typical Fedora interactive shell, independent of the developer's own rc files.
if Path("/etc/bashrc").exists():
    (home / ".bashrc").write_text("source /etc/bashrc\n")
os.environ.update(
    HOME=str(home),
    XDG_CONFIG_HOME=str(home / "config"),
    GSETTINGS_BACKEND="memory",
    TMUX_TMPDIR=str(home),
    SHELL="/bin/bash",
    GIO_USE_VFS="local",
)
for name in ["TMUX", "TMUX_PANE", "SSH_AUTH_SOCK", "BASH_ENV", "PROMPT_COMMAND", "HISTFILE"]:
    os.environ.pop(name, None)

from iterm import arrangements, dialogs
from iterm.identity import APP_ID
from iterm.keys import CMD, CTRL, META, SHIFT, load_splits
from iterm.profiles import Settings
from iterm.quick import tmux_sessions
from iterm.ui import Adw, Gdk, GLib, Gtk, Vte, tr
from iterm.window import App, Window

errors = []


def uncaught(*info):
    # PyGObject would otherwise just print exceptions raised from native signals.
    errors.append("".join(traceback.format_exception(*info)))


sys.excepthook = uncaught
app = App(APP_ID + ".Testing", args.suite)
app.register()


def wait(predicate, reason, timeout=10):
    end = time.monotonic() + timeout
    context = GLib.MainContext.default()
    tick = GLib.timeout_add(20, lambda: True)
    try:
        while True:
            if errors:
                raise AssertionError(errors.pop(0))
            if predicate():
                return
            if time.monotonic() >= end:
                raise AssertionError("Timed out waiting for " + reason)
            context.iteration(True)
    finally:
        GLib.source_remove(tick)


def content(pane):
    return pane.term.get_text_format(Vte.Format.TEXT) or ""


def descendants(widget, kind):
    if isinstance(widget, kind):
        yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child, kind)
        child = child.get_next_sibling()


def ready(pane):
    wait(lambda: pane.pid and pane.term.get_mapped() and "$" in content(pane), "interactive shell")


def response(window, key):
    sheet = window.get_visible_dialog()
    if key == "cancel":
        sheet.close()
    else:
        # Exercise the response handler once, including native dismissal.
        sheet.set_close_response(key)
        sheet.close()
    wait(lambda: not window.get_visible_dialog(), "dismiss dialog")


class Launcher(unittest.TestCase):
    def test_installed_desktop_entry_and_profile_import(self):
        prefix = home / "local apps"
        subprocess.run(
            [sys.executable, "-I", str(base / "build.py"), "install", str(prefix)],
            check=True,
            capture_output=True,
        )
        desktop = GLib.KeyFile()
        desktop.load_from_file(
            str(prefix / f"share/applications/{APP_ID}.desktop"), GLib.KeyFileFlags.NONE
        )
        ok, command = GLib.shell_parse_argv(desktop.get_string("Desktop Entry", "Exec"))
        self.assertTrue(ok)
        self.assertEqual(command[0], str(prefix / "bin/iterm2"))
        self.assertTrue((prefix / f"share/icons/hicolor/512x512/apps/{APP_ID}.png").is_file())
        command.extend(["-suite", args.suite])
        profile = home / "Mac profile.json"
        profile.write_text(
            json.dumps(
                {
                    "Name": "Imported",
                    "Normal Font": "Menlo 15",
                    "Custom Command": "Yes",
                    "Command": "touch unsafe",
                }
            )
        )
        probe = (
            "test -t 0 && test -t 1 && test -t 2 && "
            'printf "%s\\n" "$PWD" "$ITERM_PROFILE" "$TERM" "$1" "$2" > "$HOME/probe"'
        )
        # The command must get its exact argument vector and a terminal, then
        # closing the last shell must let the installed app exit cleanly.
        result = subprocess.run(
            [
                *command,
                "--import-profile",
                str(profile),
                "--",
                "sh",
                "-c",
                probe,
                "sh",
                "one two",
                "--help",
            ],
            cwd=prefix,
            check=False,
            timeout=20,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(
            (home / "probe").read_text().splitlines(),
            [str(home), "Imported", "xterm-256color", "one two", "--help"],
        )
        self.assertFalse((home / "unsafe").exists())
        self.assertNotIn("unsafe", Settings(args.suite).path.read_text())
        result = subprocess.run(
            [*command, "-p", "missing-profile"], check=False, timeout=15, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing-profile", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class Desktop(unittest.TestCase):
    def setUp(self):
        self.w = Window(app)
        self.w.new_tab(str(home))
        self.w.present()
        ready(self.w.current)

    def tearDown(self):
        for window in app.get_windows():
            if window.get_visible_dialog():
                window.get_visible_dialog().force_close()
            if not window.quitting:
                window.destroy()
        if errors:
            self.fail(errors.pop(0))

    def press(self, key, state=0):
        keyval = ord(key) if isinstance(key, str) else key
        self.assertTrue(self.w.key_pressed(None, keyval, 0, state))

    def test_nested_split_cwd_zoom_exit_and_no_orphans(self):
        w = self.w
        first = w.current
        test_dir = home / "a directory with spaces"
        test_dir.mkdir(exist_ok=True)
        first.term.feed_child(f"cd {shlex.quote(str(test_dir))}\n".encode())
        wait(lambda: first.cwd() == str(test_dir), "cd")
        first.term.feed_child(b"printf '\\033]7;file://remote/etc\\007'\n")
        self.press("D", CTRL | SHIFT)
        second = w.current
        ready(second)
        self.assertEqual(second.cwd(), str(test_dir))
        self.assertNotEqual(first.pid, second.pid)
        self.press("D", CMD | SHIFT)
        third = w.current
        ready(third)
        self.assertEqual(len(w.tab.panes), 3)
        wait(lambda: third.term.get_row_count() < first.term.get_row_count(), "horizontal split")
        self.press(Gdk.KEY_Left, CTRL | Gdk.ModifierType.ALT_MASK)
        self.assertIs(w.current, first)
        self.press(Gdk.KEY_Right, CTRL | Gdk.ModifierType.ALT_MASK)
        self.assertIs(w.current, third)
        self.press(Gdk.KEY_Return, CTRL | SHIFT)
        wait(lambda: third.term.get_column_count() > first.term.get_column_count(), "pane zoom")
        self.assertTrue(w.tab.zoomed)
        self.press(Gdk.KEY_Return, CTRL | SHIFT)
        wait(lambda: third.term.get_column_count() <= first.term.get_column_count() + 1, "restore pane")
        pid = third.pid
        self.press("W", CTRL | SHIFT)
        wait(lambda: len(w.tab.panes) == 2, "close pane")
        wait(lambda: not Path(f"/proc/{pid}").exists(), "released PTY and child")
        self.assertIs(w.current, second)
        second.term.feed_child(b"exit\n")
        wait(lambda: len(w.tab.panes) == 1, "natural exit")
        self.assertIs(w.current, first)
        first.term.feed_child(b"printf '\\x73urvived\\n'\n")
        wait(lambda: "survived" in content(first), "surviving pane")

    def test_meta_d_and_shift_d_split_in_the_right_direction(self):
        w = self.w
        self.press("d", META)
        ready(w.current)
        split = w.tab.root.get_first_child()
        self.assertEqual(split.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.press("D", META | SHIFT)
        ready(w.current)
        self.assertEqual(split.get_end_child().get_orientation(), Gtk.Orientation.VERTICAL)
        self.assertEqual(len(w.tab.panes), 3)

    def test_split_shortcut_record_cancel_save_and_reset(self):
        w = self.w
        path = w.settings.base / "split-shortcuts.json"
        self.addCleanup(app.reload_splits)
        self.addCleanup(path.unlink, missing_ok=True)

        def capture(letter, mods):
            sheet = w.get_visible_dialog()
            controller = next(
                c
                for c in sheet.observe_controllers()
                if isinstance(c, Gtk.EventControllerKey)
                and c.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE
            )
            self.assertTrue(controller.emit("key-pressed", ord(letter), 0, mods))
            return sheet.get_response_enabled("save")

        dialogs.edit_split(w, "split-right")
        self.assertTrue(capture("d", CMD))
        self.assertFalse(capture("d", 0))
        self.assertFalse(capture("T", CTRL | SHIFT))
        self.assertIn(tr("new-tab"), w.get_visible_dialog().get_body())
        self.assertTrue(capture("d", CTRL))
        self.assertIn("EOF", w.get_visible_dialog().get_body())
        response(w, "cancel")
        self.assertFalse(path.exists())
        self.assertFalse(w.key_pressed(None, Gdk.KEY_d, 0, CTRL))

        self.press("?", CTRL | SHIFT)
        shortcuts = w.get_visible_dialog()
        right, down = descendants(shortcuts, Adw.ActionRow)
        default = right.get_subtitle()
        right.emit("activated")
        self.assertEqual(w.get_visible_dialog().get_heading(), tr("split-right"))
        self.assertTrue(capture("d", CTRL))
        editor = w.get_visible_dialog()
        editor.set_close_response("save")
        editor.close()
        wait(lambda: w.get_visible_dialog() is shortcuts, "saved shortcut")
        self.assertNotEqual(default, right.get_subtitle())
        self.assertEqual(load_splits(w.settings), {(Gdk.KEY_d, CTRL): "split-right"})
        down.emit("activated")
        self.assertFalse(capture("d", CTRL))
        self.assertTrue(capture("D", CTRL | SHIFT))
        editor = w.get_visible_dialog()
        editor.set_close_response("save")
        editor.close()
        wait(lambda: w.get_visible_dialog() is shortcuts, "saved horizontal split")
        ctrl_d = Gtk.accelerator_get_label(Gdk.KEY_d, CTRL)
        shifted = Gtk.accelerator_get_label(Gdk.KEY_d, CTRL | SHIFT)
        self.assertTrue(right.get_subtitle().startswith(ctrl_d))
        self.assertNotIn(shifted, right.get_subtitle())
        self.assertTrue(down.get_subtitle().startswith(shifted))
        self.assertEqual(app.get_actions_for_accel("<Ctrl><Shift>d"), ["win.split-down"])
        self.assertFalse(app.get_actions_for_accel("<Ctrl>d"))
        shortcuts.close()
        wait(lambda: w.get_focus() == w.current.term, "restore terminal focus")
        self.assertEqual(len(w.tab.panes), 1)
        self.press("d", CTRL)
        ready(w.current)
        self.assertEqual(len(w.tab.panes), 2)
        root = w.tab.root.get_first_child()
        self.assertEqual(root.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertIs(root.get_end_child(), w.current.box)
        right_pane = w.current
        self.press("D", CTRL | SHIFT)
        ready(w.current)
        below = root.get_end_child()
        self.assertEqual(below.get_orientation(), Gtk.Orientation.VERTICAL)
        self.assertIs(below.get_start_child(), right_pane.box)
        self.assertIs(below.get_end_child(), w.current.box)
        self.assertEqual(len(w.tab.panes), 3)
        self.press("F", CTRL | SHIFT)
        self.assertFalse(w.key_pressed(None, Gdk.KEY_d, 0, CTRL))
        self.press(Gdk.KEY_Escape)
        dialogs.edit_split(w, "split-down")
        response(w, "reset")
        self.assertEqual(app.get_actions_for_accel("<Ctrl><Shift>d"), ["win.split-right"])
        dialogs.edit_split(w, "split-right")
        response(w, "reset")
        self.assertFalse(load_splits(w.settings))
        self.assertFalse(w.key_pressed(None, Gdk.KEY_d, 0, CTRL))

    def test_balance_three_columns(self):
        w = self.w
        for _ in range(2):
            w.perform("split-right")
            ready(w.current)
        w.perform("balance")

        def equal():
            widths = [pane.box.get_width() for pane in w.tab.panes]
            return min(widths) > 0 and max(widths) - min(widths) <= 2

        wait(equal, "three equally sized columns")

    def test_clear_preserves_input_and_shell_controls(self):
        w = self.w
        pane = w.current
        self.assertFalse(w.key_pressed(None, Gdk.KEY_F3, 0, 0))
        pane.term.feed_child(b"seq 1 75\n")
        wait(lambda: "74\n75\n" in content(pane) and not pane.command, "scrollback")
        pane.term.feed_child(b"echo still")
        wait(lambda: "echo still" in content(pane), "partial input")
        self.press("K", CTRL | SHIFT)
        wait(lambda: "74\n75\n" not in content(pane), "clear")
        self.assertIn("echo still", content(pane))
        pane.term.feed_child(b"-alive\n")
        wait(lambda: "\nstill-alive\n" in content(pane), "continued editing")

    def test_marks_after_old_output_is_evicted(self):
        w = self.w
        pane = w.current
        adjustment = pane.term.get_vadjustment()

        def output(count):
            old = pane.term.get_cursor_position()[1]
            pane.term.feed_child(f"seq 1 {count}\n".encode())
            wait(
                lambda: pane.marks and pane.marks[-1] > old and content(pane).strip().endswith("$"),
                "next shell prompt",
            )

        output(12000)
        self.assertGreater(pane.term.get_cursor_position()[1], adjustment.get_upper())
        w.perform("mark")
        saved = adjustment.get_value()
        output(100)
        w.perform("prev-mark")
        self.assertIn("seq 1 100", content(pane).splitlines()[0])
        w.perform("jump")
        self.assertEqual(adjustment.get_value(), saved - 101)
        w.perform("next-mark")
        self.assertIn("seq 1 100", content(pane).splitlines()[0])
        w.perform("next-mark")
        self.assertTrue(content(pane).strip().endswith("$"))
        pane.term.feed_child(b"echo kept")
        wait(lambda: "echo kept" in content(pane), "partial command")
        w.perform("clear")
        wait(lambda: adjustment.get_upper() == adjustment.get_page_size(), "history cleared")
        self.assertIn("echo kept", content(pane).splitlines()[0])
        self.assertFalse(pane.marks)
        pane.term.feed_child(b"\n")
        wait(lambda: "\nkept\n" in content(pane), "submit after clearing")

    def test_background_exit_leaves_find_in_focus(self):
        w = self.w
        background = w.current
        selected = w.new_tab()
        ready(selected.current)
        w.perform("find")
        background.term.feed_child(b"exit\n")
        wait(lambda: len(w.pages) == 1, "background exit")
        self.assertIs(w.tab, selected)
        self.assertTrue(w.search.get_visible())
        self.assertEqual(w.get_focus(), w.entry.get_delegate())

    def test_other_pane_exit_does_not_send_find_input_to_shell(self):
        w = self.w
        other = w.current
        w.perform("split-right")
        ready(w.current)
        w.perform("find")
        other.term.feed_child(b"exit\n")
        wait(lambda: len(w.tab.panes) == 1, "background pane exit")
        self.assertTrue(w.search.get_visible())
        self.assertEqual(w.get_focus(), w.entry.get_delegate())

    def test_command_execution_title_and_status(self):
        pane = self.w.current
        pane.term.feed_child(
            b'test -t 0 && test -t 1 && printf \'\\x50TY %s %s\\n\' "$TERM" "$COLORTERM"\n'
        )
        wait(lambda: "PTY xterm-256color truecolor" in content(pane), "real PTY")
        pane.term.feed_child(b"false\n")
        wait(lambda: pane.status == 1, "exit status")
        self.assertIn("1", self.w.exit_label.get_text())
        wait(lambda: pane.marks, "shell prompt marks")
        pane.term.feed_child(b"printf '\\033]0;Linux title\\007'; read -r value; echo got:$value\n")
        wait(lambda: self.w.get_title().startswith("Linux title"), "title escape")
        pane.term.feed_child(b"done\n")
        wait(lambda: "got:done" in content(pane), "read")
        self.w.perform("zoom-in")
        self.assertGreater(pane.term.get_font_scale(), 1)
        self.w.perform("zoom-normal")
        self.assertEqual(pane.term.get_font_scale(), 1)

    def test_tabs_transfer_reorder_and_undo(self):
        w = self.w
        first = w.tab
        self.press("T", CTRL | SHIFT)
        second = w.tab
        ready(second.current)
        self.press("t", CMD)
        third = w.tab
        ready(third.current)
        self.assertEqual(w.tabs.get_n_pages(), 3)
        self.press(Gdk.KEY_Tab, CTRL)
        self.assertIs(w.tab, second)
        self.press(Gdk.KEY_Tab, CTRL)
        self.assertIs(w.tab, first)
        w.key_released(None, Gdk.KEY_Control_L, 0, 0)
        self.press("3", Gdk.ModifierType.ALT_MASK)
        self.assertIs(w.tab, third)
        w.perform("move-left")
        self.assertEqual(w.tabs.get_page_position(third.page), 1)
        self.press("w", CMD)
        wait(lambda: w.tabs.get_n_pages() == 2, "close tab")
        self.press("T", CMD | SHIFT)
        ready(w.current)
        self.assertEqual(len(w.pages), 3)
        other = Window(app)
        other.present()
        w.tabs.transfer_page(second.page, other.tabs, 0)
        wait(lambda: other.tab is second and second.current.term.get_mapped(), "tab transfer")
        self.assertIs(second.window, other)
        other.perform("split-right")
        ready(other.current)
        self.assertEqual(len(second.panes), 2)
        self.assertEqual(len(w.tab.panes), 1)

    def test_find_regex_selection_clipboard_and_safe_paste(self):
        w = self.w
        pane = w.current
        pane.term.feed_child(b"printf '\\x4eEEDLE.42\\n'\n")
        wait(lambda: "NEEDLE.42" in content(pane), "test line")
        self.press("F", CTRL | SHIFT)
        w.entry.set_text("needle.42")
        wait(lambda: pane.term.get_has_selection(), "literal search")
        self.assertEqual(pane.term.get_text_selected(Vte.Format.TEXT), "NEEDLE.42")
        pane.copy()
        w.regex.set_active(True)
        w.entry.set_text("[")
        wait(lambda: w.entry.has_css_class("error"), "invalid regex")
        w.entry.set_text(r"NEEDLE\.\d+")
        wait(
            lambda: not w.entry.has_css_class("error") and pane.term.get_has_selection(),
            "regular expression",
        )
        self.press(Gdk.KEY_Escape)
        w.perform("paste")
        wait(lambda: "NEEDLE.42" in content(pane).strip().splitlines()[-1], "clipboard paste")
        pane.term.feed_child(b"\x03")
        pane.paste_text("echo dangerous\n")
        self.assertEqual(w.get_visible_dialog().get_heading(), tr("paste-warning"))
        response(w, "cancel")
        self.assertNotIn("dangerous", content(pane))
        pane.paste_text("echo trimmed\n")
        response(w, "paste-trim")
        wait(lambda: content(pane).strip().endswith("echo trimmed"), "paste without newline")
        self.assertNotIn("\ntrimmed\n", content(pane))

    def test_find_keeps_clipboard_input_out_of_shell(self):
        w = self.w
        term = w.current.term
        self.press("F", CTRL | SHIFT)
        term.get_clipboard().set("search-only")
        self.press("V", CTRL | SHIFT)
        wait(lambda: w.entry.get_text() == "search-only", "paste into Find")
        self.assertNotIn("search-only", content(w.current))
        self.press("a", CMD)
        self.assertEqual(w.entry.get_selection_bounds(), (0, len("search-only")))
        term.grab_focus()
        wait(lambda: not w.search.get_visible(), "return to terminal")
        self.assertFalse(w.key_pressed(None, Gdk.KEY_Return, 0, 0))
        self.assertFalse(w.key_pressed(None, Gdk.KEY_Escape, 0, 0))

    def test_protect_jobs_and_quit(self):
        w = self.w
        pane = w.current
        pane.term.feed_child(b"cat\n")
        wait(lambda: pane.job() == "cat", "foreground process group")
        self.press("W", CTRL | SHIFT)
        self.assertIn("cat", w.get_visible_dialog().get_body())
        response(w, "cancel")
        self.assertEqual(pane.job(), "cat")
        pane.term.feed_child(b"\x03")
        wait(lambda: not pane.job(), "return to prompt")
        self.press("D", CTRL | SHIFT)
        ready(w.current)
        w.close()
        self.assertTrue(w.get_visible_dialog())
        response(w, "cancel")
        self.assertEqual(len(w.tab.panes), 2)
        for item in w.tab.panes:
            self.assertTrue(Path(f"/proc/{item.pid}").exists())

    def test_confirmed_window_close_releases_all_sessions(self):
        w = self.w
        w.perform("split-right")
        ready(w.current)
        w.perform("new-tab")
        ready(w.current)
        pids = [p.pid for tab in w.pages.values() for p in tab.panes]
        w.close()
        response(w, "close")
        wait(lambda: w not in app.get_windows(), "window removal")
        self.assertNotIn(w, app.controllers)
        self.assertFalse(w.pages)
        self.assertTrue(all(not w.tabs.handler_is_connected(handler) for handler in w.tab_handlers))
        wait(lambda: all(not Path(f"/proc/{pid}").exists() for pid in pids), "reaped child processes")

    def test_dialogs_settings_and_open_quickly(self):
        w = self.w
        self.press("o", CMD | SHIFT)
        quick = w.get_visible_dialog()
        entry = next(descendants(quick, Gtk.SearchEntry))
        rows = next(descendants(quick, Gtk.ListBox))
        entry.set_text(tr("split-down"))
        self.assertIn(
            tr("split-down"), [x.get_text() for x in descendants(rows.get_selected_row(), Gtk.Label)]
        )
        entry.emit("activate")
        wait(lambda: len(w.tab.panes) == 2, "Open Quickly command")
        ready(w.current)
        self.press(",", CTRL)
        prefs = w.get_visible_dialog()
        other = Window(app)
        other.new_tab(str(home))
        other.present()
        ready(other.current)
        other.perform("settings")
        self.assertIsNone(other.get_visible_dialog())
        self.assertIs(w.get_visible_dialog(), prefs)
        choices = next(descendants(prefs, Adw.ComboRow))
        choices.set_selected(w.settings.names.index("Solarized Dark"))
        wait(lambda: w.current.profile == "Solarized Dark", "profile apply")
        self.assertEqual(Settings(args.suite).default, "Solarized Dark")
        choices.set_selected(w.settings.names.index("Regular"))
        prefs.close()
        wait(lambda: not w.get_visible_dialog(), "settings close")
        self.press("?", CTRL | SHIFT)
        self.assertIsNotNone(next(descendants(w.get_visible_dialog(), Adw.ShortcutLabel)))

    def test_arrangement_rebuilds_fresh_sessions(self):
        w = self.w
        w.tab.title = "Working"
        w.perform("split-right")
        ready(w.current)
        w.perform("split-down")
        ready(w.current)
        w.perform("new-tab")
        ready(w.current)
        before = [p.pid for t in w.pages.values() for p in t.panes]
        self.press("S", CTRL | SHIFT)
        dialog = w.get_visible_dialog()
        dialog.get_extra_child().set_text("project")
        response(w, "save")
        self.assertIn("project", arrangements.load(w.settings))
        dialogs.restore(w, "project")
        self.assertEqual(len(w.pages), 4)
        restored = w.pages[w.tabs.get_nth_page(2)]
        self.assertEqual(restored.title, "Working")
        self.assertEqual(len(restored.panes), 3)
        self.assertEqual(w.tabs.get_page_position(w.tab.page), 3)
        wait(lambda: all(p.pid for p in restored.panes), "restored shells")
        self.assertTrue(all(p.pid not in before for p in restored.panes))

    def test_scrollback_unicode_and_terminal_links(self):
        w = self.w
        pane = w.current
        pane.term.feed_child(b"seq 1 12000; printf '\\x64one-burst\\n'\n")
        wait(lambda: "done-burst" in content(pane), "large output", 20)
        self.assertGreater(pane.term.get_vadjustment().get_upper(), 9000)
        pane.term.feed_child("printf '漢字  λ  café\\n'\n".encode())
        wait(lambda: "\n漢字  λ  café\n" in content(pane), "Unicode")
        pane.term.feed_child(
            b"printf '\\033]8;;https://iterm2.com/\\033\\\\label\\033]8;;\\033\\\\\\n'\n"
        )
        wait(lambda: "\nlabel\n" in content(pane), "OSC 8 hyperlink")
        term = pane.term
        y = (term.get_row_count() - 1.5) * term.get_char_height() + 5
        wait(lambda: pane.url(2 * term.get_char_width(), y) == "https://iterm2.com/", "clickable URL")
        pane.term.feed_child(b"printf '\\033]8;;file:///tmp/test\\033\\\\local\\033]8;;\\033\\\\\\n'\n")
        wait(lambda: "\nlocal\n" in content(pane), "local URL")
        self.assertIsNone(pane.url(2 * term.get_char_width(), y))

    @unittest.skipUnless(Path("/usr/bin/vim").exists(), "Vim is optional")
    def test_vim_fullscreen_split_resize_and_return(self):
        w = self.w
        pane = w.current
        test_file = home / "vim-test.txt"
        test_file.write_text("terminal-in-vim\n")
        pane.term.feed_child(b"vim -Nu NONE -i NONE -n vim-test.txt\n")
        wait(lambda: "terminal-in-vim" in content(pane) and pane.job() == "vim", "Vim screen")
        cols = pane.term.get_column_count()
        w.perform("split-right")
        ready(w.current)
        wait(lambda: pane.term.get_column_count() < cols, "Vim split resize")
        w.perform("close")
        wait(lambda: pane.term.get_column_count() == cols, "Vim full width")
        pane.term.feed_child(b"Goedited\x1b:wq\r")
        wait(lambda: not pane.job() and "edited" in test_file.read_text(), "Vim exit")
        self.assertNotIn("terminal-in-vim", content(pane))

    def test_failed_spawn_and_restart(self):
        w = self.w
        pane = w.new_tab(argv=["/nonexistent/no-such-program"]).current
        wait(lambda: pane.exited and pane.ended.get_revealed(), "safe spawn failure")
        w.perform("restart")
        ready(pane)
        self.assertFalse(pane.ended.get_revealed())
        pane = w.new_tab(argv=["/bin/sh", "-c", "exit 42"]).current
        wait(lambda: pane.exited and pane.status == 42, "command exit status")
        w.perform("close")
        self.assertEqual(len(w.pages), 2)

    @unittest.skipUnless(Path("/usr/bin/tmux").exists(), "tmux is optional")
    def test_tmux_reattach(self):
        w = self.w
        w.perform("tmux")
        client = w.current
        wait(lambda: client.pid and tmux_sessions(), "private tmux server")
        (session,) = tmux_sessions()
        wait(lambda: client.term.get_mapped() and "$" in content(client), "tmux shell")
        client.term.feed_child(b"export ITERM_CHECK=reattached\n")
        wait(lambda: "ITERM_CHECK" in content(client), "tmux command")
        client.term.feed_child(b"\x02d")
        wait(lambda: client.closed, "tmux detach")
        pane = w.new_tab(argv=["tmux", "attach-session", "-t", session[0]]).current
        wait(lambda: pane.pid and "ITERM_CHECK" in content(pane), "restored tmux screen")
        pane.term.feed_child(b"printf '\\x73tate:%s\\n' \"$ITERM_CHECK\"\n")
        wait(lambda: "state:reattached" in content(pane), "restored environment")
        pane.term.feed_child(b"exit\n")
        wait(lambda: pane.closed, "end tmux")


if __name__ == "__main__":
    try:
        unittest.main(argv=[sys.argv[0], *others], verbosity=2, warnings="default")
    finally:
        if (home / f"tmux-{os.getuid()}/default").is_socket():
            subprocess.run(
                ["tmux", "-S", str(home / f"tmux-{os.getuid()}/default"), "kill-server"],
                check=False,
                stderr=subprocess.DEVNULL,
            )
        app.quit()
        sandbox.cleanup()
