"""Resizing, navigating and saving the split tree in one iTerm2 tab."""

import itertools
import weakref

from .session import Pane, display_path
from .ui import GLib, Gtk

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL
ORDER = itertools.count(1)


def children(split):
    return split.get_start_child(), split.get_end_child()


def slots(parent, child):
    """Setter for the slot occupied by child, retaining its side across reparenting."""
    if isinstance(parent, Gtk.Paned):
        return parent.set_start_child if parent.get_start_child() == child else parent.set_end_child

    def replace(new):
        if parent.get_first_child() is not None:
            parent.remove(parent.get_first_child())
        if new is not None:
            parent.append(new)

    return replace


def divider(horizontal, first, second, ratio=0.5):
    split = Gtk.Paned(
        orientation=H if horizontal else V,
        resize_start_child=True,
        resize_end_child=True,
        shrink_start_child=False,
        shrink_end_child=False,
    )
    split.set_start_child(first)
    split.set_end_child(second)

    def allocate(widget, _clock):
        size = widget.get_width() if horizontal else widget.get_height()
        if size <= 1:
            return GLib.SOURCE_CONTINUE
        widget.set_position(round((size - 1) * ratio))
        return GLib.SOURCE_REMOVE

    split.add_tick_callback(allocate)
    return split


def set_zoom(widget, target):
    if not isinstance(widget, Gtk.Paned):
        return
    for item in children(widget):
        show = not target or target == item or target.is_ancestor(item)
        item.set_visible(show)
        if show:
            set_zoom(item, target)


def balance(widget):
    # iTerm2's multi-child splits map to a chain of binary Gtk.Paneds.
    # Count runs on the same axis so three columns become thirds, not 1/2, 1/4, 1/4.
    lengths = {}

    def count(node, axis, depth=0):
        if not isinstance(node, Gtk.Paned):
            return 1, depth
        direction = node.get_orientation()
        a, b = children(node)
        left, left_depth = count(a, direction, depth + 1)
        right, right_depth = count(b, direction, depth + 1)
        lengths[node] = left / (left + right)
        return (left + right if direction == axis else 1), max(left_depth, right_depth)

    if not isinstance(widget, Gtk.Paned):
        return
    _, rounds = count(widget, widget.get_orientation())

    def layout(_root, _clock):
        nonlocal rounds
        # Allow a frame per level for GTK to allocate each resized child.
        for node, ratio in lengths.items():
            size = node.get_width() if node.get_orientation() == H else node.get_height()
            node.set_position(round(max(0, size - 1) * ratio))
        rounds -= 1
        return rounds > 0

    widget.add_tick_callback(layout)


def neighbor(bounds, current, direction):
    """Prefer the most recent pane sharing an edge. Wrap at the window boundary."""
    axis = 0 if direction in ("left", "right") else 1
    sign = 1 if direction in ("right", "down") else -1
    start = bounds[current]

    def near(rect):
        return sign * rect[axis if sign > 0 else axis + 2]

    def far(rect):
        return sign * rect[axis + 2 if sign > 0 else axis]

    cross = 1 - axis
    candidates = []
    for pane, rect in bounds.items():
        if pane == current:
            continue
        if min(rect[cross + 2], start[cross + 2]) <= max(rect[cross], start[cross]):
            continue
        distance = near(rect) - far(start)
        candidates.append(((distance < 0, near(rect), -pane.active_order), pane))
    return min(candidates, key=lambda e: e[0])[1] if candidates else current


