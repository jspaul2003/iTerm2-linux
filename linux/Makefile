# Linux uses Fedora's native GTK/VTE bindings. No Xcode or pip environment.
# Fedora: python3-gobject gtk4 libadwaita vte291-gtk4
# Run make -C linux help for setup, launch and test instructions.
PYTHON ?= /usr/bin/python3
PREFIX ?= $(HOME)/.local
SUITE = $(notdir $(abspath ..))
APP = build/iterm2

.PHONY: all help run install uninstall test test-gui test-wayland extract-strings
all: $(APP)

help:
	@printf '%s\n' \
	  'iTerm2 for Linux uses the Fedora 44 desktop libraries.' \
	  'Install python3-gobject, gtk4, libadwaita and vte291-gtk4. tmux is optional.' \
	  'make -C linux run           Build and open with separate development preferences.' \
	  'make -C linux install       Install to ~/.local for the current desktop user.' \
	  'make -C linux uninstall     Remove the program, keeping ~/.config/iterm2-linux.' \
	  'make -C linux test          Run the headless tests.' \
	  'make -C linux test-wayland  Test in a private session using mutter and dbus-daemon.' \
	  'make -C linux test-gui      Use xorg-x11-server-Xvfb, xorg-x11-xauth and dbus-daemon.' \
	  'Open iTerm2 (Linux) from the app menu or run iterm2 --help.' \
	  'Use iterm2 --bind-split to see which shortcut reaches the terminal.' \
	  'Ctrl+Shift+/ opens Shortcuts to edit or reset either split direction.' \
	  'For Mac-style splits using Control, assign Ctrl+D to Split Vertically' \
	  'and Ctrl+Shift+D to Split Horizontally. Ctrl+D then takes over shell EOF.'

$(APP): build.py $(wildcard iterm/*.py) iterm/terminal.css ../plists/ColorPresets.plist \
        ../plists/DefaultBookmark.plist ../plists/SmartSelectionRules.plist \
        ../api/library/python/iterm2/iterm2/color.py ../OtherResources/it2_git_state.py \
        ../xcstrings/Localizable.xcstrings ../sources/MainMenu/mul.lproj/MainMenu.xcstrings
	$(PYTHON) -I build.py

extract-strings:
	$(PYTHON) -I build.py

run: all
	$(APP) -suite "$(SUITE)"

install: all
	$(PYTHON) -I build.py install "$(PREFIX)"

uninstall:
	$(PYTHON) -I build.py uninstall "$(PREFIX)"

test: all
	$(PYTHON) -I -B -m unittest discover -s tests -p 'test_*.py'

GUI_TEST = env GTK_A11Y=none GSK_RENDERER=cairo GDK_DEBUG=no-portals G_DEBUG=fatal-criticals \
           $(PYTHON) -I -B tests/gui.py -suite "$(SUITE)"

test-gui: all
	GDK_BACKEND=x11 xvfb-run -d -s '-screen 0 1440x960x24' dbus-run-session -- $(GUI_TEST)

test-wayland: all
	@set -e; run=$$(mktemp -d); trap 'rm -rf -- "$$run"' EXIT; \
	  unset DISPLAY WAYLAND_DISPLAY GDK_BACKEND DBUS_SESSION_BUS_ADDRESS; \
	  XDG_RUNTIME_DIR="$$run" GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1 \
	  dbus-run-session -- mutter --headless --no-x11 --wayland-display=iterm-test \
	    --virtual-monitor=1366x768 -- env WAYLAND_DISPLAY=iterm-test GDK_BACKEND=wayland $(GUI_TEST)
