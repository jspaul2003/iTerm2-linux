"""Route terminal shortcuts at capture time, before VTE consumes them."""

import json

from .profiles import write_json
from .ui import Gdk, Gtk

CS = "<Ctrl><Shift>"
CA = "<Ctrl><Alt>"
SS = "<Super><Shift>"
SUPER = "<Super>"
KEYS = {
    "new-tab": (CS + "t", SUPER + "t"),
    "new-window": (CS + "n", SUPER + "n"),
    "close": (CS + "w", SUPER + "w"),
    "close-tab": (CA + "w", SUPER + "<Alt>w"),
    "undo": (CS + "<Alt>t", SS + "t"),
    "rename": (CS + "r", SS + "i"),
    "next-tab": ("<Ctrl>Page_Down", SS + "bracketright"),
    "prev-tab": ("<Ctrl>Page_Up", SS + "bracketleft"),
    "move-right": (CS + "Page_Down",),
    "move-left": (CS + "Page_Up",),
    "split-right": (CS + "d", SUPER + "d"),
    "split-down": (CS + "e", SS + "d"),
    "maximize": (CS + "Return", SS + "Return"),
    "balance": (CS + "b",),
    "next-pane": (CS + "bracketright", SUPER + "bracketright"),
    "prev-pane": (CS + "bracketleft", SUPER + "bracketleft"),
    **{
        f"pane-{d.lower()}": (CA + d, "<Alt><Shift>" + d, SUPER + "<Alt>" + d)
        for d in ("Left", "Right", "Up", "Down")
    },
    "copy": (CS + "c", SUPER + "c", "<Ctrl>Insert"),
    "paste": (CS + "v", SUPER + "v", "<Shift>Insert"),
    "select-all": (CS + "a", SUPER + "a"),
    "find": (CS + "f", SUPER + "f"),
    "next": ("F3", SUPER + "g"),
    "previous": ("<Shift>F3", SS + "g"),
    "clear": (CS + "k", SUPER + "k"),
    "mark": (CS + "m", SUPER + "m"),
    "jump": (CS + "j",),
    "prev-mark": (CS + "Up",),
    "next-mark": (CS + "Down",),
    "zoom-in": ("<Ctrl>plus", "<Ctrl>equal", SUPER + "plus", SUPER + "equal", "<Ctrl>KP_Add"),
    "zoom-out": ("<Ctrl>minus", SUPER + "minus", "<Ctrl>KP_Subtract"),
    "zoom-normal": ("<Ctrl>0", SUPER + "0"),
    "fullscreen": ("F11", "<Ctrl><Super>f"),
    "quick": (CS + "o", SS + "o"),
    "settings": ("<Ctrl>comma", SUPER + "comma", CS + "comma"),
    "shortcuts": (CS + "slash", SUPER + "slash"),
    "save-layout": (CS + "s", SS + "s"),
    "restore-layout": (CS + "l", SS + "r"),
}

BINDINGS = {
    tuple(Gtk.accelerator_parse(accel)[1:]): name for name, accels in KEYS.items() for accel in accels
}
SHIFT = Gdk.ModifierType.SHIFT_MASK
CTRL = Gdk.ModifierType.CONTROL_MASK
ALT = Gdk.ModifierType.ALT_MASK
CMD = Gdk.ModifierType.SUPER_MASK
META = Gdk.ModifierType.META_MASK
SPLITS = ("split-right", "split-down")
# Only the two Linux split accelerators can move between split actions.
# The Mac equivalents and shortcuts for other actions stay reserved.
LINUX_SPLITS = {tuple(Gtk.accelerator_parse(KEYS[action][0])[1:]) for action in SPLITS}
UNSHIFTED = {
    Gdk.KEY_braceleft: Gdk.KEY_bracketleft,
    Gdk.KEY_braceright: Gdk.KEY_bracketright,
    Gdk.KEY_question: Gdk.KEY_slash,
    Gdk.KEY_less: Gdk.KEY_comma,
    Gdk.KEY_ISO_Left_Tab: Gdk.KEY_Tab,
}


def normalized(key, modifiers):
    mods = modifiers & Gtk.accelerator_get_default_mod_mask()
    key = Gdk.keyval_to_lower(key)
    if mods & SHIFT and key == Gdk.KEY_plus:
        mods &= ~SHIFT
    # Some backends expose the Command key as Meta, or Meta + Super.
    # Keep ordinary Ctrl+D (EOF) and Alt+D (delete word) for the shell.
    if key == Gdk.KEY_d and mods & META:
        mods = (mods & ~META) | CMD
    return UNSHIFTED.get(key, key), mods


def shortcut(key, modifiers, extra=None, *, terminal=True):
    key, mods = normalized(key, modifiers)
    if key == Gdk.KEY_Tab and mods in (CTRL, CTRL | SHIFT):
        return "mru" if mods == CTRL else "mru-back"
    if mods in (ALT, CMD) and Gdk.KEY_1 <= key <= Gdk.KEY_9:
        return key - Gdk.KEY_1
    combo = (key, mods)
    if extra and (terminal or combo in LINUX_SPLITS) and combo in extra:
        return extra[combo]
    return BINDINGS.get(combo)


def split_owner(combo, extra):
    """The recorder may move a Linux default, but never steal a saved shortcut."""
    if combo in LINUX_SPLITS:
        return extra.get(combo)
    return shortcut(*combo, extra)


def split_accels(action, extra=None, *, terminal=True):
    """List active shortcuts, keeping shell overrides out of GTK text fields."""
    if not extra:
        return KEYS[action]
    custom = [
        Gtk.accelerator_name(*combo)
        for combo, name in extra.items()
        if name == action and (terminal or combo in LINUX_SPLITS)
    ]
    return custom + [
        accel for accel in KEYS[action] if tuple(Gtk.accelerator_parse(accel)[1:]) not in extra
    ]


def split_candidate(key, mods):
    # A misplaced click must never turn ordinary typing into a pane split.
    return Gdk.KEY_a <= key <= Gdk.KEY_z and bool(mods & (CTRL | ALT | META | CMD))


def load_splits(settings):
    path = settings.base / "split-shortcuts.json"
    try:
        saved = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict) or not saved.keys() <= set(SPLITS):
        raise ValueError(path)
    result = {}
    for action, accel in saved.items():
        if (
            not isinstance(accel, str)
            or len(accel) > 96
            or not accel.isascii()
            or not accel.isprintable()
        ):
            raise ValueError(path)
        ok, key, mods = Gtk.accelerator_parse(accel)
        combo = normalized(key, mods)
        if not ok or not split_candidate(*combo) or split_owner(combo, result):
            raise ValueError(path)
        result[combo] = action
    return result


def save_split(settings, action, combo):
    # The standalone recorder can coexist with other windows. Read before
    # writing and keep this independent of profile and appearance changes.
    current = load_splits(settings)
    if action not in SPLITS:
        raise ValueError(action)
    saved = {key: name for key, name in current.items() if name != action}
    if combo:
        combo = normalized(*combo)
        other = split_owner(combo, saved)
        if not split_candidate(*combo) or (other and other != action):
            raise ValueError(Gtk.accelerator_get_label(*combo))
        if BINDINGS.get(combo) != action:
            saved[combo] = action
    if saved != current:
        write_json(
            settings.base / "split-shortcuts.json",
            {name: Gtk.accelerator_name(*key) for key, name in saved.items()},
        )
    return saved
