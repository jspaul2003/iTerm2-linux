"""PTYSession's Linux counterpart. VTE owns each child, PTY and screen."""

import os
import plistlib
import pwd
import shlex
import socket
import uuid
import weakref
from collections import deque
from pathlib import Path

from . import data
from .profiles import plain
from .ui import (
    CASELESS,
    MULTILINE,
    Adw,
    Gdk,
    Gio,
    GLib,
    Gtk,
    Pango,
    Vte,
    alert,
    button,
    color,
    confirm,
    label,
    menu,
    tr,
    watch,
)

# Fedora's array-based __vte_precmd reports the status of its local assignment
# (always zero). Ask Bash for the actual status before running any prompt hooks.
# This command is private to a new interactive Bash. Leave existing hooks alone.
BASH_STATUS = Vte.TERMPROP_NAME_PREFIX + "iterm2.status"
Vte.install_termprop(BASH_STATUS, Vte.PropertyType.UINT, Vte.PropertyFlags.EPHEMERAL)
BASH_PROMPT = (
    r"PROMPT_COMMAND=printf '\033]666;" + BASH_STATUS + r"""=%d\033\\' "$?"; export -n PROMPT_COMMAND"""
)
LOCAL = f"{pwd.getpwuid(os.getuid()).pw_name}@{socket.gethostname().split('.')[0]}"

CURSORS = (Vte.CursorShape.UNDERLINE, Vte.CursorShape.IBEAM, Vte.CursorShape.BLOCK)
HTTP_RULE = next(
    rule["regex"]
    for rule in plistlib.loads(data("SmartSelectionRules.plist"))["Rules"]
    if rule.get("notesLocalizationKey") == "SmartSelection.Rule.HTTPURL"
)


def shell():
    path = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell
    return path if os.path.isabs(path) and os.access(path, os.X_OK) else "/bin/sh"


def display_path(cwd):
    home = str(Path.home())
    if cwd == home or cwd.startswith(home + "/"):
        cwd = "~" + cwd[len(home) :]
    return plain(cwd, 2048)


def process_name(pid):
    if pid:
        try:
            return plain(Path(f"/proc/{pid}/comm").read_text(errors="replace"))
        except OSError:
            pass
    return ""


