"""Build a self-contained zipapp from the Linux UI and the portable iTerm2 sources."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

LINUX = Path(__file__).resolve().parent
ROOT = LINUX.parent
APP = LINUX / "build/iterm2"
APP_ID = "io.github.jspaul2003.iTerm2"
MENU = ROOT / "sources/MainMenu/mul.lproj/MainMenu.xcstrings"

# Reuse the upstream menu items and settings translations without packaging
# tens of megabytes of unrelated strings, or touching the Xcode string tables.
LABELS = {
    "new-tab": "867.title",
    "new-window": "872.title",
    "close": "1184.title",
    "close-tab": "PseudoTerminal.CloseTab",
    "close-window": "598.title",
    "rename": "o4x-qQ-aC9.title",
    "save-layout": "1205.title",
    "restore-layout": "1280.title",
    "arrangements": "7ay-jv-hQe.title",
    "replace": "WindowArrangements.ReplaceArrangementTitle",
    "no-arrangements": "Settings.Arrangements.NoneSaved",
    "delete-profile": "ProfilePreferences.DeleteProfileConfirmation",
    "login": "Settings.Profiles.General.LoginShell",
    "follow": "Settings.Pointer.FocusFollowsMouse",
    "pane-titles": "Settings.Appearance.Panes.ShowPaneTitles",
    "split-right": "ProfilesWindow.SplitVertically",
    "split-down": "ProfilesWindow.SplitHorizontally",
    "panes": "EditKeyAction.GroupSplitPanes",
    "maximize": "1233.title",
    "balance": "xtk-nu-uNt.title",
    "pane-left": "1214.title",
    "pane-right": "1215.title",
    "pane-up": "1212.title",
    "pane-down": "1213.title",
    "prev-pane": "1251.title",
    "next-pane": "1250.title",
    "prev-tab": "843.title",
    "next-tab": "845.title",
    "move-left": "Tf4-UH-zAS.title",
    "move-right": "1408.title",
    "tmux": "1452.title",
    "undo": "OIr-XE-oT1.title",
    "quick": "Knm-gZ-dFc.title",
    "find": "759.title",
    "next": "761.title",
    "previous": "763.title",
    "match-case": "ChatFindBarView.ModeMatchCase",
    "regex": "ChatFindBarView.ModeRegularExpression",
    "no-results": "ChatFindBarView.NoResults",
    "clear": "217.title",
    "mark": "1243.title",
    "jump": "1245.title",
    "prev-mark": "sZa-7I-YDa.title",
    "next-mark": "mcu-LX-9Aj.title",
    "copy": "1326.title",
    "copy-url": "ContextMenu.CopyLinkAddress",
    "paste": "213.title",
    "paste-warning": "PasteHelper.ConfirmMultiLinePasteHeading",
    "paste-trim": "PasteHelper.PasteWithoutNewline",
    "select-all": "172.title",
    "zoom-in": "804.title",
    "zoom-out": "805.title",
    "zoom-normal": "1464.title",
    "fullscreen": "7YH-d7-iVT.title",
    "profiles": "591.title",
    "profile": "OpenQuickly.FeatureProfile",
    "import": "ProfilesColors.ImportPreset",
    "invalid-profile": "ProfilePreferences.CouldNotImportProfile",
    "remove": "General.Remove",
    "settings": "Settings.Window.Title",
    "shortcuts": "PreferencePanel.ToolbarShortcuts",
    "change-shortcut": "WorkgroupSessionDetail.ChangeShortcut",
    "recording": "ShortcutInput.Recording",
    "confirm-shortcut": "ShortcutInput.ConfirmHeading",
    "no-shortcut": "Settings.Keys.NavigationShortcuts.None",
    "defaults": "Settings.Profiles.Colors.Defaults",
    "common-shortcut": "ShortcutInput.AccidentalConfirmHotkey",
    "reset-shortcut": "TabContentEditor.Reset",
    "appearance": "Settings.Navigation.Appearance",
    "colors": "Settings.Profiles.Colors.ColorPresets",
    "font": "Settings.Profiles.Text.Font",
    "cursor": "Settings.Profiles.Text.Cursor",
    "blink": "Settings.Profiles.Text.BlinkingCursor",
    "scrollback": "Settings.Profiles.Terminal.ScrollbackLinesName",
    "copy-select": "Settings.General.Selection.CopyOnSelect",
    "dim": "Settings.Appearance.Dimming.InactivePanes",
    "status": "Settings.Profiles.Session.StatusBar",
    "tab-bar": "Settings.Appearance.Tabs.ShowWithOneTab",
    "terminal": "Settings.Navigation.Profiles.Terminal",
    "general": "Settings.Navigation.General",
    "tab": "cX5-Da-13x.title",
    "tabs": "Settings.Navigation.Appearance.Tabs",
    "session": "3Ow-tu-l1x.title",
    "name": "ProfilesGeneral.TitlePreviewName",
    "cwd": "JobInfoPopover.WorkingDirectory",
    "cancel": "General.Cancel",
    "save": "General.Save",
    "open": "General.Open",
    "ok": "General.OK",
    "error": "General.Error",
    "save-failed": "AttributedStringSaver.SaveFailedHeading",
    "running": "PseudoTerminal.CloseBody.Session.One",
    "multi-close": "PseudoTerminal.CloseBody.Window.Closed",
    "multi-pane": "PseudoTerminal.CloseBody.MultiPaneTab.Closed",
    "dark": "Settings.Appearance.General.ThemeDark",
    "light": "Settings.Appearance.General.ThemeLight",
    "default": "Settings.ProfileList.DefaultProfile",
    "restart": "Jvo-Bw-UNg.title",
    "ended": "PTYSession.SessionEnded",
}


def translations():
    result = {}
    for catalog in (MENU, ROOT / "xcstrings/Localizable.xcstrings"):
        strings = json.loads(catalog.read_bytes())["strings"]
        for label, key in LABELS.items():
            if (catalog == MENU) != key.endswith(".title"):
                continue
            localizations = strings[key]["localizations"]
            for locale, value in localizations.items():
                text = value.get("stringUnit", {}).get("value")
                if text:
                    result.setdefault(locale, {})[label] = text
    missing = LABELS.keys() - result["en"].keys()
    if missing:
        raise ValueError(f"Missing English strings: {sorted(missing)}")
    return result


@contextmanager
def atomic_output(path, mode):
    # A rebuild or update must never leave a partially written executable.
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            yield out
            out.close()
            os.chmod(out.name, mode)
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def build():
    strings = translations()
    with atomic_output(APP, 0o755) as out:
        out.write(b"#!/usr/bin/python3 -I\n")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("__main__.py", "from iterm import main\nmain()\n")
            for path in sorted((LINUX / "iterm").iterdir()):
                if path.suffix in (".py", ".css"):
                    archive.write(path, f"iterm/{path.name}")
            for name in ("DefaultBookmark", "ColorPresets", "SmartSelectionRules"):
                archive.write(ROOT / f"plists/{name}.plist", f"iterm/{name}.plist")
            archive.write(ROOT / "api/library/python/iterm2/iterm2/color.py", "iterm/color.py")
            archive.write(ROOT / "OtherResources/it2_git_state.py", "iterm/git_state.py")
            archive.writestr("iterm/strings.json", json.dumps(strings, ensure_ascii=False))
            archive.writestr("iterm/identity.py", f"APP_ID = {APP_ID!r}\n")


def install(prefix, remove):
    # One desktop entry and one executable. Uninstall leaves preferences alone.
    binary = prefix / "bin/iterm2"
    icon = prefix / f"share/icons/hicolor/512x512/apps/{APP_ID}.png"
    desktop = prefix / f"share/applications/{APP_ID}.desktop"
    # An unrelated iterm2 on PATH is not ours to replace or uninstall.
    if binary.is_symlink() or binary.exists():
        try:
            if binary.is_symlink() or not binary.is_file():
                raise ValueError(binary)
            with zipfile.ZipFile(binary) as installed:
                marker = installed.getinfo("iterm/identity.py")
                if marker.file_size > 256 or installed.read(marker) != f"APP_ID = {APP_ID!r}\n".encode():
                    raise ValueError(binary)
        except (ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise SystemExit(f"Unrecognized executable at {binary}") from exc
    if remove:
        for path in (desktop, icon, binary):
            path.unlink(missing_ok=True)
    else:
        subprocess.run([str(APP), "-suite", ROOT.name, "--check"], check=True)
        executable = str(binary).replace("%", "%%")
        for ch in ("\\", '"', "$", "`"):
            executable = executable.replace(ch, "\\" + ch)
        executable = executable.replace("\\", "\\\\")
        data = f"""[Desktop Entry]
