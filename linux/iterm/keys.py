"""Route terminal shortcuts at capture time, before VTE consumes them."""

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
UNSHIFTED = {
    Gdk.KEY_braceleft: Gdk.KEY_bracketleft,
    Gdk.KEY_braceright: Gdk.KEY_bracketright,
    Gdk.KEY_question: Gdk.KEY_slash,
    Gdk.KEY_less: Gdk.KEY_comma,
    Gdk.KEY_ISO_Left_Tab: Gdk.KEY_Tab,
}


def shortcut(key, modifiers):
    mods = modifiers & Gtk.accelerator_get_default_mod_mask()
    key = Gdk.keyval_to_lower(key)
    if mods & SHIFT and key == Gdk.KEY_plus:
        mods &= ~SHIFT
    key = UNSHIFTED.get(key, key)
    if key == Gdk.KEY_Tab and mods in (CTRL, CTRL | SHIFT):
        return "mru" if mods == CTRL else "mru-back"
    if mods in (ALT, CMD) and Gdk.KEY_1 <= key <= Gdk.KEY_9:
        return key - Gdk.KEY_1
    return BINDINGS.get((key, mods))
