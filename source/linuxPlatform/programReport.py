# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""What can be found out about the program an object belongs to, for a person, or an AI they ask, who writes
an app module or add-on for it. Linda's command for developer info puts it in the log after the object's
own facts.

It asks each place that knows something of a program, and says plainly of each that gave nothing:

- the kernel, in /proc: the executable, its state, the libraries it has loaded, which name its toolkit and
  the toolkit's version, and the variables that decide how toolkits show windows and talk to screen readers;
- the accessibility bus: whether the program is on it, and an outline of the window's objects;
- the X server: every property of the window, its child windows and the window manager. A Wayland
  compositor tells other programs none of that;
- the session: X11 or Wayland, the desktop, and whether accessibility is switched on.

A log is often sent to others, so nothing is put in it that may hold a secret: of the command line only the
names of its options, of the environment only the variables named here, and of text that can be edited,
or a password, only that it is there. The person's home folder, which has their name, is shown as ~, and the
computer's name is left out.
"""

import os
import re
import time
from collections.abc import Callable, Iterator

from logHandler import log

from . import displayServer, processes, x11Windows

#: The most objects, and levels of them, that the outline of a window holds, and the seconds it may take.
OUTLINE_OBJECTS = 200
OUTLINE_LEVELS = 25
OUTLINE_SECONDS = 3.0
#: The most X11 child windows listed.
CHILD_WINDOWS = 40
#: The most characters of a name or value shown.
LONGEST = 80

#: The libraries that tell what a program's windows are made with, and the name of each: the first group
#: of a pattern is the version in the library's file name, and empty where that is none of the toolkit's.
_TOOLKITS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
	(name, re.compile(pattern))
	for name, pattern in (
		("GTK 2", r"libgtk-x11-2\.0\.so\.([\d.]+)"),
		("GTK 3", r"libgtk-3\.so\.([\d.]+)"),
		("GTK 4", r"libgtk-4\.so\.([\d.]+)"),
		("libadwaita", r"libadwaita-1\.so()"),
		("GTK's bridge to screen readers", r"libatk-bridge(?:-2\.0)?\.so()"),
		("Qt 4", r"libQtGui\.so\.([\d.]+)"),
		("Qt 5", r"libQt5Core\.so\.([\d.]+)"),
		("Qt 6", r"libQt6Core\.so\.([\d.]+)"),
		("Qt Widgets", r"libQt[56]?Widgets\.so\.([\d.]+)"),
		("Qt Quick", r"libQt[56]?Quick\.so\.([\d.]+)"),
		("Qt WebEngine", r"libQt[56]?WebEngineCore\.so\.([\d.]+)"),
		("Qt's X11 platform plugin", r"libqxcb\.so()"),
		("Qt's Wayland platform plugin", r"libqwayland[\w-]*\.so()"),
		("Qt's D-Bus, by which it reaches screen readers", r"libQt[56]?DBus\.so\.([\d.]+)"),
		("KDE Frameworks", r"libKF\dCoreAddons\.so\.([\d.]+)"),
		("wxWidgets", r"libwx_gtk\w*?_core-([\d.]+)\.so"),
		("Tk", r"libtk(?:cl9tk)?([\d.]+)\.so"),
		("Java's windows (AWT and Swing)", r"libawt_xawt\.so()"),
		("JavaFX", r"libglass(?:gtk\d)?\.so()"),
		("Java's bridge to screen readers", r"libatk-wrapper\.so()"),
		("SDL 1", r"libSDL-1\.2\.so\.([\d.]+)"),
		("SDL 2", r"libSDL2-2\.0\.so\.([\d.]+)"),
		("SDL 3", r"libSDL3\.so\.([\d.]+)"),
		("GLFW", r"libglfw\.so\.([\d.]+)"),
		("FLTK", r"libfltk\.so\.([\d.]+)"),
		("Motif", r"libXm\.so()"),
		("Athena widgets", r"libXaw\d?\.so()"),
		("EFL", r"libelementary\.so\.([\d.]+)"),
		("GNUstep", r"libgnustep-gui\.so\.([\d.]+)"),
		("WebKitGTK", r"libwebkit2?gtk-([\d.]+)\.so"),
		("Chromium Embedded Framework", r"libcef\.so()"),
		("Mono", r"libmono(?:sgen|boehm)?-[\d.]+\.so()"),
		("Unity", r"UnityPlayer\.so()"),
		("OpenGL", r"libGL(?:X_\w+)?\.so()"),
		("Vulkan", r"libvulkan\.so()"),
		("X11", r"libX11\.so()"),
		("Wayland", r"libwayland-client\.so()"),
	)
)
#: The variables that decide how a toolkit shows windows and whether it talks to screen readers.
_VARIABLES = (
	"ACCESSIBILITY_ENABLED",
	"GTK_A11Y",
	"GTK_MODULES",
	"NO_AT_BRIDGE",
	"GDK_BACKEND",
	"QT_ACCESSIBILITY",
	"QT_LINUX_ACCESSIBILITY_ALWAYS_ON",
	"QT_QPA_PLATFORM",
	"QT_QPA_PLATFORMTHEME",
	"QT_STYLE_OVERRIDE",
	"SDL_VIDEODRIVER",
	"SDL_VIDEO_DRIVER",
	"MOZ_ENABLE_WAYLAND",
	"ELECTRON_OZONE_PLATFORM_HINT",
	"CLUTTER_BACKEND",
	"XDG_SESSION_TYPE",
	"XDG_CURRENT_DESKTOP",
	"DISPLAY",
	"WAYLAND_DISPLAY",
)
#: Variables that matter, of which only whether they are set is told, as they can hold anything.
_VARIABLES_NOT_SHOWN = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "LD_PRELOAD")
#: The names of /proc's process states.
_PROCESS_STATES = {
	"R": "running",
	"S": "waiting for something, as a program does between events",
	"D": "waiting for a disk or device",
	"T": "stopped",
	"t": "stopped by a debugger",
	"Z": "ended, and not yet collected",
}


#: The toolkits whose library's version 0.2420.32 is the toolkit's 3.24.52: the minor version times a
#: hundred and a number that is added to the micro version. Each with its major version.
_PACKED_VERSIONS = {"GTK 2": 2, "GTK 3": 3, "GTK 4": 4, "SDL 2": 2}


def _version(toolkit: str, libraryVersion: str) -> str:
	"""A toolkit's version by the one its library has."""
	numbers = libraryVersion.split(".")
	if toolkit == "SDL 3" and numbers[0] == "0":
		return ".".join(["3", *numbers[1:]])
	if toolkit not in _PACKED_VERSIONS:
		return libraryVersion
	if len(numbers) != 3:
		return ""
	minor, added = divmod(int(numbers[1]), 100)
	return f"{_PACKED_VERSIONS[toolkit]}.{minor}.{added + int(numbers[2])}"


