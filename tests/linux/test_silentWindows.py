"""A window that tells screen readers nothing is read from the screen: its text after its title as it
opens, what a key changed after the key, and "unknown" where something changed that has no text.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_silentWindows.py
"""

import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import harness
import pytest
from desktopSession import APPS, DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
STARTUP_BOUND = 60.0
#: Seconds reading a window may take on a busy machine.
READ_BOUND = 20.0
#: Seconds after a key by which anything Linda says of it has been said.
SETTLE = 4.0
GTK3 = "Fixture window"
TITLE = "Silent program"
NO_TEXT = "No text found in this window"
#: The text of the windows of silentWindow.py, each line said by itself.
CONTROLS = ("Delete the old letters?", "Keep the letters", "Throw them away")
MENU = ("Start a new journey", "Continue the journey", "Choose the language")


def startSilent(desktop: DesktopSession, kind: str, title: str = TITLE) -> subprocess.Popen:
	process = subprocess.Popen(
		[sys.executable, str(APPS / "silentWindow.py"), kind, title],
		stdin=subprocess.PIPE,
		stdout=subprocess.PIPE,
		text=True,
	)
	desktop._apps.append(process)
	assert process.stdout.readline() == "ready\n"
	return process


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[DesktopSession]:
	"""A session in which Linda runs and a window she can read has the focus."""
	with DesktopSession(tmp_path / "desktop") as session:
		gtk3 = session.startApp(session.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		session.startNVDA(SESSION_CONFIG)
		session.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		time.sleep(2)
		yield session
		session.close()
		assert session.nvda.process.returncode == 0, session.nvda.describe()
		session.nvda.assertClean(logNames=("nvda.log",))


def open_(desktop: DesktopSession, kind: str, *said: str) -> None:
	"""Open a silent window and wait until its title, and said after it, have been spoken."""
	mark = desktop.mark()
	startSilent(desktop, kind)
	desktop.expect(TITLE, *said, since=mark, timeout=READ_BOUND)


def pressed(desktop: DesktopSession, key: str) -> str:
	"""Press key and give all that is said until Linda has had time to read."""
	mark = desktop.mark()
	desktop.press(key)
	time.sleep(SETTLE)
	return " | ".join(text for text in desktop.spokenSince(mark) if text)


def test_controlsAreReadAsTheyOpenAndAsTabMoves(desktop: DesktopSession):
	open_(desktop, "controls", *CONTROLS)
	said = pressed(desktop, "Tab")
	assert said == "Throw them away", said
	said = pressed(desktop, "Tab")
	assert said == "Keep the letters", said
	said = pressed(desktop, "Tab")
	assert said == "Throw them away", said


def test_wordsNextToIconsAreRead(desktop: DesktopSession):
	"""Of these buttons, which Java draws, both were read as "o"."""
	mark = desktop.mark()
	open_(desktop, "question", "Delete the old letters?")
	time.sleep(SETTLE)
	words = " ".join(text for text in desktop.spokenSince(mark) if text).split()
	assert "No" in words, words
	assert "Yes" in words, words
	said = pressed(desktop, "Tab")
	assert said == "No", said
	said = pressed(desktop, "Tab")
	assert said == "Yes", said


def test_theHighlightedLineOfAMenuIsRead(desktop: DesktopSession):
	"""The first line, highlighted as the menu opens, is read with the others: Tesseract left it out."""
	open_(desktop, "menu", *MENU)
	said = pressed(desktop, "Down")
	assert said == "Continue the journey", said
	said = pressed(desktop, "Down")
	assert said == "Choose the language", said
	said = pressed(desktop, "Up")
	assert said == "Continue the journey", said


def test_aMenuOfItsOwnIsReadAndThenWhatItBelongsTo(desktop: DesktopSession):
	open_(desktop, "popup", "More to do", "Nothing else")
	said = pressed(desktop, "Return")
	assert said == "Open the letter | Print the letter", said
	said = pressed(desktop, "End")
	assert said == "Print the letter", said
	said = pressed(desktop, "Home")
	assert said == "Open the letter", said
	said = pressed(desktop, "Escape")
	assert said == "More to do", said


def test_whatHasNoTextIsUnknown(desktop: DesktopSession):
	open_(desktop, "empty", NO_TEXT)
	assert pressed(desktop, "space") == "unknown"
	assert pressed(desktop, "Tab") == "unknown"
	assert pressed(desktop, "Down") == ""


def test_aWindowThatMovesIsReadOnlyAsItOpens(desktop: DesktopSession):
	open_(desktop, "moving", *MENU)
	assert pressed(desktop, "Down") == ""


def test_comingBackSaysTheTitleAlone(desktop: DesktopSession):
	open_(desktop, "menu", *MENU)
	pressed(desktop, "Down")
	subprocess.run(["wmctrl", "-F", "-a", GTK3], check=True)
	time.sleep(2)
	mark = desktop.mark()
	subprocess.run(["wmctrl", "-F", "-a", TITLE], check=True)
	desktop.expect(TITLE, since=mark)
	time.sleep(SETTLE)
	assert [text for text in desktop.spokenSince(mark) if text] == [TITLE]
	assert "Choose the language" in pressed(desktop, "Down")


def test_aWindowWithoutATitleIsNamedByItsProgram(desktop: DesktopSession):
	mark = desktop.mark()
	startSilent(desktop, "controls", "")
	# Its class, SilentWindow.py, as NVDA's pronunciation of names makes it.
	desktop.expect("Silent Window dot py", *CONTROLS, since=mark, timeout=READ_BOUND)


def test_theSettingSwitchesItOff(tmp_path: Path):
	config = tmp_path / "nvda.ini"
	config.write_text(SESSION_CONFIG.read_text() + "[tesseractOcr]\n\treadSilentWindows = False\n")
	with DesktopSession(tmp_path / "desktop") as desktop:
		startSilent(desktop, "controls")
		desktop.startNVDA(config)
		desktop.expect(TITLE, since=0, timeout=STARTUP_BOUND)
		mark = desktop.mark()
		time.sleep(SETTLE)
		assert pressed(desktop, "Tab") == ""
		assert not [text for text in desktop.spokenSince(mark) if text]


def test_withoutTesseractItSaysWhyOnce(tmp_path: Path):
	with DesktopSession(tmp_path / "desktop") as desktop:
		startSilent(desktop, "controls")
		desktop.startNVDA(SESSION_CONFIG, env={"LINDA_TESSERACT": "/nowhere/tesseract"})
		desktop.expect(TITLE, since=0, timeout=STARTUP_BOUND)
		desktop.expect("This window cannot be read. …", since=0, timeout=READ_BOUND)
		assert pressed(desktop, "Tab") == "unknown"
		mark = desktop.mark()
		startSilent(desktop, "controls", "Another program")
		desktop.expect("Another program", since=mark)
		time.sleep(SETTLE)
		assert not [text for text in desktop.spokenSince(mark) if "cannot be read" in text]
