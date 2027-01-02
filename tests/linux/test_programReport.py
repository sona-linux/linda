"""NVDA+F1 says all that can be found out about the program in front, for someone who writes an app module
for it: of one on the accessibility bus, and of one that tells screen readers nothing.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_programReport.py
"""

import subprocess
import sys
import time
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import APPS, DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
STARTUP_BOUND = 60.0
REPORT_BOUND = 30.0
SECTIONS = (
	"Program",
	"Toolkit",
	"Variables of the program",
	"Accessibility bus",
	"Window",
	"Window manager and screen",
	"Session",
)
GTK3 = "Fixture window"
PLAYER = "Plain player"


def report(desktop: DesktopSession, title: str) -> str:
	"""What NVDA+F1 puts in the log once the window named title has the focus."""
	desktop.expect(title, since=0, timeout=STARTUP_BOUND)
	time.sleep(2)
	desktop.press("Insert+F1")
	deadline = time.monotonic() + REPORT_BOUND
	while True:
		_, found, text = desktop.nvda.text("nvda.log").partition("Developer info for navigator object:\n")
		if found and "\nkernel: " in text:
			break
		assert time.monotonic() < deadline, desktop.nvda.describe()
		time.sleep(0.2)
	# For the one who reads a failed test.
	print(text.partition("\nkernel: ")[0])
	for section in SECTIONS:
		assert f"--- {section} ---" in text, text
	assert "could not be found out" not in text and "Nothing was found out" not in text, text
	assert "window manager: 'Metacity (Marco)'" in text, text
	assert "Session kind: " in text, text
	# Nothing in it names the person or the computer.
	report = text[text.index("--- Program ---") :].partition("\nkernel: ")[0]
	assert str(Path.home()) not in report and "WM_CLIENT_MACHINE" not in report, report
	return text


@pytest.mark.parametrize(
	("fixture", "title", "toolkit"),
	[
		("gtkFixture", GTK3, "GTK 3, version 3."),
		("qtFixture", "Qt fixture window", "Qt 6, version 6."),
	],
)
def test_aProgramOnTheBus(tmp_path: Path, fixture: str, title: str, toolkit: str):
	with DesktopSession(tmp_path / "desktop") as desktop:
		app = desktop.startApp(desktop.fixture(fixture), title=title)
		assert app.stdout.readline() == "ready\n"
		desktopSession.activate(title)
		desktop.startNVDA(SESSION_CONFIG)
		text = report(desktop, title)
		assert f"\n{toolkit}" in text, text
		assert f"process: {app.pid}\n" in text, text
		assert "on the bus as " in text, text
		assert " <- this object" in text, text
		assert "outline of the window" in text and f"frame, '{title}'" in text, text
		assert f"_NET_WM_NAME: '{title}'" in text, text
		if fixture == "qtFixture":
			assert "Qt's X11 platform plugin" in text and "platforms/libqxcb" in text, text


@pytest.mark.parametrize("options", [(), ("--without-process-id",)], ids=["", "withoutProcessID"])
def test_aProgramThatTellsNothing(tmp_path: Path, options: tuple[str, ...]):
	with DesktopSession(tmp_path / "desktop") as desktop:
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		app = subprocess.Popen(
			[
				sys.executable,
				str(APPS / "plainX11Window.py"),
				PLAYER,
				*options,
				"--password=hunter2",
				"hunter3",
			],
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			text=True,
			env={**desktopSession.os.environ, "JAVA_TOOL_OPTIONS": "-Dsecret=hunter4"},
		)
		desktop._apps.append(app)
		assert app.stdout.readline() == "ready\n"
		text = report(desktop, PLAYER)
		assert f"process: {app.pid}\n" in text, text
		assert "The program is not on the accessibility bus" in text, text
		assert "No toolkit is known by its libraries" in text, text
		assert "WM_CLASS: 'plainwindow, PlainWindow'" in text, text
		assert "map state: shown" in text and "WM_STATE: normal" in text, text
		# Nothing that may be a secret: an option's name alone, and only that the variable is set.
		assert f"names of options among them: {' '.join([*options, '--password'])}\n" in text, text
		assert "JAVA_TOOL_OPTIONS is set" in text, text
		assert "hunter" not in text, text