def _short(text: str) -> str:
	text = " ".join(str(text).split())
	return repr(text if len(text) <= LONGEST else text[: LONGEST - 1] + "…")


def _section(title: str, tell: Callable[[], Iterator[str]]) -> list[str]:
	"""A part of the report. One that fails says so, and does not take the others with it."""
	lines = [f"--- {title} ---"]
	try:
		lines.extend(tell())
	except Exception as e:  # noqa: BLE001
		log.debugWarning(f"Program report: {title} could not be told", exc_info=True)
		lines.append(f"The rest could not be found out: {type(e).__name__}: {e}")
	if len(lines) == 1:
		lines.append("Nothing was found out.")
	return lines


def lines(obj) -> list[str]:
	"""The report on the program and window of an NVDAObject."""
	processID = obj.processID
	home = os.path.expanduser("~").rstrip("/")
	report = [
		*_section("Program", lambda: _program(processID)),
		*_section("Toolkit", lambda: _toolkit(processID)),
		*_section("Variables of the program", lambda: _variables(processID)),
		*_section("Accessibility bus", lambda: _accessibility(obj, processID)),
		*_section("Window", lambda: _window(obj, processID)),
		*_section("Window manager and screen", _windowManager),
		*_section("Session", _session),
	]
	return [re.sub(re.escape(home) + r"(?![\w.-])", "~", line) for line in report] if home else report


