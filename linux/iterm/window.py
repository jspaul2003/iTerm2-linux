"""GTK application, per-window actions and session lifecycle."""

import json
import shutil
import time
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import data, dialogs, git_state
from .arrangements import validated
from .identity import APP_ID
from .keys import KEYS, SHIFT, SPLITS, load_splits, shortcut, split_accels
from .profiles import Settings, plain
from .session import display_path
from .tabs import Tab, balance
from .ui import (
    CASELESS,
    MULTILINE,
    Adw,
    Gdk,
    Gio,
    GLib,
    Gtk,
    Vte,
    alert,
    button,
    confirm,
    entry_dialog,
    label,
    menu,
    tr,
    watch,
)


def branch_name(path):
    # A symbolic-ref lookup avoids scanning a large worktree or running filters.
    try:
        git = git_state.Git(path, time.monotonic() + 1)
        name = git("symbolic-ref", "--quiet", "--short", "HEAD")
        if name:
            return plain(git_state.decode(name))
    except git_state.Timeout:
        pass
    return ""


class App(Adw.Application):
    def __init__(self, app_id, suite):
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        # GTK owns the C windows. Keep their Python controllers alive as long
        # as any pane or signal holds a weak reference to them.
        self.controllers = set()
        self.prefs = Settings(suite)
        self.split_keys = {}
        self.worker = ThreadPoolExecutor(2, thread_name_prefix="iterm-git")
        self.undo = deque(maxlen=15)
        GLib.set_application_name("iTerm2")
        GLib.set_prgname(APP_ID)

    def set_splits(self, bindings):
        if self.split_keys == bindings:
            return
        self.split_keys = bindings
        for action in SPLITS:
            self.set_accels_for_action("win." + action, split_accels(action, bindings, terminal=False))

    def reload_splits(self, window=None, _prop=None):
        # A separate shortcut editor can update bindings while this app is open.
        if window and not window.is_active():
            return
        try:
            self.set_splits(load_splits(self.prefs))
        except (OSError, ValueError, RecursionError):
            # Fail open for shell input. Editing reports the original error.
            self.set_splits({})

    def do_window_added(self, window):
        Adw.Application.do_window_added(self, window)
        self.controllers.add(window)

    def do_window_removed(self, window):
        if isinstance(window, Window):
            window.release()
        self.controllers.discard(window)
        Adw.Application.do_window_removed(self, window)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ID)
        css = Gtk.CssProvider()
        css.load_from_string(data("terminal.css").decode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        for name, accels in KEYS.items():
            # Let full-screen applications receive F3 outside Find.
            shortcuts = [a for a in accels if not a.endswith("F3")]
            self.set_accels_for_action("win." + name, shortcuts)
        self.reload_splits()
        self.theme()

    def theme(self):
        scheme = Adw.ColorScheme.FORCE_LIGHT if self.prefs.flags["light"] else Adw.ColorScheme.FORCE_DARK
        self.get_style_manager().set_color_scheme(scheme)

    def do_command_line(self, command_line):
        opts = json.loads(command_line.get_arguments()[1])
        cwd = opts.get("working_directory")
        profile = opts.get("profile")
        if opts.get("import_profile"):
            try:
                names = self.prefs.import_file(Path(opts["import_profile"]))
            except (OSError, ValueError) as exc:
                command_line.printerr_literal(f"{tr('invalid-profile')} • {exc}\n")
                return 1
            profile = profile or names[0]
            self.update()
        if profile and profile not in self.prefs.names:
            command_line.printerr_literal(f"{tr('invalid-profile')} • {profile}\n")
            return 1
        window = self.get_active_window() if opts.get("tab") else None
        if not window:
            window = Window(self)
        window.new_tab(cwd, profile, opts.get("execute"))
        window.present()
        if self.prefs.error:
            alert(window, "error", self.prefs.error)
        elif opts.get("bind_split"):
            dialogs.edit_split(window, "split-right")
        return 0

    def update(self):
        self.theme()
        for window in self.get_windows():
            window.apply_settings()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="iTerm2", default_width=1040, default_height=660)
        self.add_css_class("iterm")
        self.settings = app.prefs
        self.pages = {}
        self.quitting = False
        self.git_path = None
        self.git_request = None
        self.search_pane = None
        self.tab_menu_target = None
        self.mru = []
        self.mru_index = 0
        self.tabs = Adw.TabView(vexpand=True, shortcuts=Adw.TabViewShortcuts(0))
        self.tabs.set_default_icon(Gio.ThemedIcon.new("utilities-terminal-symbolic"))
        self.bar = Adw.TabBar(view=self.tabs, expand_tabs=True)
        self.bar.add_css_class("iterm-tabs")
        self.overlay = Adw.ToastOverlay()
        self.set_content(self.overlay)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.overlay.set_child(column)
        self.build_actions()
        column.append(self.build_header())
        column.append(self.bar)
        self.search = self.build_search()
        column.append(self.search)
        column.append(self.tabs)
        self.statusbar = self.build_status()
        column.append(self.statusbar)
        self.tab_handlers = [
            watch(self.tabs, "notify::selected-page", self.selected),
            watch(self.tabs, "page-reordered", self.number_tabs),
            watch(self.tabs, "close-page", self.page_close),
            watch(self.tabs, "page-detached", self.detached),
            watch(self.tabs, "page-attached", self.attached),
            watch(self.tabs, "setup-menu", self.tab_context),
            watch(self.tabs, "create-window", self.detach_window),
        ]
        self.tabs.set_menu_model(menu(["rename", "new-tab"], ["move-left", "move-right"], ["close-tab"]))
        watch(self, "close-request", self.window_close)
        watch(self, "notify::is-active", app.reload_splits)
        self.focus_handler = watch(self, "notify::focus-widget", self.focus_changed)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        watch(keys, "key-pressed", self.key_pressed)
        watch(keys, "key-released", self.key_released)
        self.add_controller(keys)
        self.apply_settings()

    @property
    def tab(self):
        return self.pages.get(self.tabs.get_selected_page())

    @property
    def current(self):
        return self.tab.current if self.tab else None

    def build_header(self):
        header = Adw.HeaderBar()
        header.add_css_class("iterm-header")
        header.add_css_class("flat")
        self.title_label = label("title", label="iTerm2", max_width_chars=56)
        header.set_title_widget(self.title_label)
        header.pack_start(button("list-add", "new-tab", "new-tab"))
        header.pack_start(button("view-dual", "split-right", "split-right"))
        down = button("view-dual", "split-down", "split-down")
        down.add_css_class("split-down")
        header.pack_start(down)
        dropdown = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="iTerm2")
        popup = menu(["new-window", "new-tab", "tmux"], ["quick", "rename", "maximize", "balance"])
        popup.append_submenu(tr("profiles"), self.profile_model)
        popup.append_submenu(tr("arrangements"), menu(["save-layout", "restore-layout"]))
        popup.append_submenu(
            tr("terminal"),
            menu(
                ["zoom-in", "zoom-out", "zoom-normal", "fullscreen"],
                ["mark", "jump", "prev-mark", "next-mark"],
                ["clear", "restart"],
            ),
        )
        popup.append_section(None, menu(["settings", "shortcuts"], ["undo", "close-tab", "close"]))
        dropdown.set_menu_model(popup)
        header.pack_end(dropdown)
        header.pack_end(button("edit-find", "find", "find"))
        header.pack_end(button("view-grid", "quick", "quick"))
        return header

    def build_actions(self):
        for key in [*KEYS, "copy-url", "tmux", "restart"]:
            action = Gio.SimpleAction.new(key, None)
            watch(action, "activate", self.action, key)
            self.add_action(action)
        self.lookup_action("tmux").set_enabled(bool(shutil.which("tmux")))
        self.profile_model = Gio.Menu()
        action = Gio.SimpleAction.new("profile", GLib.VariantType.new("s"))
        watch(action, "activate", self.select_profile)
        self.add_action(action)

    def apply_settings(self):
        if self.settings.flags["light"]:
            self.add_css_class("light")
        else:
            self.remove_css_class("light")
        self.statusbar.set_visible(self.settings.flags["status"])
        self.bar.set_autohide(not self.settings.flags["tabs"])
        self.profile_model.remove_all()
        for name in self.settings.names:
            item = Gio.MenuItem.new(name.replace("_", "__"), None)
            item.set_action_and_target_value("win.profile", GLib.Variant("s", name))
            self.profile_model.append_item(item)
        for tab in self.pages.values():
            for pane in tab.panes:
                pane.apply()
            tab.refresh()
        self.refresh()

    def select_profile(self, _action, value):
        if self.current:
            self.current.profile = value.get_string()
            self.current.apply()
            self.refresh()
            self.current.term.grab_focus()

    def build_status(self):
        strip = Gtk.Box(spacing=8)
        strip.add_css_class("status-strip")
        self.path_label = label(hexpand=True, xalign=0, max_width_chars=80)
        self.branch = label("branch", max_width_chars=26)
        self.exit_label = label()
        self.dimensions = label()
        self.preset = Gtk.MenuButton(menu_model=self.profile_model, tooltip_text=tr("profiles"))
        self.preset.add_css_class("flat")
        strip.append(Gtk.Image.new_from_icon_name("folder-open-symbolic"))
        for child in (self.path_label, self.branch, self.exit_label, self.dimensions, self.preset):
            strip.append(child)
        return strip

    def toast(self, message):
        toast = Adw.Toast.new(GLib.markup_escape_text(message))
        toast.set_timeout(2)
        self.overlay.add_toast(toast)

    def refresh(self, force_git=False):
        pane = self.current
        if not pane or self.quitting:
            return
        caption = self.tab.title or pane.caption()
        self.title_label.set_text(caption)
        self.set_title(caption + " — iTerm2")
        self.lookup_action("restart").set_enabled(pane.exited)
        for action in ["balance", "maximize"]:
            self.lookup_action(action).set_enabled(len(self.tab.panes) > 1)
        if self.search.get_visible() and self.search_pane is not pane:
            self.hide_search(False)
        if not self.statusbar.get_visible():
            return
        path = pane.cwd()
        self.path_label.set_text(display_path(path))
        self.path_label.set_tooltip_text(plain(path, 2048))
        self.preset.set_label(pane.profile[:36])
        self.exit_label.remove_css_class("error")
        if pane.command:
            self.exit_label.set_text("…")
        elif pane.status:
            self.exit_label.set_text(f"✕ {pane.status}")
            self.exit_label.add_css_class("error")
        else:
            self.exit_label.set_text("✓" if pane.status == 0 else "")
        self.resize_label()
        if path != self.git_path or force_git:
            if path != self.git_path:
                self.branch.set_text("")
            self.git_path = path
            if self.git_request:
                self.git_request.cancel()
            self.git_request = self.get_application().worker.submit(branch_name, path)
            ref = weakref.ref(self)

            def complete(task):
                owner = ref()
                if owner is not None:
                    GLib.idle_add(owner.show_branch, task)

            self.git_request.add_done_callback(complete)

    def show_branch(self, task):
        if task is self.git_request and not task.cancelled() and not self.quitting:
            text = task.result()
            self.branch.set_text("⎇ " + text if text else "")
        return GLib.SOURCE_REMOVE

    def resize_label(self, *_args):
        if pane := self.current:
            cols, rows = pane.term.get_column_count(), pane.term.get_row_count()
            self.dimensions.set_text(f"{cols} × {rows}")

    def new_tab(self, directory=None, profile=None, argv=None, spec=None):
        old = self.current
        tab = Tab(self)
        if spec:
            tab.restore(spec)
        else:
            directory = directory or (old.cwd() if old else str(Path.home()))
            profile = profile or (old.profile if old else self.settings.default)
            pane = tab.create(directory, profile, argv)
            tab.root.append(pane.box)
        tab.root.controller = tab
        page = self.tabs.append(tab.root)
        self.tabs.set_selected_page(page)
        for pane in tab.panes:
            pane.start()
        tab.focus(tab.current)
        return tab

    def attached(self, _view, page, _index):
        tab = page.get_child().controller
        tab.owner = weakref.ref(self)
        tab.page = page
        self.pages[page] = tab
        self.number_tabs()
        self.selected()

    def detached(self, view, page, _index):
        tab = self.pages.pop(page)
        if tab.closing:
            del tab.root.controller
        self.number_tabs()
        if not view.get_n_pages() and not self.quitting:
            self.quitting = True
            self.destroy()

    def detach_window(self, _view):
        window = Window(self.get_application())
        window.present()
        return window.tabs

    def selected(self, *_args):
        if self.tab and self.current and not self.quitting:
            self.tab.focus(self.current)

    def focus_changed(self, _window, _prop):
        # On Wayland a terminal can become the window’s focus widget before
        # the compositor activates the window and grants keyboard focus.
        widget = self.get_focus()
        if not self.quitting and self.tab and isinstance(widget, Vte.Terminal):
            for pane in self.tab.panes:
                if pane.term is widget and not pane.closed:
                    if self.search.get_visible():
                        self.hide_search(False)
                    self.tab.focus(pane, grab=False)
                    break

    def number_tabs(self, *_args):
        for tab in self.pages.values():
            tab.refresh()

    def tab_context(self, _view, page):
        self.tab_menu_target = page

    def close_prompt(self, panes, scope, callback):
        active = [p for p in panes if not p.exited]
        jobs = [job for pane in active if (job := pane.job())]
        if not jobs and len(active) <= 1:
            callback(True)
            return
        if jobs:
            detail = tr("running").replace("%@", ", ".join(jobs))
        else:
            detail = tr("multi-pane" if scope == "close-tab" else "multi-close")
        confirm(
            self,
            scope,
            detail,
            "close",
            lambda response: callback(response == "close"),
            destructive=True,
        )

    def page_close(self, view, page):
        tab = self.pages[page]

        def finish(approved):
            if self.quitting or page not in self.pages:
                return
            if approved:
                if not tab.transition:
                    self.get_application().undo.append(tab.snapshot())
                tab.dispose()
            else:
                tab.transition = False
            view.close_page_finish(page, approved)

        self.close_prompt(tab.panes, "close-tab", finish)
        return True

    def close_current(self):
        pane = self.current
        tab = self.tab
        if len(tab.panes) == 1:
            self.tabs.close_page(tab.page)
            return

        def finish(approved):
            if approved and not pane.closed:
                self.get_application().undo.append(
                    {"title": "", "root": {"cwd": pane.cwd(), "profile": pane.profile, "active": True}}
                )
                tab.remove(pane)

        self.close_prompt([pane], "close", finish)

    def window_close(self, _window):
        if self.quitting:
            return False
        if dialog := self.get_visible_dialog():
            dialog.close()
            return True

        def finish(approved):
            if approved and not self.quitting:
                self.quitting = True
                self.destroy()

        self.close_prompt(
            [pane for tab in self.pages.values() for pane in tab.panes], "close-window", finish
        )
        return True

    def release(self):
        # AdwTabView emits page-detached even during finalization. Disconnect
        # while Python is still running, before native widget destruction.
        self.quitting = True
        self.disconnect(self.focus_handler)
        for handler in self.tab_handlers:
            self.tabs.disconnect(handler)
        if self.git_request:
            self.git_request.cancel()
        for tab in self.pages.values():
            if not tab.closing:
                tab.dispose()
                del tab.root.controller
        self.pages.clear()
        self.search_pane = None
        self.mru.clear()

    def cycle(self, direction, mru=False):
        if mru:
            if not self.mru:
                self.mru = sorted(self.pages, key=lambda p: -self.pages[p].last_used)
                self.mru_index = 0
            self.mru = [p for p in self.mru if p in self.pages]
            if self.mru:
                self.mru_index = (self.mru_index + direction) % len(self.mru)
                self.tabs.set_selected_page(self.mru[self.mru_index])
        else:
            index = self.tabs.get_page_position(self.tab.page)
            self.tabs.set_selected_page(self.tabs.get_nth_page((index + direction) % len(self.pages)))

    def key_released(self, _keys, key, _code, _state):
        if key in (Gdk.KEY_Control_L, Gdk.KEY_Control_R):
            self.mru.clear()

    def key_pressed(self, _keys, key, _code, mods):
        pane = self.current
        if not pane or self.get_visible_dialog():
            return False
        if self.search.get_visible() and self.get_focus() == self.entry.get_delegate():
            if key == Gdk.KEY_Escape:
                self.hide_search()
                return True
            if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self.search_step(not (mods & SHIFT))
                return True
        if key == Gdk.KEY_F3 and not self.search.get_visible():
            return False
        # Custom terminal bindings must leave text fields and popovers alone.
        extra = self.get_application().split_keys
        action = shortcut(key, mods, extra, terminal=not extra or self.get_focus() == pane.term)
        if isinstance(action, int):
            if action < len(self.pages):
                self.tabs.set_selected_page(self.tabs.get_nth_page(action))
            return True
        if action in ("mru", "mru-back"):
            self.cycle(1 if action == "mru" else -1, mru=True)
            return True
        if action:
            self.activate_action("win." + action, None)
            return True
        return False

    def action(self, _action, _value, key):
        if not self.get_visible_dialog() and self.current:
            self.perform(key)

    def perform(self, key):
        pane, tab = self.current, self.tab
        if self.search.get_visible() and key in ("copy", "paste", "select-all"):
            # Never direct a Find-field paste to the live shell underneath it.
            if key == "select-all":
                self.entry.select_region(0, -1)
            else:
                self.entry.get_delegate().emit(key + "-clipboard")
            return
        if self.tab_menu_target in self.pages:
            tab = self.pages[self.tab_menu_target]
        app = self.get_application()
        if key == "new-tab":
            self.new_tab()
        elif key == "new-window":
            other = Window(app)
            other.new_tab(pane.cwd(), pane.profile)
            other.present()
        elif key == "close":
            self.close_current()
        elif key == "close-tab":
            self.tabs.close_page(tab.page)
        elif key == "undo" and app.undo:
            previous = validated(self.settings, {"tabs": [app.undo.pop()]})
            self.new_tab(spec=previous["tabs"][0])
        elif key == "rename":

            def rename(title):
                if not tab.closing:
                    tab.title = plain(title)
                    tab.refresh()
                    self.refresh()

            entry_dialog(self, key, tab.title, "save", rename)
        elif key in SPLITS:
            self.tab.split(key == "split-right")
        elif key == "maximize":
            self.tab.maximize()
        elif key == "balance":
            if self.tab.zoomed:
                self.tab.maximize()
            balance(self.tab.root.get_first_child())
        elif key in ("prev-pane", "next-pane") or key.startswith("pane-"):
            self.tab.navigate(key)
        elif key in ("prev-tab", "next-tab"):
            self.cycle(1 if key == "next-tab" else -1)
        elif key in ("move-left", "move-right"):
            move = self.tabs.reorder_forward if key == "move-right" else self.tabs.reorder_backward
            move(tab.page)
        elif key == "copy":
            pane.copy()
        elif key == "copy-url" and pane.link:
            pane.term.get_clipboard().set(pane.link)
        elif key == "paste":
            pane.paste()
        elif key == "select-all":
            pane.term.select_all()
        elif key == "clear":
            pane.clear_buffer()
        elif key == "mark":
            pane.save_mark()
            self.toast(tr("mark"))
        elif key in ("jump", "prev-mark", "next-mark"):
            pane.go_mark({"jump": 0, "prev-mark": -1, "next-mark": 1}[key])
        elif key.startswith("zoom-"):
            pane.change_zoom(None, {"zoom-in": 1, "zoom-out": -1, "zoom-normal": 0}[key])
        elif key == "fullscreen":
            self.unfullscreen() if self.is_fullscreen() else self.fullscreen()
        elif key in ("find", "next", "previous"):
            if key == "find" or not self.search.get_visible():
                self.show_search()
            else:
                self.search_step(key == "next")
        elif key == "restart" and pane.exited:
            pane.argv = None
            pane.start()
        elif key == "tmux":
            self.new_tab(argv=["tmux", "new-session", "-c", pane.cwd()])
        elif key in ("quick", "settings", "shortcuts", "save-layout", "restore-layout"):
            dialogs.show(self, key)

    def build_search(self):
        bar = Gtk.Box(spacing=5, visible=False)
        bar.add_css_class("find-bar")
        self.entry = Gtk.SearchEntry(hexpand=True, placeholder_text=tr("find"))
        self.entry.set_search_delay(80)
        watch(self.entry, "search-changed", self.search_changed)
        watch(self.entry, "stop-search", self.hide_search)
        bar.append(self.entry)
        self.case = Gtk.ToggleButton(label="Aa", tooltip_text=tr("match-case"))
        self.regex = Gtk.ToggleButton(label=".*", tooltip_text=tr("regex"))
        for toggle in (self.case, self.regex):
            watch(toggle, "toggled", self.search_changed)
            bar.append(toggle)
        self.result = label("dim-label", max_width_chars=18)
        bar.append(self.result)
        bar.append(button("go-up", "previous", "previous"))
        bar.append(button("go-down", "next", "next"))
        close = button("window-close", "close")
        watch(close, "clicked", self.hide_search)
        bar.append(close)
        return bar

    def show_search(self):
        self.search_pane = self.current
        text = self.current.term.get_text_selected(Vte.Format.TEXT)
        if text and "\n" not in text and len(text) <= 256:
            self.entry.set_text(text)
        self.search.set_visible(True)
        self.entry.grab_focus()
        self.entry.select_region(0, -1)
        self.search_changed()

    def hide_search(self, grab=True):
        if self.search_pane and not self.search_pane.closed:
            self.search_pane.term.search_set_regex(None, 0)
        self.search_pane = None
        self.search.set_visible(False)
        if grab and self.current:
            self.current.term.grab_focus()

    def search_changed(self, *_args):
        if not self.search.get_visible() or not self.current:
            return
        text = self.entry.get_text()
        term = self.current.term
        self.entry.remove_css_class("error")
        self.result.set_text("")
        term.search_set_regex(None, 0)
        if not text:
            return
        if not self.regex.get_active():
            text = GLib.regex_escape_string(text, -1)
        flags = Vte.REGEX_FLAGS_DEFAULT | MULTILINE | (0 if self.case.get_active() else CASELESS)
        try:
            term.search_set_regex(Vte.Regex.new_for_search(text, -1, flags), 0)
        except GLib.Error as exc:
            self.entry.add_css_class("error")
            self.result.set_text(exc.message)
            return
        self.search_step(False)

    def search_step(self, forward):
        term = self.current.term
        if term.search_get_regex():
            ok = term.search_find_next() if forward else term.search_find_previous()
            self.result.set_text("" if ok else tr("no-results"))
