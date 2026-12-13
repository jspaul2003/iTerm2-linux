"""Native GTK 4 and libadwaita sheets for the terminal window."""

from functools import partial
from pathlib import Path

from . import arrangements
from .keys import ALT, CTRL, KEYS, SPLITS, load_splits, normalized, save_split, shortcut, split_candidate
from .profiles import plain
from .quick import score, tmux_sessions
from .session import display_path, process_name
from .ui import (
    Adw,
    Gdk,
    Gio,
    GLib,
    Gtk,
    Pango,
    alert,
    button,
    confirm,
    dialog,
    entry_dialog,
    label,
    scoped_signals,
    tr,
)


def show(window, key):
    try:
        {
            "quick": open_quickly,
            "settings": settings,
            "shortcuts": shortcuts,
            "save-layout": save_layout,
            "restore-layout": restore_layout,
        }[key](window)
    except (OSError, ValueError, RecursionError) as exc:
        alert(window, "error", exc)


def settings(window):
    # There is one shared default profile. Do not leave multiple stale editors.
    for other in window.get_application().get_windows():
        if isinstance(other.get_visible_dialog(), Adw.PreferencesDialog):
            other.present()
            return
    prefs = window.settings
    sheet = Adw.PreferencesDialog(title=tr("settings"), content_width=560, content_height=680)
    page = Adw.PreferencesPage(title=tr("appearance"))
    sheet.add(page)
    group = Adw.PreferencesGroup(title=tr("profiles"))
    page.add(group)
    names = Gtk.StringList.new(prefs.names)
    choose = Adw.ComboRow(
        title=tr("default"), model=names, selected=prefs.names.index(prefs.default), use_markup=False
    )
    group.add(choose)
    tools = Gtk.Box(spacing=6)
    group.set_header_suffix(tools)
    remove = button("user-trash", "remove")
    tools.append(remove)
    load = Gtk.Button(label=tr("import"), tooltip_text=".itermcolors  ·  .json  ·  .plist")
    load.add_css_class("flat")
    tools.append(load)
    font = Gtk.FontDialogButton.new(Gtk.FontDialog(title=tr("font")))
    font.set_level(Gtk.FontLevel.FONT)
    font.set_valign(Gtk.Align.CENTER)
    row = Adw.ActionRow(title=tr("font"))
    row.add_suffix(font)
    row.set_activatable_widget(font)
    group.add(row)
    cursor = Adw.ComboRow(title=tr("cursor"), model=Gtk.StringList.new(["▁", "▏", "█"]))
    group.add(cursor)
    blink = Adw.SwitchRow(title=tr("blink"))
    group.add(blink)
    lines = Adw.SpinRow.new_with_range(0, 1000000, 1000)
    lines.set_title(tr("scrollback"))
    group.add(lines)
    updating = False

    def populate():
        nonlocal updating
        updating = True
        profile = prefs.profile()
        font.set_font_desc(Pango.FontDescription.from_string(profile.font))
        cursor.set_selected(profile.cursor)
        blink.set_active(profile.blink)
        lines.set_value(profile.lines)
        remove.set_sensitive(profile.name in prefs.custom)
        updating = False

    def save():
        try:
            prefs.save()
        except OSError as exc:
            alert(window, "save-failed", exc)
        window.get_application().update()

    def edit(_widget, _prop):
        if not updating:
            prefs.overrides[prefs.default] = {
                "font": font.get_font_desc().to_string(),
                "cursor": cursor.get_selected(),
                "blink": blink.get_active(),
                "lines": int(lines.get_value()),
            }
            save()

    def set_profile(name):
        prefs.default = name
        if window.current:
            window.current.profile = name
        populate()
        save()

    def select(_widget, _prop):
        if not updating and choose.get_selected_item():
            set_profile(choose.get_selected_item().get_string())

    def reload(name):
        nonlocal updating
        updating = True
        names.splice(0, names.get_n_items(), prefs.names)
        choose.set_selected(prefs.names.index(name))
        updating = False
        set_profile(name)

    def imported(chooser, result):
        try:
            selected = chooser.open_finish(result)
            if selected and selected.get_path():
                new = prefs.import_file(Path(selected.get_path()))
                reload(new[0])
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                alert(window, "invalid-profile", exc.message)
        except (ValueError, OSError) as exc:
            alert(window, "invalid-profile", exc)

    def pick(_button):
        chooser = Gtk.FileDialog(title=tr("import"))
        formats = Gio.ListStore.new(Gtk.FileFilter)
        types = Gtk.FileFilter()
        types.set_name("iTerm2  ·  .itermcolors  ·  .json  ·  .plist")
        for suffix in ("itermcolors", "json", "plist"):
            types.add_suffix(suffix)
        formats.append(types)
        chooser.set_filters(formats)
        chooser.open(window, None, imported)

    def delete(_button):
        name = prefs.default

        def approved(response):
            if response == "remove" and name in prefs.custom:
                del prefs.custom[name]
                prefs.overrides.pop(name, None)
                reload("Regular")

        confirm(
            window,
            "remove",
            tr("delete-profile").replace("%@", name),
            "remove",
            approved,
            destructive=True,
        )

    populate()
    bind = scoped_signals(sheet)
    bind(load, "clicked", pick)
    bind(remove, "clicked", delete)
    bind(choose, "notify::selected", select)
    for widget, prop in [(font, "font-desc"), (cursor, "selected"), (blink, "active"), (lines, "value")]:
        bind(widget, "notify::" + prop, edit)
    general = Adw.PreferencesGroup(title=tr("general"))
    page.add(general)

    def toggle(row, _prop, key):
        prefs.flags[key] = row.get_active()
        save()

    for key, text in [
        ("light", "light"),
        ("copy", "copy-select"),
        ("dim", "dim"),
        ("follow", "follow"),
        ("titles", "pane-titles"),
        ("tabs", "tab-bar"),
        ("status", "status"),
        ("login", "login"),
    ]:
        switch = Adw.SwitchRow(title=tr(text), active=prefs.flags[key])
        bind(switch, "notify::active", toggle, key)
        general.add(switch)
    sheet.present(window)