class Tab:
    def __init__(self, window):
        self.owner = weakref.ref(window)
        self.root = Gtk.Box(hexpand=True, vexpand=True)
        self.page = None
        self.panes = []
        self.current = None
        self.zoomed = False
        self.title = ""
        self.transition = False
        self.closing = False
        self.last_used = 0

    @property
    def window(self):
        return self.owner()

    def create(self, cwd, profile, argv=None):
        pane = Pane(self, cwd, profile, argv)
        self.panes.append(pane)
        self.current = pane
        return pane

    def split(self, horizontal):
        if self.zoomed:
            self.maximize()
        self.transition = True
        self.window.set_focus(None)
        old = self.current
        new = self.create(old.cwd(), old.profile)
        new.zoom = old.zoom
        new.term.set_font_scale(new.zoom)
        setter = slots(old.box.get_parent(), old.box)
        setter(None)
        setter(divider(horizontal, old.box, new.box))
        self.transition = False
        new.start()
        self.focus(new)

    def remove(self, pane):
        if pane not in self.panes or self.closing:
            return
        self.transition = True
        if len(self.panes) == 1:
            self.window.tabs.close_page(self.page)
            return
        if self.zoomed:
            set_zoom(self.root.get_first_child(), None)
            self.zoomed = False
        split = pane.box.get_parent()
        first, second = children(split)
        sibling = second if first == pane.box else first
        setter = slots(split.get_parent(), split)
        if self.current == pane:
            self.current = max(
                (p for p in self.panes if p.box == sibling or p.box.is_ancestor(sibling)),
                key=lambda p: p.active_order,
            )
        searching = self.window.search_pane is self.current
        if self.window.tab == self and not searching:
            self.window.set_focus(None)
        self.panes.remove(pane)
        pane.dispose()
        split.set_start_child(None)
        split.set_end_child(None)
        setter(None)
        setter(sibling)
        self.transition = False
        self.refresh()
        if self.window.tab == self:
            self.focus(self.current, grab=not searching)

    def dispose(self):
        self.closing = True
        if self.window.tab == self:
            self.window.set_focus(None)
        for pane in self.panes:
            pane.dispose()
        self.panes.clear()
        self.current = None

    def focus(self, pane, grab=True):
        if self.transition or self.closing or pane.closed:
            return
        window = self.window
        if not grab and window.tab != self:
            return
        if window.tab != self:
            window.tabs.set_selected_page(self.page)
        if self.current != pane:
            self.current = pane
            if self.zoomed:
                set_zoom(self.root.get_first_child(), pane.box)
        self.last_used = pane.active_order = next(ORDER)
        if grab and not window.get_visible_dialog():
            pane.term.grab_focus()
        self.page.set_needs_attention(False)
        self.refresh()
        window.refresh()

    def refresh(self):
        if not self.page or self.closing:
            return
        index = self.window.tabs.get_page_position(self.page)
        text = self.title or self.current.caption()
        self.page.set_title(f"{index + 1}   {text}")
        self.page.set_tooltip(GLib.markup_escape_text(display_path(self.current.directory)))
        for pane in self.panes:
            pane.header.set_visible(len(self.panes) > 1 and self.window.settings.flags["titles"])
            pane.heading.set_text(pane.caption())
            pane.box.remove_css_class("active")
            pane.box.remove_css_class("inactive-pane")
            if self.current == pane:
                pane.box.add_css_class("active")
            elif self.window.settings.flags["dim"]:
                pane.box.add_css_class("inactive-pane")

    def maximize(self):
        if len(self.panes) > 1:
            if not self.zoomed:
                self.saved_bounds = self.bounds()
            self.zoomed = not self.zoomed
            self.transition = True
            set_zoom(self.root.get_first_child(), self.current.box if self.zoomed else None)
            self.transition = False
            self.focus(self.current)

    def bounds(self):
        bounds = {}
        for pane in self.panes:
            ok, rect = pane.box.compute_bounds(self.root)
            if ok:
                x, y = rect.get_x(), rect.get_y()
                bounds[pane] = (x, y, x + rect.get_width(), y + rect.get_height())
        return bounds

    def navigate(self, key):
        if len(self.panes) < 2:
            return
        bounds = self.saved_bounds if self.zoomed else self.bounds()
        if self.current not in bounds:
            return
        if key.startswith("pane-"):
            self.focus(neighbor(bounds, self.current, key[5:]))
        else:
            horizontal = self.root.get_first_child().get_orientation() == H
            order = sorted(bounds, key=lambda p: bounds[p][:2] if horizontal else bounds[p][1::-1])
            i = order.index(self.current) + (1 if key == "next-pane" else -1)
            self.focus(order[i % len(order)])

    def snapshot(self):
        by_box = {p.box: p for p in self.panes}

        def node(widget):
            if widget in by_box:
                pane = by_box[widget]
                return {"profile": pane.profile, "cwd": pane.cwd(), "active": pane == self.current}
            horizontal = widget.get_orientation() == H
            length = widget.get_width() if horizontal else widget.get_height()
            ratio = widget.get_position() / length if length > 0 else 0.5
            return {
                "vertical": horizontal,
                "children": [node(item) for item in children(widget)],
                "ratio": max(0.05, min(0.95, ratio)),
            }

        return {"title": self.title, "root": node(self.root.get_first_child())}

    def restore(self, spec):
        selected = []

        def node(item):
            if "children" in item:
                first, second = item["children"]
                return divider(item["vertical"], node(first), node(second), item["ratio"])
            pane = self.create(item["cwd"], item["profile"])
            if item["active"]:
                selected.append(pane)
            return pane.box

        self.title = spec["title"]
        self.root.append(node(spec["root"]))
        if selected:
            self.current = selected[0]