def _program(processID: int) -> Iterator[str]:
	if not processID or processID < 0:
		yield "The object belongs to no process of this system."
		return
	yield f"process: {processID}"
	yield f"name that an app module for it has: {processes.getAppName(processID).replace('.', '_')}"
	path = processes.findExecutablePath(processID)
	yield f"executable: {path}" if path else "executable: not readable, as for a program of another user"
	arguments = processes._readCommandLine(processID)
	options = [
		arg.split("=", 1)[0]
		for arg in arguments[1:]
		if re.fullmatch(r"--?[A-Za-z][\w-]*(=.*)?", arg, re.DOTALL)
	]
	yield f"arguments: {max(len(arguments) - 1, 0)}; names of options among them: {' '.join(options) or 'none'}"
	for interpreter in processes._interpreters:
		if path and interpreter.executable.fullmatch(processes._unwrap(os.path.basename(path)).lower()):
			yield f"run by: {interpreter.family}; what it runs: {processes._findProgram(interpreter, arguments[1:])}"
	name, version = processes.getProductInfo(processID)
	yield f"product: {name} {version or '(version unknown)'}"
	yield f"architecture: {processes.getArchitecture(processID)}"
	yield f"package: {_package(processID, path)}"
	status = _status(processID)
	state = status.get("State", "?").split()[0]
	yield f"state: {_PROCESS_STATES.get(state, state)}"
	yield f"threads: {status.get('Threads', '?')}; memory: {status.get('VmRSS', '?')}"
	yield f"of another user: {processes.isOtherUser(processID)}"
	parent = int(status.get("PPid", 0))
	yield f"started by: {processes.getAppName(parent) if parent else 'nothing'} (process {parent})"


def _status(processID: int) -> dict[str, str]:
	with open(f"/proc/{processID}/status", encoding="utf-8", errors="replace") as f:
		return {key: value.strip() for key, _, value in (line.partition(":") for line in f)}


def _package(processID: int, path: str | None) -> str:
	"""Where the program was installed from, as far as its path and cgroup tell."""
	cgroup = processes._cgroupOf(processID) or ""
	if match := re.search(r"app-flatpak-(.+)-\d+\.scope", cgroup):
		return f"Flatpak {match[1]}"
	if match := re.search(r"snap\.([\w-]+)\.", cgroup):
		return f"Snap {match[1]}"
	if path and (match := re.match(r"/nix/store/[a-z0-9]{32}-([^/]+)", path)):
		return f"Nix {match[1]}"
	if path and re.match(r"/tmp/\.mount_", path):
		return "AppImage"
	return "the system's, or unknown"


def _libraries(processID: int) -> set[str]:
	"""The paths of the libraries the process has loaded."""
	with open(f"/proc/{processID}/maps", encoding="utf-8", errors="surrogateescape") as f:
		return {line[line.index("/") :].rstrip("\n") for line in f if "/" in line and ".so" in line}


def _toolkit(processID: int) -> Iterator[str]:
	try:
		libraries = _libraries(processID)
	except OSError as e:
		yield f"The libraries it has loaded cannot be read: {e.strerror}."
		return
	names = {os.path.basename(path) for path in libraries}
	found = {}
	for toolkit, pattern in _TOOLKITS:
		for name in names:
			if match := pattern.match(name):
				found[toolkit] = _version(toolkit, match[1])
	for toolkit, version in found.items():
		yield f"{toolkit}{', version ' + version if version else ''}"
	if _isChromium(processID):
		found["Chromium"] = ""
		yield "Chromium or Electron, by its helper processes"
	if not found.keys() - {"OpenGL", "Vulkan", "X11", "Wayland"}:
		yield "No toolkit is known by its libraries. It may be built into the program, which then draws its windows itself."
	if (found.keys() & {"Qt 5", "Qt 6"}) and not any("DBus" in name for name in names):
		yield "Qt has not loaded its D-Bus part, without which it cannot talk to a screen reader."
	for kind, pattern in (
		("Qt plugins", r"/plugins/(\w+/lib\w+)\.so"),
		("GTK modules", r"/gtk-\d\.0/(?:[\d.]+/)?modules/(\w+)\.so"),
	):
		plugins = sorted({match[1] for path in libraries if (match := re.search(pattern, path))})
		if plugins:
			yield f"{kind} loaded: {', '.join(plugins)}"


def _isChromium(processID: int) -> bool:
	"""Whether the process has started the helper Chromium forks its pages from."""
	try:
		with open(f"/proc/{processID}/task/{processID}/children", encoding="ascii") as f:
			children = f.read().split()
	except OSError:
		return False
	return any("--type=zygote" in " ".join(processes._readCommandLine(int(child))) for child in children)


def _variables(processID: int) -> Iterator[str]:
	try:
		with open(f"/proc/{processID}/environ", "rb") as f:
			variables = dict(
				os.fsdecode(entry).split("=", 1) for entry in f.read().split(b"\0") if b"=" in entry
			)
	except OSError as e:
		yield f"They cannot be read: {e.strerror}."
		return
	for name in _VARIABLES:
		if name in variables:
			yield f"{name}={variables[name]}"
	for name in _VARIABLES_NOT_SHOWN:
		if name in variables:
			yield f"{name} is set"
	missing = [name for name in _VARIABLES if name not in variables]
	yield f"not set: {', '.join(missing) or 'none'}"


