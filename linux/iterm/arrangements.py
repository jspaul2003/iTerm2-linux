"""Save geometry and local directories only. Restoring always creates fresh shells."""

import json
import os
from pathlib import Path

from .profiles import plain, write_json


def load(settings):
    path = settings.base / "arrangements.json"
    try:
        saved = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict) or len(saved) > 1000:
        raise ValueError(path)
    return saved


def store(settings, arrangements):
    write_json(settings.base / "arrangements.json", arrangements)


def snapshot(window):
    pages = [window.tabs.get_nth_page(i) for i in range(len(window.pages))]
    return {
        "tabs": [window.pages[p].snapshot() for p in pages],
        "selected": pages.index(window.tab.page),
    }


def validated(settings, spec):
    """Validate the entire tree before opening any shells; ignore non-layout keys."""
    count = 0

    def node(item, depth=0):
        nonlocal count
        if depth > 32 or not isinstance(item, dict):
            raise ValueError("root")
        if "children" in item:
            children = item["children"]
            ratio = item.get("ratio", 0.5)
            if (
                not isinstance(children, list)
                or len(children) != 2
                or type(item.get("vertical")) is not bool
                or type(ratio) not in (float, int)
                or not 0 < ratio < 1
            ):
                raise ValueError("children")
            return {
                "children": [node(child, depth + 1) for child in children],
                "vertical": item["vertical"],
                "ratio": ratio,
            }
        count += 1
        if count > 128 or "cwd" not in item:
            raise ValueError("cwd")
        cwd = item["cwd"]
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or "\x00" in cwd or not os.path.isdir(cwd):
            cwd = str(Path.home())
        profile = item.get("profile")
        if profile not in settings.names:
            profile = settings.default
        return {"profile": profile, "cwd": cwd, "active": item.get("active") is True}

    if not isinstance(spec, dict) or not isinstance(spec.get("tabs"), list) or not spec["tabs"]:
        raise ValueError("tabs")
    tabs = []
    for tab in spec["tabs"]:
        if not isinstance(tab, dict) or "root" not in tab:
            raise ValueError("tab")
        tabs.append({"title": plain(tab.get("title")), "root": node(tab["root"])})
    selected = spec.get("selected")
    if type(selected) is not int or not 0 <= selected < len(tabs):
        selected = 0
    return {"tabs": tabs, "selected": selected}
