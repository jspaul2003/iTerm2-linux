"""Shared GTK bindings and controls."""

import json
import weakref

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Vte", "3.91")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, Vte

from . import data

# Gtk 4 and Vte 3.91 introspection namespaces span many incompatible releases.
for api, member in (
    (Adw, "ShortcutLabel"),
    (Adw, "PreferencesDialog"),
    (Gtk, "FileDialog"),
    (Gtk.ListBox, "remove_all"),
    (Gtk.CssProvider, "load_from_string"),
    (Vte, "install_termprop"),
    (Vte, "TERMPROP_SHELL_POSTEXEC"),
    (Vte.Terminal, "get_termprop_uint"),
    (Vte.Terminal, "set_context_menu_model"),
):
    if not hasattr(api, member):
        raise ImportError(f"Missing {api.__name__}.{member}")


def strings():
    catalog = json.loads(data("strings.json"))
    result = catalog["en"].copy()
    for lang in reversed(GLib.get_language_names()):
        tag = lang.split(".")[0].split("@")[0].replace("_", "-")
        result.update(catalog.get(tag.split("-")[0], {}))
        result.update(catalog.get(tag, {}))
    return result


tr = strings().__getitem__


def watch(widget, signal, method, *args):
    """An owning controller must not be retained by its own widget tree."""
    ref = weakref.WeakMethod(method)

    def dispatch(*params):
        callback = ref()
        if callback:
            return callback(*params, *args)

    return widget.connect(signal, dispatch)


def scoped_signals(sheet):
    """Disconnect controllers that capture sibling widgets when their sheet closes."""
    connections = []

    def attach(source, signal, callback, *args):
        connections.append((source, source.connect(signal, callback, *args)))

    def release(_sheet):
        for source, identifier in connections:
            source.disconnect(identifier)
        connections.clear()

    sheet.connect("closed", release)
    return attach


def button(icon, title, action=None):
    widget = Gtk.Button.new_from_icon_name(icon + "-symbolic")
    widget.set_tooltip_text(tr(title))
    widget.add_css_class("flat")
    widget.set_focus_on_click(False)
    if action:
        widget.set_action_name("win." + action)
    return widget


def menu(*groups):
    model = Gio.Menu()
    for group in groups:
        section = Gio.Menu()
        for key in group:
            section.append(tr(key), "win." + key)
        model.append_section(None, section)
    return model


def label(css=None, **kwargs):
    widget = Gtk.Label(single_line_mode=True, ellipsize=Pango.EllipsizeMode.END, **kwargs)
    if css:
        widget.add_css_class(css)
    return widget


def alert(window, title, detail):
    dialog = Adw.AlertDialog.new(tr(title), str(detail))
    dialog.add_response("ok", tr("ok"))
    dialog.present(window)


def confirm(window, heading, detail, action, callback, *, destructive=False, extra=None):
    dialog = Adw.AlertDialog.new(tr(heading), detail)
    dialog.add_response("cancel", tr("cancel"))
    if extra:
        dialog.add_response(extra, tr(extra))
    dialog.add_response(action, tr(action))
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.set_response_appearance(
        action, Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED
    )
    dialog.connect("response", lambda _dialog, answer: callback(answer))
    dialog.present(window)
    return dialog


def dialog(window, title, child, width=460, height=500):
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar())
    view.set_content(child)
    box = Adw.Dialog(title=tr(title), content_width=width, content_height=height)
    box.set_child(view)
    box.present(window)
    return box


def entry_dialog(window, title, value, accept, callback):
    entry = Gtk.Entry(text=value, max_length=128, activates_default=True)
    box = Adw.AlertDialog.new(tr(title), None)
    box.set_extra_child(entry)
    box.add_response("cancel", tr("cancel"))
    box.add_response(accept, tr(accept))
    box.set_close_response("cancel")
    box.set_default_response(accept)
    box.set_response_appearance(accept, Adw.ResponseAppearance.SUGGESTED)
    box.connect("response", lambda _d, r: callback(entry.get_text().strip()) if r == accept else None)
    box.present(window)
    entry.grab_focus()


def color(hex_code):
    result = Gdk.RGBA()
    if not result.parse(hex_code):
        raise ValueError(hex_code)
    return result


# VTE accepts PCRE2 flags; VTE_REGEX_FLAGS_DEFAULT does not include multiline.
MULTILINE = 0x400
CASELESS = 0x8