def _accessibility(obj, processID: int) -> Iterator[str]:
	from .atspi import handler, status

	c = handler.client()
	node = getattr(obj, "node", None)
	known = [app for app in handler.applications() if handler.processIDOf(app) == processID]
	for app in known:
		yield f"on the bus as {_short(c.name(app))}, toolkit {_short(c.toolkit(app))}, at {app.busName}"
	if not known:
		yield (
			"The program is not on the accessibility bus: it tells screen readers nothing. "
			"Its text can only be recognized from the screen."
		)
	bus = status._sessionBus()
	if bus is not None:
		for meaning, name in (
			("accessibility is switched on for the session", status.ENABLED),
			("programs are told that a screen reader runs", status.SCREEN_READER_ENABLED),
		):
			value = status._get(bus, name)
			yield f"{meaning}: {'unknown' if value is None else value}"
	if node is None:
		return
	yield f"actions of the object: {', '.join(name or '(nameless)' for name, _key in c.actions(node)) or 'none'}"
	yield f"ID of the object: {_short(c.accessibleId(node))}"
	yield f"description: {_short(c.description(node))}"
	path = []
	current, steps = node, 0
	while current is not None and steps < OUTLINE_LEVELS:
		path.append(f"{c.role(current)} {c.indexInParent(current)}")
		current, steps = c.parent(current), steps + 1
	yield f"place, from the program down, each with its index: {' > '.join(reversed(path))}"
	top = c.topLevel(node)
	if top is None:
		yield "The object's window is not known."
		return
	yield "outline of the window, two spaces to a level:"
	yield from _outline(c, top, node)


def _outline(c, top, focus) -> Iterator[str]:
	"""The window's objects: the role, name, class, ID and states of each."""
	deadline = time.monotonic() + OUTLINE_SECONDS
	waiting = [(top, 0)]
	count = 0
	while waiting:
		if count >= OUTLINE_OBJECTS or time.monotonic() > deadline:
			yield f"(and more: the outline ends after {count} objects)"
			return
		node, level = waiting.pop()
		count += 1
		try:
			role = c.role(node)
			facts = [role]
			facts.append("its name is not shown" if role == "password text" else _short(c.name(node)))
			attributes = c.attributes(node)
			facts.extend(
				f"{key}={_short(attributes[key])}" for key in ("class", "id", "tag") if attributes.get(key)
			)
			if accessibleId := c.accessibleId(node):
				facts.append(f"ID {_short(accessibleId)}")
			states = c.states(node)
			facts.append(" ".join(sorted(states)) or "no states")
			children = (
				c.children(node) if level < OUTLINE_LEVELS and "manages-descendants" not in states else []
			)
		except Exception as e:  # noqa: BLE001
			yield f"{'  ' * level}(it did not answer: {type(e).__name__})"
			continue
		yield f"{'  ' * level}{', '.join(facts)}{' <- this object' if node == focus else ''}"
		waiting.extend((child, level + 1) for child in reversed(children))


def _window(obj, processID: int) -> Iterator[str]:
	location = obj.location
	yield f"the object is at: {tuple(location) if location else 'unknown'} (left, top, width, height)"
	if displayServer.kind() != "x11":
		yield (
			"This is a Wayland session, whose compositor tells other programs nothing of a window: "
			"no class, type or state. What is known of it is what the program itself says on the accessibility bus."
		)
		return
	from Xlib import display

	connection = display.Display()
	try:
		windowId = getattr(obj, "windowId", None)
		if windowId is None:
			windowId = _windowOf(connection, processID)
		if windowId is None:
			yield "No window on the screen belongs to this process."
			return
		yield from _x11Window(connection, windowId)
	finally:
		connection.close()


def _property(connection, window, name: str):
	from Xlib import X

	return window.get_full_property(connection.intern_atom(name), X.AnyPropertyType)


def _windowOf(connection, processID: int) -> int | None:
	"""The process's window: the active one if it is the process's, or else its first."""
	root = connection.screen().root
	active = _property(connection, root, "_NET_ACTIVE_WINDOW")
	clients = _property(connection, root, "_NET_CLIENT_LIST_STACKING")
	for windowId in [*(active.value if active else ()), *reversed(clients.value if clients else ())]:
		if not windowId:
			continue
		if processID in (x11Windows.processID(windowId), x11Windows.clientProcessID(windowId)):
			return int(windowId)
	return None