Type=Application
Name=iTerm2 (Linux)
GenericName=Terminal Emulator
Exec="{executable}" --new-window --working-directory "~"
Icon={APP_ID}
StartupWMClass={APP_ID}
Terminal=false
Categories=GNOME;GTK;System;TerminalEmulator;
Keywords=terminal;iterm;shell;command;console;tmux;
Actions=new-tab;new-window;

[Desktop Action new-tab]
Name=New Tab
Exec="{executable}" --tab

[Desktop Action new-window]
Name=New Window
Exec="{executable}" --new-window --working-directory "~"
"""
        for path, content, mode in [
            (binary, APP.read_bytes(), 0o755),
            (icon, (ROOT / "images/AppIcon.png").read_bytes(), 0o644),
            (desktop, data.encode(), 0o644),
        ]:
            with atomic_output(path, mode) as out:
                out.write(content)
    if shutil.which("update-desktop-database") and desktop.parent.exists():
        subprocess.run(["update-desktop-database", str(desktop.parent)], check=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        build()
    elif len(sys.argv) == 3 and sys.argv[1] in ("install", "uninstall"):
        install(Path(sys.argv[2]).expanduser().absolute(), sys.argv[1] == "uninstall")
    else:
        sys.exit("Usage: build.py [install|uninstall PREFIX]")
