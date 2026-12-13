"""Linux frontend to iTerm2. PyGObject is supplied with the Fedora desktop.

The host's GTK 4 and VTE bindings own rendering and PTYs. Packaging the
portable sources with these bindings avoids Xcode, an Objective-C runtime,
a new privileged install, or a second copy of the desktop libraries.
"""

import argparse
import json
import os
import re
import shutil
import sys
from importlib.resources import files
from pathlib import Path

from .identity import APP_ID


def data(name):
    return files(__package__).joinpath(name).read_bytes()


def parser():
    cli = argparse.ArgumentParser(
        prog="iterm2",
        description="iTerm2 for Linux • GTK 4 and VTE",
        epilog="In the terminal use Ctrl+Shift+O for Open Quickly, Ctrl+, for "
        "settings and Ctrl+Shift+/ for shortcuts. Imports use appearance only. "
        "Restoring an arrangement opens fresh shells. Use --tmux to keep jobs running.",
        allow_abbrev=False,
    )
    cli.add_argument("--version", action="version", version="iTerm2 Linux 0.1")
    cli.add_argument("--check", action="store_true", help="check desktop library support and exit")
    cli.add_argument("-suite", help=argparse.SUPPRESS)
    group = cli.add_mutually_exclusive_group()
    group.add_argument("-t", "--tab", action="store_true", help="open a tab in the active window")
    group.add_argument("-n", "--new-window", action="store_true", help="open a new window")
    group.add_argument(
        "--bind-split",
        action="store_true",
        help="open a separate terminal and set the side-by-side split shortcut",
    )
    cli.add_argument("-d", "--working-directory", metavar="DIR", help="initial directory")
    cli.add_argument("-p", "--profile", help="iTerm2 profile or color preset")
    cli.add_argument("--list-profiles", action="store_true", help="list available profiles and exit")
    cli.add_argument("--import-profile", metavar="FILE", help="load a .itermcolors, JSON or plist file")
    command = cli.add_mutually_exclusive_group()
    command.add_argument(
        "--tmux",
        metavar="NAME",
        nargs="?",
        const="iterm2",
        help="start or reattach a persistent tmux session (default name iterm2)",
    )
    command.add_argument(
        "-e",
        "--execute",
        nargs=argparse.REMAINDER,
        metavar="PROGRAM",
        help="run a program with the remaining arguments, without an implicit shell",
    )
    return cli


def main():
    cli = parser()
    args = sys.argv[1:]
    for index, token in enumerate(args):
        if token in ("-e", "--execute"):
            break
        if token == "--":
            args[index] = "-e"
            break
    opts = cli.parse_args(args)
    if opts.suite is not None and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}", opts.suite):
        cli.error("invalid suite name")
    if opts.tmux is not None:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,95}", opts.tmux):
            cli.error("use letters, digits, underscores or hyphens in the tmux name")
        if not shutil.which("tmux"):
            cli.error("tmux is not installed")
        opts.execute = ["tmux", "new-session", "-A", "-s", opts.tmux]
    if opts.execute == []:
        cli.error("expected a program after -e")
    try:
        if opts.working_directory:
            folder = Path(opts.working_directory).expanduser().absolute()
            if not folder.is_dir():
                cli.error(f"not a directory: {folder}")
            opts.working_directory = str(folder)
        elif not opts.tab:
            opts.working_directory = os.getcwd()
        if opts.import_profile:
            opts.import_profile = str(Path(opts.import_profile).expanduser().absolute())
    except (OSError, RuntimeError) as exc:
        cli.error(str(exc))
    if opts.list_profiles:
        from .profiles import Settings

        print("\n".join(Settings(opts.suite).names))
        return
    try:
        from .ui import Adw, Gdk, Gio, Gtk, Vte
        from .window import App
    except (ImportError, ValueError, AttributeError) as exc:
        sys.exit(f"{exc}\nRequires python3-gobject, gtk4, libadwaita and vte291-gtk4.")
    if opts.check:
        for library in (Gtk, Adw, Vte):
            print(
                f"{library.__name__.split('.')[-1]} "
                f"{library.get_major_version()}.{library.get_minor_version()}"
            )
        return
    if not Gdk.Display.get_default():
        sys.exit("iTerm2 needs a graphical desktop. Run it from a Wayland or X11 session.")
    app_id = APP_ID
    if opts.suite:
        import hashlib

        app_id += ".s" + hashlib.sha256(opts.suite.encode()).hexdigest()[:16]
    app = App(app_id, opts.suite)
    if opts.bind_split:
        # An older process may still own the bus name and have live shells.
        app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
    # Send parsed arguments, including the caller's cwd, to the primary
    # instance. Programs after -e may have their own GTK and GIO switches.
    sys.exit(app.run(["iterm2", json.dumps(vars(opts))]))