def split_labels(action, extra=None):
    labels = [Gtk.accelerator_get_label(*Gtk.accelerator_parse(a)[1:]) for a in KEYS[action]]
    if extra:
        labels.extend(
            Gtk.accelerator_get_label(*combo) for combo, name in extra.items() if name == action
        )
    return "   /   ".join(labels)


def edit_split(window, action, refresh=None):
    app = window.get_application()
    try:
        app.split_keys = load_splits(window.settings)
    except (OSError, ValueError, RecursionError) as exc:
        alert(window, "error", exc)
        return

    sheet = Adw.AlertDialog.new(tr(action), tr("recording") + "…")
    sheet.add_response("cancel", tr("cancel"))
    sheet.set_close_response("cancel")
    if action in app.split_keys.values():
        sheet.add_response("reset", tr("reset-shortcut"))
    sheet.add_response("save", tr("save"))
    sheet.set_response_enabled("save", False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    received = Adw.ShortcutLabel(halign=Gtk.Align.CENTER, visible=False)
    box.append(received)
    box.append(
        Gtk.Label(
            label=tr("defaults") + "  ·  " + split_labels(action),
            wrap=True,
            justify=Gtk.Justification.CENTER,
            css_classes=["dim-label"],
        )
    )
    sheet.set_extra_child(box)
    pending = None

    def record(_controller, key, _code, state):
        nonlocal pending
        if key in (
            Gdk.KEY_Tab,
            Gdk.KEY_ISO_Left_Tab,
            Gdk.KEY_Escape,
            Gdk.KEY_Return,
            Gdk.KEY_KP_Enter,
            Gdk.KEY_space,
        ) or not Gdk.keyval_to_unicode(key):
            return False
        # Show the actual modifier, even if it maps to a built-in alias.
        raw = (Gdk.keyval_to_lower(key), state & Gtk.accelerator_get_default_mod_mask())
        received.set_accelerator(Gtk.accelerator_name(*raw))
        received.set_visible(True)
        combo = normalized(*raw)
        pending = None
        details = tr("no-shortcut")
        if split_candidate(*combo):
            other = shortcut(*combo, app.split_keys)
            if other and other != action:
                details = "⚠  " + tr(other)
            else:
                pending = combo
                details = tr("confirm-shortcut")
                if combo[1] in (CTRL, ALT):
                    name = Gtk.accelerator_get_label(*raw)
                    if combo == (Gdk.KEY_d, CTRL):
                        name += " (EOF)"
                    details = tr("common-shortcut").replace("%@", name)
        sheet.set_body(details)
        sheet.set_response_enabled("save", pending is not None)
        sheet.set_response_appearance(
            "save",
            Adw.ResponseAppearance.SUGGESTED
            if pending and combo[1] not in (CTRL, ALT)
            else Adw.ResponseAppearance.DEFAULT,
        )
        return True

    def finish(_sheet, answer):
        if answer != "reset" and (answer != "save" or pending is None):
            return
        try:
            app.split_keys = save_split(window.settings, action, None if answer == "reset" else pending)
        except (OSError, ValueError, RecursionError) as exc:
            alert(window, "save-failed", exc)
            return
        if refresh:
            refresh()
        else:
            window.toast("✓  " + tr(action))

    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    scoped_signals(sheet)(keys, "key-pressed", record)
    sheet.add_controller(keys)
    sheet.connect("response", finish)
    sheet.present(window)


def shortcuts(window):
    table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    table.add_css_class("quick")
    splits = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_bottom=8)
    splits.add_css_class("boxed-list")
    table.append(splits)
    rows = {}

    def refresh():
        for action, row in rows.items():
            row.set_subtitle(split_labels(action, window.get_application().split_keys))

    def edit(_row, action):
        edit_split(window, action, refresh)

    for key in SPLITS:
        row = Adw.ActionRow(title=tr(key), activatable=True, use_markup=False)
        row.add_suffix(Gtk.Image(icon_name="document-edit-symbolic", tooltip_text=tr("change-shortcut")))
        splits.append(row)
        rows[key] = row
    refresh()
    for key, combos in KEYS.items():
        if key in SPLITS:
            continue
        row = Gtk.Box(spacing=12)
        row.add_css_class("shortcut-row")
        row.append(label(label=tr(key), hexpand=True, xalign=0))
        for combo in [combos[0], *[c for c in combos[1:] if "<Super>" in c][:1]]:
            row.append(Adw.ShortcutLabel.new(combo))
        table.append(row)
    for title, text in [(tr("tabs"), "Alt + 1 … 9"), (tr("tabs"), "Ctrl + Tab  /  Ctrl + Shift + Tab")]:
        row = Gtk.Box(spacing=12)
        row.add_css_class("shortcut-row")
        row.append(label(label=title, hexpand=True, xalign=0))
        row.append(label(label=text))
        table.append(row)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.set_child(table)
    sheet = dialog(window, "shortcuts", scroll, 570, 625)
    bind = scoped_signals(sheet)
    for key, row in rows.items():
        bind(row, "activated", edit, key)