class Pane:
    def __init__(self, tab, directory, profile, argv=None):
        self.tab = weakref.proxy(tab)
        self.directory = directory
        self.profile = profile
        self.argv = argv
        self.pid = None
        self.closed = False
        self.exited = False
        self.zoom = 1.0
        self.status = None
        self.got_bash_status = False
        self.command = False
        self.title = ""
        self.marks = deque(maxlen=2000)
        self.mark = None
        self.cleared_through = 0
        self.active_order = 0
        self.link = None
        self.cancellable = Gio.Cancellable()
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        self.box.add_css_class("pane")
        self.header = Gtk.Box(spacing=4)
        self.header.add_css_class("pane-title")
        self.heading = label(hexpand=True, xalign=0.5)
        self.header.append(self.heading)
        for icon, key in [("view-fullscreen", "maximize"), ("window-close", "close")]:
            control = button(icon, key)
            watch(control, "clicked", self.header_action, key)
            self.header.append(control)
        focus = Gtk.GestureClick()
        watch(focus, "pressed", self.header_click)
        self.heading.add_controller(focus)
        self.box.append(self.header)
        term = self.term = Vte.Terminal(hexpand=True, vexpand=True)
        term.set_size_request(96, 42)
        term.set_scroll_on_output(False)
        term.set_scroll_on_keystroke(True)
        term.set_allow_hyperlink(True)
        term.set_audible_bell(False)
        term.set_mouse_autohide(True)
        term.set_word_char_exceptions("-/+~_.")
        term.search_set_wrap_around(True)
        self.apply()
        scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(term)
        self.box.append(scroll)
        self.ended = Adw.Banner(title=tr("ended"), button_label=tr("restart"), use_markup=False)
        watch(self.ended, "button-clicked", self.header_action, "restart")
        self.box.append(self.ended)
        watch(term.get_vadjustment(), "changed", self.resized)
        watch(term, "child-exited", self.child_exited)
        watch(term, "termprop-changed", self.changed)
        watch(term, "selection-changed", self.selection_changed)
        watch(term, "bell", self.bell)
        watch(term, "contents-changed", self.output)
        watch(term, "increase-font-size", self.change_zoom, 1)
        watch(term, "decrease-font-size", self.change_zoom, -1)
        watch(term, "setup-context-menu", self.context)
        self.add_links()
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        watch(drop, "drop", self.drop_files)
        term.add_controller(drop)

    @property
    def window(self):
        return self.tab.window

    def apply(self):
        profile = self.window.settings.profile(self.profile)
        self.profile = profile.name
        term = self.term
        term.set_font(Pango.FontDescription.from_string(profile.font))
        term.set_scrollback_lines(profile.lines)
        term.set_bold_is_bright(profile.bright)
        term.set_cursor_shape(CURSORS[profile.cursor])
        term.set_cursor_blink_mode(Vte.CursorBlinkMode.ON if profile.blink else Vte.CursorBlinkMode.OFF)
        colors = {k: color(v) for k, v in profile.colors.items()}
        term.set_colors(
            colors["Foreground"], colors["Background"], [colors[f"Ansi {index}"] for index in range(16)]
        )
        term.set_color_cursor(colors["Cursor"])
        term.set_color_cursor_foreground(colors["Cursor Text"])
        term.set_color_highlight(colors["Selection"])
        term.set_color_highlight_foreground(colors["Selected Text"])
        term.set_color_bold(colors["Bold"])

    def start(self):
        if self.closed:
            return
        self.exited = False
        self.ended.set_revealed(False)
        self.status = None
        self.got_bash_status = False
        self.command = False
        self.term.set_input_enabled(True)
        env = [
            "TERM=xterm-256color",
            "COLORTERM=truecolor",
            "TERM_PROGRAM=iterm2-linux",
            "ITERM_PROFILE=" + self.profile,
            "ITERM_SESSION_ID=" + str(uuid.uuid4()),
            "PWD=" + self.directory,
        ]
        command = self.argv or ([shell(), "-l"] if self.window.settings.flags["login"] else [shell()])
        if (
            not self.argv
            and os.path.basename(command[0]) == "bash"
            and "PROMPT_COMMAND" not in os.environ
        ):
            env.append(BASH_PROMPT)
        self.term.spawn_async(
            Vte.PtyFlags.DEFAULT,
            self.directory,
            command,
            env,
            GLib.SpawnFlags.SEARCH_PATH,
            None,
            None,
            -1,
            self.cancellable,
            self.spawned,
            None,
        )

    def spawned(self, _term, pid, error, *_args):
        if self.closed:
            return
        if error:
            self.exited = True
            self.term.set_input_enabled(False)
            self.ended.set_title(plain(error.message, 1024))
            self.ended.set_revealed(True)
            self.window.refresh()
        elif not self.exited:
            self.pid = pid
            self.window.refresh()

    def cwd(self):
        # A remote OSC 7 must never choose a directory for a new local shell.
        if self.pid:
            try:
                path = os.readlink(f"/proc/{self.pid}/cwd")
                if os.path.isabs(path) and os.path.isdir(path):
                    self.directory = path
            except OSError:
                pass
        return self.directory if os.path.isdir(self.directory) else str(Path.home())

    def foreground(self):
        pty = self.term.get_pty()
        if self.pid and pty:
            try:
                return os.tcgetpgrp(pty.get_fd())
            except OSError:
                pass
        return None

    def job(self):
        if self.pid:
            group = self.foreground()
            if group and group != self.pid:
                return process_name(group) or str(group)
            if self.argv or self.command:
                return process_name(self.pid) or str(self.pid)
            try:
                children = Path(f"/proc/{self.pid}/task/{self.pid}/children").read_text().split()
                if children:
                    return process_name(int(children[0])) or children[0]
            except OSError:
                pass
        return ""

    def caption(self):
        return self.title or f"{LOCAL}:{display_path(self.directory)}"

    def changed(self, term, prop):
        if self.closed:
            return
        if prop == Vte.TERMPROP_XTERM_TITLE:
            self.title = plain(term.dup_termprop_string(prop)[0], 256)
        elif prop == Vte.TERMPROP_SHELL_PREEXEC:
            self.command = True
        elif prop in (Vte.TERMPROP_SHELL_POSTEXEC, BASH_STATUS):
            if prop == BASH_STATUS:
                self.got_bash_status = True
                self.cwd()
                self.add_mark()
            elif self.got_bash_status:
                return
            ok, result = term.get_termprop_uint(prop)
            self.status = result if ok else None
            self.command = False
        elif prop == Vte.TERMPROP_SHELL_PRECMD:
            self.command = False
            self.cwd()
            self.add_mark()
        elif prop == Vte.TERMPROP_CURRENT_DIRECTORY_URI:
            self.cwd()
        else:
            return
        self.tab.refresh()
        if self.window.current is self:
            self.window.refresh(
                prop == BASH_STATUS or (prop == Vte.TERMPROP_SHELL_PRECMD and not self.got_bash_status)
            )

    def add_mark(self):
        row = self.term.get_cursor_position()[1]
        if not self.marks or row != self.marks[-1]:
            self.marks.append(row)

    def history_origin(self):
        # VTE numbers cursor rows from the start of the session. GtkAdjustment
        # starts at zero again after clearing or evicting lines from scrollback.
        row = self.term.get_cursor_position()[1]
        retained = round(self.term.get_vadjustment().get_upper())
        return max(self.cleared_through, row + 1 - retained)

    def save_mark(self):
        self.mark = self.history_origin() + self.term.get_vadjustment().get_value()
        self.add_mark()

    def go_mark(self, direction):
        adjustment = self.term.get_vadjustment()
        origin = self.history_origin()
        top = origin + adjustment.get_value()
        bottom = origin + adjustment.get_upper() - adjustment.get_page_size()
        if direction == 0:
            target = self.mark
        elif direction < 0:
            target = next((m for m in reversed(self.marks) if origin <= m < top), None)
        else:
            target = next((m for m in self.marks if m > top), bottom)
        if target is not None and target >= origin:
            adjustment.set_value(target - origin)

    def clear_buffer(self):
        # Like clearBufferWithoutTriggersSavingPrompt:YES, keep the line that
        # is being edited. Do not reset bracketed paste or send input to a job.
        adjustment = self.term.get_vadjustment()
        start = self.history_origin() + round(adjustment.get_upper() - adjustment.get_page_size())
        last = self.term.get_cursor_position()[1]
        if self.marks and not self.command and start <= self.marks[-1] <= last:
            last = self.marks[-1]
        above = max(0, last - start)
        move = f"\x1b[{above}S\x1b[{above}A" if above else ""
        self.term.feed((move + "\x1b[3J").encode())
        self.cleared_through = last
        self.marks.clear()
        self.mark = None

    def change_zoom(self, _term, delta):
        self.zoom = max(0.5, min(3, self.zoom + delta * 0.1)) if delta else 1.0
        self.term.set_font_scale(self.zoom)
        self.window.refresh()

    def selection_changed(self, term):
        if (
            not self.closed
            and self.window.settings.flags["copy"]
            and term.get_has_selection()
            and term.has_focus()
            and not self.window.search.get_visible()
        ):
            self.copy()

    def copy(self):
        if self.term.get_has_selection():
            self.term.copy_clipboard_format(Vte.Format.TEXT)

    def paste(self):
        def receive(clipboard, result):
            try:
                text = clipboard.read_text_finish(result)
            except GLib.Error as exc:
                if not self.closed and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    alert(self.window, "error", exc.message)
                return
            if text and not self.closed:
                self.paste_text(text)

        self.term.get_clipboard().read_text_async(self.cancellable, receive)

    def paste_text(self, text):
        # Use VTE's bracketed paste support, even for a file drop.
        if "\n" not in text and "\r" not in text:
            self.term.paste_text(text)
            return

        def approved(answer):
            if self.closed:
                return
            if answer == "paste":
                self.term.paste_text(text)
            elif answer == "paste-trim":
                self.term.paste_text(text.rstrip("\r\n"))

        preview = text[:500] + ("…" if len(text) > 500 else "")
        extra = "paste-trim" if text.rstrip("\r\n") != text else None
        confirm(self.window, "paste-warning", preview, "paste", approved, extra=extra)

    def drop_files(self, _target, value, _x, _y):
        paths = [file.get_path() for file in value.get_files() if file.get_path()]
        if not paths:
            return False
        self.tab.focus(self)
        self.paste_text(shlex.join(paths) + " ")
        return True

    def add_links(self):
        for pattern in (HTTP_RULE, r"\bhttps?://(?:\[[a-f0-9:]+\]|[0-9.]+)(?::\d+)?(?:/[^\s<>]*)?"):
            regex = Vte.Regex.new_for_match(pattern, -1, Vte.REGEX_FLAGS_DEFAULT | MULTILINE | CASELESS)
            tag = self.term.match_add_regex(regex, 0)
            self.term.match_set_cursor_name(tag, "pointer")
        gesture = Gtk.GestureClick(button=1)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        watch(gesture, "pressed", self.link_click)
        self.term.add_controller(gesture)
        self.pointer = None
        motion = Gtk.EventControllerMotion()
        watch(motion, "motion", self.pointer_moved)
        watch(motion, "leave", self.pointer_moved)
        self.term.add_controller(motion)

    def pointer_moved(self, _controller, *position):
        self.pointer = position
        if (
            position
            and not self.closed
            and self.window.settings.flags["follow"]
            and self.window.is_active()
            and not self.window.get_visible_dialog()
            and self.window.current != self
            and not self.window.search.get_visible()
        ):
            self.tab.focus(self)

    def url(self, x, y):
        link = self.term.check_hyperlink_at(x, y) or self.term.check_match_at(x, y)[0]
        if link and link.lower().startswith(("https://", "http://")):
            return link
        return None

    def link_click(self, gesture, _count, x, y):
        if gesture.get_current_event_state() & (
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SUPER_MASK
        ):
            link = self.url(x, y)
            if link:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                Gtk.UriLauncher.new(link).launch(self.window, None)

    def context(self, term, context):
        if context is None:
            return
        self.tab.focus(self)
        # Vte.EventContext.get_coordinates only exposes the success flag in GI.
        self.link = self.url(*self.pointer) if self.pointer else None
        items = ["copy", "paste", "select-all"]
        if self.link:
            items.insert(0, "copy-url")
        layout = ["split-right", "split-down", "maximize"]
        term.set_context_menu_model(menu(items, ["find", "clear"], layout, ["close"]))

    def resized(self, _adjustment):
        if not self.closed and self.window.current is self:
            self.window.resize_label()

    def header_click(self, _gesture, count, _x, _y):
        self.tab.focus(self)
        if count == 2:
            self.tab.maximize()

    def header_action(self, _button, key):
        self.tab.focus(self)
        self.window.perform(key)

    def bell(self, _term):
        if not self.closed:
            self.tab.page.set_needs_attention(True)
            if self.window.current is self:
                self.window.toast(tr("session") + " • " + self.caption())

    def output(self, _term):
        if not self.closed and self.tab.page and self.tab.page != self.window.tabs.get_selected_page():
            self.tab.page.set_needs_attention(True)

    def child_exited(self, _term, code):
        self.pid = None
        self.exited = True
        if self.closed:
            return
        if self.argv and code:
            self.status = os.waitstatus_to_exitcode(code)
            self.command = False
            self.term.set_input_enabled(False)
            self.ended.set_title(f"{tr('ended')}   ·   {self.status}")
            self.ended.set_revealed(True)
            self.window.refresh()
        else:
            self.tab.remove(self)

    def dispose(self):
        self.closed = True
        self.cancellable.cancel()
        # Release the widget so VTE hangs up the PTY and reaps its child.
        # set_pty(None) crashes inside vte_terminal_set_pty on VTE 0.84.
        self.term.get_parent().set_child(None)
        self.term = None
