"""Load upstream iTerm2 color dictionaries and appearance-only profile exports."""

import json
import os
import plistlib
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import data
from .color import Color

PRESETS = plistlib.loads(data("ColorPresets.plist"))
BOOKMARK = plistlib.loads(data("DefaultBookmark.plist"))
COLORS = (
    "Foreground",
    "Background",
    "Cursor",
    "Cursor Text",
    "Selection",
    "Selected Text",
    "Bold",
    *(f"Ansi {i}" for i in range(16)),
)
FLAGS = {
    "copy": True,
    "dim": True,
    "status": True,
    "tabs": False,
    "light": False,
    "login": False,
    "follow": False,
    "titles": True,
}
DEFAULT_FONT = "Monospace " + BOOKMARK["Normal Font"].split()[-1]


def plain(value, limit=128):
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:limit]


def number(value, default, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        return default
    return int(value)


def rgb(mapping):
    color = Color()
    color.from_dict(mapping)
    # VTE takes sRGB. Approximate Display P3 exports with their RGB components.
    return color.hex.removeprefix("p3")


def palette(source, light, separate=True):
    suffix = (" (Light)" if light else " (Dark)") if separate else ""
    result = {}
    for name in COLORS:
        key = name + " Color"
        mapping = source.get(key + suffix, source.get(key))
        if mapping is not None:
            if not isinstance(mapping, dict):
                raise ValueError(key)
            try:
                result[name] = rgb(mapping)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError(key) from exc
    return result


def font_name(value):
    # Mac profiles store a PostScript name followed by a point size.
    name, space, size = plain(value).rpartition(" ")
    if not space or not re.fullmatch(r"\d+(?:\.\d+)?", size) or not 5 <= float(size) <= 72:
        return DEFAULT_FONT
    name = name.removesuffix("-Regular")
    if name in ("Monaco", "Menlo", "SFMono", "Courier", ""):
        name = "Monospace"
    return f"{name} {size}"


def imported_profiles(path):
    """Never retain commands, shell bindings, initial text, environment or triggers."""
    if not path.is_file():
        raise ValueError(path.name)
    with path.open("rb") as stream:
        payload = stream.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise ValueError("16 MiB")
    try:
        if payload.lstrip()[:1] in (b"{", b"["):
            root = json.loads(payload)
        else:
            root = plistlib.loads(payload)
    except (
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
        ExpatError,
        LookupError,
        AttributeError,
        plistlib.InvalidFileException,
    ) as exc:
        raise ValueError(path.name) from exc
    if isinstance(root, dict):
        entries = root.get("Profiles", root.get("New Bookmarks", [root]))
    else:
        entries = root
    if not isinstance(entries, list) or not 1 <= len(entries) <= 256:
        raise ValueError(path.name)
    result = []
    preferred = root.get("Default Bookmark Guid") if isinstance(root, dict) else None
    for raw in entries:
        if not isinstance(raw, dict) or not raw:
            raise ValueError(path.name)
        name = plain(raw.get("Name")) or plain(path.stem) or "iTerm2"
        separate = raw.get("Use Separate Colors for Light and Dark Mode", "Name" not in raw)
        dark = palette(raw, False, separate)
        light = palette(raw, True, separate)
        if not (dark or light or "Normal Font" in raw):
            raise ValueError(name)
        profile = {
            "dark": dark or light,
            "light": light or dark,
            "font": font_name(raw.get("Normal Font")),
            "cursor": number(raw.get("Cursor Type"), 2, 0, 2),
            "blink": bool(raw.get("Blinking Cursor", False)),
            "lines": number(raw.get("Scrollback Lines"), 10000, 0, 1000000),
            "bright": bool(raw.get("Use Bright Bold", True)),
        }
        if preferred and raw.get("Guid") == preferred:
            result.insert(0, (name, profile))
        else:
            result.append((name, profile))
    return result


@dataclass(frozen=True)
class Profile:
    name: str
    colors: dict
    font: str
    cursor: int
    blink: bool
    lines: int
    bright: bool


def write_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        try:
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


class Settings:
    def __init__(self, suite=None):
        self.base = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "iterm2-linux"
        if suite:
            self.base = self.base / "suites" / suite
        self.path = self.base / "settings.json"
        self.flags = FLAGS.copy()
        self.custom = {}
        self.overrides = {}
        self.default = "Regular"
        self.error = None
        try:
            self.load(json.loads(self.path.read_bytes()))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self.error = str(exc)

    def load(self, value):
        if not isinstance(value, dict):
            raise TypeError(self.path)
        for name in FLAGS:
            if type(value.get(name)) is bool:
                self.flags[name] = value[name]
        for field in ("custom", "overrides"):
            entries = value.get(field, {})
            if not isinstance(entries, dict):
                raise TypeError(self.path)
            for name, item in entries.items():
                if not plain(name) or not isinstance(item, dict):
                    continue
                if field == "custom" and name in PRESETS:
                    continue
                getattr(self, field)[plain(name)] = item
        if value.get("default") in self.names:
            self.default = value["default"]

    def save(self):
        if self.error:
            # Preserve an unreadable or damaged settings file for recovery.
            raise OSError(self.error)
        write_json(
            self.path,
            dict(self.flags, default=self.default, custom=self.custom, overrides=self.overrides),
        )

    @property
    def names(self):
        return [*PRESETS, *self.custom]

    def profile(self, name=None):
        if name not in self.names:
            name = self.default
        light = self.flags["light"]
        colors = palette(PRESETS["Regular"], light)
        if name in PRESETS:
            colors.update(palette(PRESETS[name], light))
        source = self.custom.get(name, {})
        scheme = source.get("light" if light else "dark", {})
        if isinstance(scheme, dict):
            colors.update(
                {
                    k: v
                    for k, v in scheme.items()
                    if k in COLORS and isinstance(v, str) and re.fullmatch("#[0-9a-fA-F]{6}", v)
                }
            )
        values = source | self.overrides.get(name, {})
        return Profile(
            name,
            colors,
            font_name(values.get("font")),
            number(values.get("cursor"), 2, 0, 2),
            bool(values.get("blink", BOOKMARK["Blinking Cursor"])),
            number(values.get("lines"), 10000, 0, 1000000),
            bool(values.get("bright", BOOKMARK["Use Bright Bold"])),
        )

    def import_file(self, path):
        entries = imported_profiles(path)
        added = []
        for base, value in entries:
            name = base
            i = 2
            while name in self.names:
                name = f"{base[:119]} ({i})"
                i += 1
            self.custom[name] = value
            added.append(name)
        try:
            self.save()
        except OSError:
            for name in added:
                del self.custom[name]
            raise
        return added