def save_layout(window):
    def write(name):
        if not name:
            return
        try:
            saved = arrangements.load(window.settings)
            layout = arrangements.snapshot(window)
            arrangements.validated(window.settings, layout)
        except (OSError, ValueError, RecursionError) as exc:
            alert(window, "save-failed", exc)
            return

        def persist(answer):
            if answer == "save":
                saved[name] = layout
                try:
                    arrangements.store(window.settings, saved)
                    window.toast("✓  " + name)
                except OSError as exc:
                    alert(window, "save-failed", exc)

        if name in saved:
            confirm(window, "replace", name, "save", persist)
        else:
            persist("save")

    entry_dialog(window, "save-layout", window.tab.title, "save", write)


def restore(window, name):
    try:
        saved = arrangements.load(window.settings)
        layout = arrangements.validated(window.settings, saved.get(name))
    except (ValueError, OSError, RecursionError) as exc:
        alert(window, "error", exc)
        return
    tabs = [window.new_tab(spec=spec) for spec in layout["tabs"]]
    active = tabs[layout["selected"]]
    active.focus(active.current)


def restore_layout(window):
    saved = arrangements.load(window.settings)
    if not saved:
        alert(window, "restore-layout", tr("no-arrangements"))
        return
    group = Adw.PreferencesGroup()
    page = Adw.PreferencesPage()
    page.add(group)
    sheet = dialog(window, "restore-layout", page, height=360)

    def open_item(_row, name):
        sheet.close()
        restore(window, name)

    def delete(_button, row, name):
        def finish(answer):
            if answer != "remove":
                return
            try:
                remaining = arrangements.load(window.settings)
                remaining.pop(name, None)
                arrangements.store(window.settings, remaining)
                group.remove(row)
                if not remaining:
                    sheet.close()
            except (OSError, ValueError, RecursionError) as exc:
                alert(window, "error", exc)

        confirm(window, "remove", name, "remove", finish, destructive=True)

    bind = scoped_signals(sheet)
    for name in sorted(saved):
        row = Adw.ActionRow(title=plain(name), use_markup=False, activatable=True)
        bind(row, "activated", open_item, name)
        trash = button("user-trash", "remove")
        trash.set_valign(Gtk.Align.CENTER)
        bind(trash, "clicked", delete, row, name)
        row.add_suffix(trash)
        group.add(row)