#: The states a window manager keeps a window in, by their numbers in WM_STATE.
_WM_STATES = {0: "withdrawn", 1: "normal", 3: "minimized"}
#: Properties that are long and tell nothing, such as the window's icon, and the computer's name.
_PROPERTIES_LEFT_OUT = frozenset(
	{"WM_CLIENT_MACHINE", "_NET_WM_ICON", "WM_ICON", "_NET_WM_OPAQUE_REGION", "_GTK_FRAME_EXTENTS"}
)


def _x11Window(connection, windowId: int) -> Iterator[str]:
	from Xlib import X

	window = connection.create_resource_object("window", windowId)
	attributes, geometry = window.get_attributes(), window.get_geometry()
	origin = window.translate_coords(connection.screen().root, 0, 0)
	yield f"X11 window: {windowId:#x}"
	yield f"its place: {(-origin.x, -origin.y, geometry.width, geometry.height)}; depth: {geometry.depth}"
	shown = {X.IsViewable: "shown", X.IsUnviewable: "in a window that is hidden", X.IsUnmapped: "hidden"}
	yield f"map state: {shown.get(attributes.map_state, attributes.map_state)}"
	yield f"handled by the window manager: {not attributes.override_redirect}"
	for atom in window.list_properties():
		name = connection.get_atom_name(atom)
		if name in _PROPERTIES_LEFT_OUT:
			continue
		yield f"{name}: {_propertyText(connection, window.get_full_property(atom, X.AnyPropertyType))}"
	children = window.query_tree().children
	yield f"child windows: {len(children)}"
	for child in children[:CHILD_WINDOWS]:
		try:
			place = child.get_geometry()
			yield (
				f"  {child.id:#x}: class {child.get_wm_class()}, name {_short(child.get_wm_name() or '')}, "
				f"at {(place.x, place.y, place.width, place.height)}, "
				f"{shown.get(child.get_attributes().map_state, '?')}"
			)
		except Exception:  # noqa: BLE001
			yield f"  {child.id:#x}: gone"


def _propertyText(connection, prop) -> str:
	if prop is None:
		return "gone"
	kind = connection.get_atom_name(prop.property_type)
	value = prop.value
	if kind == "ATOM":
		return ", ".join(connection.get_atom_name(atom) for atom in value)
	if isinstance(value, bytes):
		return _short(value.rstrip(b"\0").replace(b"\0", b", ").decode("utf-8", "replace"))
	if isinstance(value, str):
		return _short(value)
	numbers = list(value)
	if kind == "WM_STATE" and numbers:
		return _WM_STATES.get(numbers[0], str(numbers[0]))
	text = ", ".join(f"{number:#x}" if kind == "WINDOW" else str(number) for number in numbers[:20])
	return text + (f" and {len(numbers) - 20} more" if len(numbers) > 20 else "")


def _windowManager() -> Iterator[str]:
	if displayServer.kind() != "x11":
		yield f"compositor: {displayServer.compositor()}"
		return
	from Xlib import display

	connection = display.Display()
	try:
		screen = connection.screen()
		root = screen.root
		yield f"screen: {screen.width_in_pixels} by {screen.height_in_pixels}, {screen.root_depth} bits deep"
		check = _property(connection, root, "_NET_SUPPORTING_WM_CHECK")
		if check is None:
			yield "No window manager says it is there."
		else:
			manager = connection.create_resource_object("window", check.value[0])
			name = _property(connection, manager, "_NET_WM_NAME")
			yield f"window manager: {_propertyText(connection, name)}"
		for prop in (
			"_NET_ACTIVE_WINDOW",
			"_NET_CURRENT_DESKTOP",
			"_NET_NUMBER_OF_DESKTOPS",
			"_NET_WORKAREA",
			"_NET_CLIENT_LIST_STACKING",
		):
			if (value := _property(connection, root, prop)) is not None:
				yield f"{prop}: {_propertyText(connection, value)}"
		focus = connection.get_input_focus().focus
		yield f"the keyboard is given to: {getattr(focus, 'id', focus):#x}"
	finally:
		connection.close()


def _session() -> Iterator[str]:
	from . import sessionReport

	yield from sessionReport.lines()
	try:
		with open("/etc/os-release", encoding="utf-8") as f:
			facts = dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
		yield "system: " + facts.get("PRETTY_NAME", "unknown").strip('"')
	except OSError:
		pass
	yield f"kernel: {os.uname().release}"