def open_quickly(window):
    entries = []
    app = window.get_application()

    def focus(tab, pane):
        if not pane.closed:
            tab.window.present()
            tab.focus(pane)

    for other in app.get_windows():
        for tab in sorted(other.pages.values(), key=lambda t: -t.last_used):
            for pane in sorted(tab.panes, key=lambda p: -p.active_order):
                process = process_name(pane.foreground())
                title = tab.title or pane.caption()
                detail = "  ·  ".join(filter(None, [process, display_path(pane.cwd()), pane.profile]))
                entries.append((title, detail, "utilities-terminal", partial(focus, tab, pane)))
    for key in (
        "new-tab",
        "new-window",
        "split-right",
        "split-down",
        "find",
        "maximize",
        "tmux",
        "save-layout",
        "restore-layout",
        "settings",
        "shortcuts",
        "rename",
        "balance",
    ):
        if window.lookup_action(key).get_enabled():
            accel = (
                Gtk.accelerator_get_label(*Gtk.accelerator_parse(KEYS[key][0])[1:])
                if key in KEYS
                else ""
            )
            entries.append((tr(key), accel, "go-next", partial(window.perform, key)))
    for name in window.settings.names:
        entries.append(
            (
                name,
                tr("new-tab") + "  ·  " + tr("profile"),
                "tab-new",
                partial(window.new_tab, profile=name),
            )
        )
    for name in arrangements.load(window.settings):
        entries.append((plain(name), tr("restore-layout"), "view-grid", partial(restore, window, name)))
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.add_css_class("quick")
    entry = Gtk.SearchEntry(placeholder_text=tr("quick"))
    box.append(entry)
    scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    box.append(scroll)
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=True)
    rows.set_placeholder(label("dim-label", label=tr("no-results")))
    scroll.set_child(rows)
    sheet = dialog(window, "quick", box, 560, 420)

    def update(*_args, keep=False):
        query = entry.get_text().strip()[:128]
        selected = rows.get_selected_row()
        previous = selected.callback if keep and selected else None
        target = None
        rows.remove_all()
        ranked = [(max(score(query, item[0]), score(query, item[1]) * 0.8), item) for item in entries]
        ranked.sort(key=lambda item: -item[0])
        for points, (title, detail, icon, callback) in ranked[:80]:
            if not points:
                break
            row = Gtk.ListBoxRow()
            row.callback = callback
            if callback is previous:
                target = row
            content = Gtk.Box(spacing=12)
            content.append(Gtk.Image.new_from_icon_name(icon + "-symbolic"))
            content.append(label(label=title, hexpand=True, xalign=0))
            content.append(label("secondary", label=detail, xalign=1, max_width_chars=28))
            row.set_child(content)
            rows.append(row)
        rows.select_row(target or rows.get_row_at_index(0))
        if not target:
            scroll.get_vadjustment().set_value(0)

    def choose(_widget, row=None):
        row = row or rows.get_selected_row()
        if row:
            callback = row.callback
            sheet.connect("closed", lambda *_: callback() if not window.quitting else None)
            sheet.close()

    def keypress(_controller, key, _code, _mods):
        if key not in (Gdk.KEY_Up, Gdk.KEY_Down):
            return False
        row = rows.get_selected_row()
        if row:
            next_row = rows.get_row_at_index(row.get_index() + (1 if key == Gdk.KEY_Down else -1))
            if next_row:
                rows.select_row(next_row)
                rect = next_row.get_allocation()
                scroll.get_vadjustment().clamp_page(rect.y, rect.y + rect.height)
        return True

    def add_tmux(task):
        if sheet.get_parent() and not window.quitting:
            sessions = task.result()
            for identifier, name in sessions:
                entries.append(
                    (
                        name,
                        "tmux  ·  " + identifier,
                        "utilities-terminal",
                        partial(window.new_tab, argv=["tmux", "attach-session", "-t", identifier]),
                    )
                )
            if sessions:
                update(keep=True)

    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    bind = scoped_signals(sheet)
    bind(keys, "key-pressed", keypress)
    entry.add_controller(keys)
    # Return can arrive in the same main-loop turn as the last letter.
    bind(entry, "changed", update)
    bind(entry, "stop-search", lambda *_: sheet.close())
    bind(entry, "activate", choose)
    bind(rows, "row-activated", choose)
    update()
    entry.grab_focus()
    app.worker.submit(tmux_sessions).add_done_callback(lambda task: GLib.idle_add(add_tmux, task))
