# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Reading from the screen what is in a window that says nothing of itself through AT-SPI.

NVDAObjects.X11.X11Window gives such a window the focus and says its title, and nothing in it can be
asked for. On Windows NVDA can read what many such programs draw through its display model. X has nothing
like it, so the text is recognized with Tesseract here:

- all of the window, once, as it first gets the focus;
- after a key that may move in the window, as Tab, an arrow or Enter may, the part of it that the key
  changed. That is where a program shows what is chosen: a button's focus ring, a menu's highlighted line.

What a key changed is the difference between the window as it stood before the key and as it stands once it
has come to rest. A move takes the highlight from one place and puts it on another, and both have
changed: the one that has become plainer is left out, and so is the place read last. The text of a place
that has only got a highlight or a frame is known from the reading of all of the window, where Tesseract
has more to go by than one button. A change with no text in it is said as unknown, as an object with no
role is. A window that does not come to rest after a key, as a film or a game with moving pictures,
is not read then: what the key did cannot be told from what moves by itself.

The screen is read and recognized on a thread for each look. A newer look, or the focus leaving the window,
ends the older one. Nothing about the keys is kept or logged.
"""

import queue
import re
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache

import config
from locationHelper import RectLTRB
from logHandler import log

from . import tesseract, textPicture, x11Windows

#: The pixels, across and down, of the cells two pictures of a window are compared by. They are low, as the
#: lines of a menu touch, and the edge of one must not take much of the next.
CELL_WIDTH, CELL_HEIGHT = 8, 4
#: How many cells apart two changes may be, across and down, to be one: a word's gaps are wider than those
#: between the lines of a menu.
REACH_ACROSS, REACH_DOWN = 2, 2
#: The most cells, across and down, of a change that is no more than a blinking text cursor.
CURSOR_ACROSS, CURSOR_DOWN = 2, 8
#: Seconds between two pictures of a window that is waited for to come to rest.
REST_INTERVAL = 0.25
#: Seconds a window is waited for to come to rest after a key.
REST_AFTER_KEY = 2.0
#: Seconds a window is waited for to come to rest, and to have text, as it opens: a program may map its
#: window some time before it draws in it.
REST_AS_OPENED = 4.0
#: The share of the window that a change is at least, for all of the window to be read again.
WHOLE_SHARE = 0.5
#: The pixels of plain background put round what is recognized: Tesseract reads text at an image's edge
#: badly, and what is really round a change is cut text, which it reads as signs.
MARGIN = 12
#: How sure of a word, in percent, Tesseract is at least, for the word to be said: it takes parts of
#: pictures for letters, and is not sure of them.
LEAST_CONFIDENCE = 50
#: How many times as large a picture is made for Tesseract, and whether crisp rather than smooth; the next
#: when no text is found with the one before. The first reads the small text of windows best, but may find
#: nothing in a menu of two short lines, which the other then reads.
ENLARGEMENTS = ((2, True), (4, False))
#: The least pixels, across and down, of a part of a window that has a background of its own, as the
#: highlighted line of a menu has.
LEAST_PATCH_WIDTH, LEAST_PATCH_HEIGHT = 32, 12
#: How many such parts, the largest first, are looked for in a window.
MOST_PATCHES = 30
#: The pixels, across and down, next to a place's edge where a frame may be that says it is chosen.
FRAME_WIDTH, FRAME_HEIGHT = 12, 8
#: How many pixels of a text may look otherwise in other colours, for it to be the same text.
MOST_OTHER_PIXELS = 3
#: How many times as much there is of a menu's background as of its highlight, for them to be told apart.
CLEARLY_MORE = 1.1
#: The most pixels, across, of a text cursor.
TEXT_CURSOR_WIDTH = 2
#: What lines that touch a text are recognized as.
_LINE_SIGNS = "|[]{}_~"
#: What a line by itself is recognized as, or a text cursor.
_STROKES = {"I", "l"}
#: How many windows are remembered as read, so that coming back to one says its title alone.
REMEMBERED_WINDOWS = 100

_Cell = tuple[int, int]
#: A place of cells: its first column and row, and the ones after its last.
_Place = tuple[int, int, int, int]
#: A line of text: its words, and where each is on the screen.
_Line = list[tuple[str, RectLTRB]]


@dataclass(frozen=True)
class _Picture:
	"""A window's part of the screen, popup menus of its program included: where it is, and its pixels,
	four bytes each in the order blue, green, red and one unused."""

	area: RectLTRB
	popups: tuple[RectLTRB, ...]
	pixels: bytes


@dataclass
class _Look:
	"""One look at a window; ended by setting cancelled."""

	windowId: int
	#: Whether all of the window is to be read, as when it opens.
	isFirst: bool
	#: Whether a key that asks for the next control was pressed, after which something is always said.
	isTab: bool = False
	cancelled: threading.Event = field(default_factory=threading.Event)


_lock = threading.Lock()
_look: _Look | None = None
#: The window with the focus, as it stood when it was last looked at.
_before: _Picture | None = None
#: The parts of that window read last, in the screen's coordinates.
_lastRead: list[RectLTRB] = []
#: That window as all of it was read last, and what was read.
_lastWhole: tuple[_Picture, list[_Line]] | None = None
_readWindows: deque[int] = deque(maxlen=REMEMBERED_WINDOWS)
_isRegistered = False
_hasSaidWhyNot = False


def isEnabled() -> bool:
	return config.conf["tesseractOcr"]["readSilentWindows"]


def gainedFocus(windowId: int) -> None:
	"""The window, which offers nothing through AT-SPI, has the focus, and its title is being said."""
	global _isRegistered, _before, _lastRead, _lastWhole
	if not _isRegistered:
		import inputCore

		inputCore.decide_executeGesture.register(_onGesture)
		_isRegistered = True
	_cancel()
	with _lock:
		_before, _lastRead, _lastWhole = None, [], None
	if isEnabled():
		_start(_Look(windowId, isFirst=windowId not in _readWindows))


def lostFocus() -> None:
	_cancel()


def _onGesture(gesture) -> bool:
	"""Look at the window again after a key that may move in it. Never holds the key back."""
	from keyboardHandler import KeyboardInputGesture

	if not isinstance(gesture, KeyboardInputGesture) or gesture.isModifier or not isEnabled():
		return True
	import api
	import winUser
	from NVDAObjects.X11 import X11Window

	focus = api.getFocusObject()
	if not isinstance(focus, X11Window) or "NVDA" in gesture.modifierNames:
		return True
	if gesture.isCharacter and gesture.vkCode != winUser.VK_SPACE:
		# What is typed is said as it is typed.
		return True
	_cancel()
	_start(
		_Look(
			focus.windowId,
			isFirst=focus.windowId not in _readWindows,
			isTab=gesture.vkCode == winUser.VK_TAB,
		)
	)
	return True


def _cancel() -> None:
	global _look
	with _lock:
		look, _look = _look, None
	if look is not None:
		look.cancelled.set()


def _start(look: _Look) -> None:
	global _look
	with _lock:
		_look = look
	threading.Thread(target=_run, args=(look,), name="silentWindow", daemon=True).start()


def _run(look: _Look) -> None:
	try:
		text = _read(look)
	except Exception:  # noqa: BLE001
		log.debugWarning("Silent window: it could not be read from the screen", exc_info=True)
		# Translators: Reported when recognition (e.g. OCR) fails.
		text = _("Recognition failed")
	if text:
		import queueHandler

		queueHandler.queueFunction(queueHandler.eventQueue, _say, look, text)


def _say(look: _Look, text: str) -> None:
	"""On the main thread: say what a look found, unless it has been ended meanwhile. Each line is said by
	itself, as the lines of a menu or the names of buttons run into each other otherwise."""
	import braille
	import speech

	if look.cancelled.is_set():
		return
	lines = text.splitlines()
	for line in lines:
		speech.speakMessage(line)
	braille.handler.message(" ".join(lines))


def _read(look: _Look) -> str | None:
	"""What is to be said of the window, or None for nothing."""
	from . import sessionLock

	if sessionLock.isLocked():
		return None
	if look.isFirst:
		return _readOpened(look)
	with _lock:
		before = _before
	picture, isAtRest = _pictureAtRest(look, REST_AFTER_KEY)
	if picture is None or look.cancelled.is_set():
		return None
	nothingToTell = _("unknown") if look.isTab else None
	if not isAtRest or before is None or (before.area != picture.area and before.popups == picture.popups):
		# It moves by itself, or there is nothing to compare it with, as when a window read before has the
		# focus again or has another size.
		_remember(look, picture, [])
		return nothingToTell
	with _lock:
		lastRead, lastWhole = list(_lastRead), _lastWhole
	parts = _changedParts(before, picture, lastRead)
	if not parts:
		_remember(look, picture, lastRead)
		return nothingToTell if parts is None else _("unknown")
	if tesseract.getUnavailableReason():
		_remember(look, picture, parts)
		return _("unknown")
	if sum(_size(part) for part in parts) >= WHOLE_SHARE * _size(picture.area):
		parts = [picture.area]
	known = [_knownLines(part, picture, lastWhole) for part in parts]
	unknown = [part for part, lines in zip(parts, known, strict=True) if not lines]
	lines = [line for lines in known for line in lines]
	if unknown:
		found = _recognize(look, picture, unknown)
		if found is None:
			return None
		lines += found
	if parts == [picture.area]:
		_remember(look, picture, [], lines)
	else:
		_remember(look, picture, parts)
	return _textOf(lines) or _("unknown")


def _readOpened(look: _Look) -> str | None:
	"""All the text of a window that has just opened, or why there is none."""
	global _hasSaidWhyNot
	if reason := tesseract.getUnavailableReason():
		picture = _takePicture(look.windowId)
		if picture is not None and not look.cancelled.is_set():
			_remember(look, picture, [])
			_readWindows.append(look.windowId)
		if _hasSaidWhyNot:
			return None
		_hasSaidWhyNot = True
		# Translators: Said of a window whose program gives no information to screen readers, when its text
		# cannot be recognized either. {reason} says why, such as that Tesseract is not installed.
		return _("This window cannot be read. {reason}").format(reason=reason)
	deadline = time.monotonic() + REST_AS_OPENED
	recognized: bytes | None = None
	while True:
		picture, _isAtRest = _pictureAtRest(look, max(REST_INTERVAL, deadline - time.monotonic()))
		if picture is None or look.cancelled.is_set():
			return None
		lines: list[_Line] = []
		if picture.pixels != recognized:
			recognized = picture.pixels
			found = _recognize(look, picture, [picture.area])
			if found is None:
				return None
			lines = found
		if (text := _textOf(lines)) or time.monotonic() >= deadline:
			_remember(look, picture, [], lines)
			_readWindows.append(look.windowId)
			# Translators: Said of a window whose program gives no information to screen readers, when no
			# text was recognized in it.
			return text or _("No text found in this window")


def _remember(
	look: _Look,
	picture: _Picture,
	parts: list[RectLTRB],
	wholeText: list[_Line] | None = None,
) -> None:
	global _before, _lastRead, _lastWhole
	with _lock:
		if _look is look:
			_before, _lastRead = picture, parts
			if wholeText is not None:
				_lastWhole = picture, wholeText


def _pictureAtRest(look: _Look, limit: float) -> tuple[_Picture | None, bool]:
	"""A picture of the window once two in a row are alike, and whether that came about within limit
	seconds; no picture when the window has gone or the look was ended."""
	deadline = time.monotonic() + limit
	previous: _Picture | None = None
	while True:
		if look.cancelled.wait(REST_INTERVAL):
			return None, False
		picture = _takePicture(look.windowId)
		if picture is None:
			return None, False
		if (
			previous is not None
			and previous.area == picture.area
			and previous.popups == picture.popups
			and not _groups(_changedCells(previous, picture))
		):
			return picture, True
		if time.monotonic() >= deadline:
			return picture, False
		previous = picture


def _takePicture(windowId: int) -> _Picture | None:
	from .screenBitmap import ScreenBitmap

	location = x11Windows.location(windowId)
	if location is None:
		return None
	left, top, width, height = location
	if width <= 0 or height <= 0:
		return None
	window = RectLTRB(left, top, left + width, top + height)
	popups = tuple(RectLTRB(x, y, x + w, y + h) for x, y, w, h in x11Windows.popups(windowId))
	area = RectLTRB.fromCollection(window, *popups) if popups else window
	width, height = area.right - area.left, area.bottom - area.top
	pixels = ScreenBitmap(width, height).capturePixels(area.left, area.top, width, height)
	return _Picture(area, popups, bytes(pixels))


def _ofOneArea(one: _Picture, other: _Picture) -> tuple[_Picture, _Picture]:
	"""The two pictures, each cut to the area that both show."""
	if one.area == other.area:
		return one, other
	(left, top, right, bottom), (left2, top2, right2, bottom2) = one.area, other.area
	area = RectLTRB(max(left, left2), max(top, top2), min(right, right2), min(bottom, bottom2))
	first, second = (_Picture(area, p.popups, b"".join(_rows(p, area))) for p in (one, other))
	return first, second


def _size(rect: RectLTRB) -> int:
	return (rect.right - rect.left) * (rect.bottom - rect.top)


def _changedCells(before: _Picture, after: _Picture) -> set[_Cell]:
	"""The cells, by column and row, that differ between two pictures of the same area."""
	stride = (after.area.right - after.area.left) * 4
	step = CELL_WIDTH * 4
	old, new = memoryview(before.pixels), memoryview(after.pixels)
	cells: set[_Cell] = set()
	for y, start in enumerate(range(0, len(new), stride)):
		oldLine, newLine = old[start : start + stride], new[start : start + stride]
		if oldLine == newLine:
			continue
		row = y // CELL_HEIGHT
		for column, x in enumerate(range(0, stride, step)):
			if (column, row) not in cells and oldLine[x : x + step] != newLine[x : x + step]:
				cells.add((column, row))
	return cells


def _groups(cells: Iterable[_Cell]) -> list[_Place]:
	"""The changes that cells make up, top first. A change as small as a text cursor is none."""
	left = set(cells)
	groups = []
	while left:
		waiting = [left.pop()]
		members = []
		while waiting:
			column, row = waiting.pop()
			members.append((column, row))
			for near in [
				(column + across, row + down)
				for across in range(-REACH_ACROSS, REACH_ACROSS + 1)
				for down in range(-REACH_DOWN, REACH_DOWN + 1)
			]:
				if near in left:
					left.remove(near)
					waiting.append(near)
		columns = [column for column, _row in members]
		rows = [row for _column, row in members]
		group = min(columns), min(rows), max(columns) + 1, max(rows) + 1
		if group[2] - group[0] > CURSOR_ACROSS or group[3] - group[1] > CURSOR_DOWN:
			groups.append(group)
	return sorted(groups, key=lambda group: (group[1], group[0]))


def _changedParts(
	before: _Picture,
	after: _Picture,
	lastRead: list[RectLTRB],
) -> list[RectLTRB] | None:
	"""The parts of the screen to read after a key: a menu that opened, or else what changed, without the
	places that a move has left. None if nothing has changed."""
	opened = [popup for popup in after.popups if popup not in before.popups]
	if opened:
		return opened
	# A menu that reached beyond the window made the picture larger.
	before, after = _ofOneArea(before, after)
	area = after.area
	changed = _changedCells(before, after)
	if not _groups(changed):
		return None
	# Where a menu was is what was there before it. A cell may be in it with its last pixels alone.
	closed = [
		RectLTRB(left - CELL_WIDTH + 1, top - CELL_HEIGHT + 1, right, bottom)
		for left, top, right, bottom in before.popups
		if (left, top, right, bottom) not in after.popups
	]
	changed = {cell for cell in changed if not _isWithin(cell, area, closed)}
	if len(changed) * CELL_WIDTH * CELL_HEIGHT >= WHOLE_SHARE * _size(area):
		return [area]
	cells = changed - _cellsLeft(before, after, changed)
	if closed and not cells:
		# Nothing shows where the focus is back, but what the menu belongs to has changed.
		cells = changed
	groups = _groups(cell for cell in cells if not _isWithin(cell, area, lastRead)) or _groups(cells)
	# The edge of a place left may be a strip of a cell's height: it is a change of its own only alone.
	groups = [group for group in groups if group[3] - group[1] > 1] or groups
	return [_toScreen(group, area) for group in groups]


def _cellsLeft(before: _Picture, after: _Picture, changed: set[_Cell]) -> set[_Cell]:
	"""The changed cells in the places that a move has left, when another place has been reached: where a
	highlight or a frame was and is no more, and the window's background, or a plain one, is seen again."""
	stride = (after.area.right - after.area.left) * 4
	plain = _commonest(after.pixels, CELL_WIDTH)

	@cache
	def colours() -> Counter[bytes]:
		return _colours(before.pixels, CELL_WIDTH) + _colours(after.pixels, CELL_WIDTH)

	def startOf(cell: _Cell) -> int:
		return cell[1] * CELL_HEIGHT * stride + cell[0] * CELL_WIDTH * 4

	def plainness(picture: _Picture, cell: _Cell) -> int:
		start = startOf(cell)
		width = min(CELL_WIDTH * 4, stride - cell[0] * CELL_WIDTH * 4)
		rows = [picture.pixels[y : y + width] for y in range(start, start + CELL_HEIGHT * stride, stride)]
		if any(row != row[:4] * (len(row) // 4) for row in rows):
			return 0
		if any(row and row != rows[0] for row in rows):
			# The rows of a button that is shaded from its top to its bottom.
			return 1
		return 3 if rows[0][:4] == plain else 2

	gain: dict[_Cell, int] = {}
	#: The cells that had one colour and have another, neither of them the window's background.
	recoloured: dict[_Cell, tuple[bytes, bytes]] = {}
	for cell in changed:
		was, now = plainness(before, cell), plainness(after, cell)
		gain[cell] = was - now
		if was == now == 2:
			start = startOf(cell)
			recoloured[cell] = before.pixels[start : start + 4], after.pixels[start : start + 4]
	swaps = Counter(recoloured.values())
	for cell, (old, new) in recoloured.items():
		if (new, old) in swaps:
			# One place has the colour that another had, as in a white menu on a grey window. The menu's
			# own background is the one there is clearly more of; if neither is, both places are read.
			if colours()[old] > CLEARLY_MORE * colours()[new]:
				gain[cell] = 1
			elif colours()[new] > CLEARLY_MORE * colours()[old]:
				gain[cell] = -1
	gained = {cell for cell in changed if gain[cell] > 0}
	lost = {cell for cell in changed if gain[cell] < 0}

	def cellsIn(places: Iterable[_Place], around: int = 0) -> set[_Cell]:
		return {
			(x, y)
			for x, y in changed
			for x0, y0, x1, y1 in places
			if x0 - around <= x < x1 + around and y0 - around <= y < y1 + around
		}

	# Two lines of a menu next to each other are one change, in which one was left and one reached. The
	# cells next to the one left may be as plain as before, as they have an edge in them that stays.
	reached = cellsIn(_groups(gained))
	left = cellsIn(_groups(lost), around=1) - reached
	# Two buttons are two changes, and of a small one few cells may tell.
	places = [cellsIn([place]) for place in _groups(changed)]
	isReached = [bool(cells & reached) or len(cells & gained) > len(cells & lost) for cells in places]
	for cells, isThis in zip(places, isReached, strict=True):
		if isThis or len(cells & lost) <= len(cells & gained):
			continue
		columns, rows = zip(*cells, strict=True)
		place = min(columns), min(rows), max(columns) + 1, max(rows) + 1
		if any(isReached) or _hasSameText(before, after, _toScreen(place, after.area)):
			left |= cells
		else:
			# Nothing was left here: it is another text, with more plain background round it.
			left -= cells
	return left


def _toScreen(place: _Place, area: RectLTRB) -> RectLTRB:
	"""Where the cells of a place of a picture are on the screen."""
	left, top, right, bottom = place
	return RectLTRB(
		area.left + left * CELL_WIDTH,
		area.top + top * CELL_HEIGHT,
		min(area.left + right * CELL_WIDTH, area.right),
		min(area.top + bottom * CELL_HEIGHT, area.bottom),
	)


def _colours(pixels: bytes, step: int) -> Counter[bytes]:
	"""How often each colour is there among each step-th pixel."""
	return Counter(pixels[x : x + 4] for x in range(0, len(pixels), 4 * step))


def _commonest(pixels: bytes, step: int = 1) -> bytes:
	"""The commonest colour among each step-th pixel."""
	return _colours(pixels, step).most_common(1)[0][0]


def _rows(picture: _Picture, part: RectLTRB) -> list[bytes]:
	"""The pixels of a part of a picture, row by row."""
	stride = (picture.area.right - picture.area.left) * 4
	first, end = (part.left - picture.area.left) * 4, (part.right - picture.area.left) * 4
	return [
		picture.pixels[y * stride + first : y * stride + end]
		for y in range(part.top - picture.area.top, part.bottom - picture.area.top)
	]


def _knownLines(part: RectLTRB, picture: _Picture, whole: tuple[_Picture, list[_Line]] | None) -> list[_Line]:
	"""What was read in a part when all of the window was, if the part has the same in it still, be it in
	other colours or in a frame; otherwise nothing."""
	if whole is None or whole[0].area != picture.area or part == picture.area:
		return []
	if not _hasSameText(whole[0], picture, part):
		return []
	lines = ([word for word in line if _isMiddleIn(word[1], [part])] for line in whole[1])
	return [line for line in lines if line]


def _hasSameText(one: _Picture, other: _Picture, part: RectLTRB) -> bool:
	"""Whether the same is in a part of two pictures of one area, be it in other colours, in a frame, or with
	a text cursor in it."""
	down = min(FRAME_HEIGHT, (part.bottom - part.top) // 4)
	inner = RectLTRB(part.left + FRAME_WIDTH, part.top + down, part.right - FRAME_WIDTH, part.bottom - down)
	width, height = inner.right - inner.left, inner.bottom - inner.top
	if width <= 0:
		return False
	different = _shape(one, inner) ^ _shape(other, inner)
	if different.bit_count() <= MOST_OTHER_PIXELS:
		return True
	pixels = different.to_bytes(width * height, "big")
	columns = {match.start() % width for match in re.finditer(rb"[^\0]", pixels)}
	return max(columns) - min(columns) < TEXT_CURSOR_WIDTH


def _shape(picture: _Picture, part: RectLTRB) -> int:
	"""Which pixels of a part differ from its background by more than half of what any does, as the bits of
	a number: the same for a text whatever its colours are, smoothed edges included."""
	pixels = b"".join(_rows(picture, part))
	shape = 0
	for channel, background in enumerate(_commonest(pixels)[:3]):
		values = pixels[channel::4]
		furthest = max(abs(value - background) for value in set(values))
		isText = bytes(abs(value - background) * 2 > furthest for value in range(256))
		# A byte of 0 or 1 for each pixel, so that a bit is one pixel.
		shape |= int.from_bytes(values.translate(isText), "big")
	return shape


def _isWithin(cell: _Cell, area: RectLTRB, parts: list[RectLTRB]) -> bool:
	x, y = area.left + cell[0] * CELL_WIDTH, area.top + cell[1] * CELL_HEIGHT
	return any(part.left <= x < part.right and part.top <= y < part.bottom for part in parts)


def _recognize(look: _Look, picture: _Picture, parts: list[RectLTRB]) -> list[_Line] | None:
	"""The text in parts of a picture, by the lines of the screen; None when the look was ended."""
	around = RectLTRB.fromCollection(*parts)
	width, height = around.right - around.left, around.bottom - around.top
	rows = _rows(picture, around)
	plain = _commonest(b"".join(rows), CELL_WIDTH)
	rows = textPicture.withTextAlone(_withOneBackground(rows, plain), plain)
	side, width, height = plain * MARGIN, width + 2 * MARGIN, height + 2 * MARGIN
	pixels = bytearray(plain * width * MARGIN)
	for row in rows:
		pixels += side + row + side
	pixels += plain * width * MARGIN
	area = RectLTRB(around.left - MARGIN, around.top - MARGIN, around.right + MARGIN, around.bottom + MARGIN)
	for enlargement, isCrisp in ENLARGEMENTS:
		lines = _recognizePixels(look, pixels, area, enlargement, isCrisp)
		if lines is None:
			return None
		lines = [[word for word in line if _isMiddleIn(word[1], parts)] for line in lines]
		if _textOf(lines):
			break
	return [line for line in lines if line]


def _recognizePixels(
	look: _Look, pixels: bytearray, area: RectLTRB, enlargement: float, isCrisp: bool
) -> list[_Line] | None:
	"""The text in the pixels of an area of the screen; None when the look was ended."""
	from contentRecog import RecogImageInfo
	from contentRecog.tesseractOcr import TesseractOcr

	from . import screenBitmap

	width, height = area.right - area.left, area.bottom - area.top
	recognizer = TesseractOcr(isSparse=True, leastConfidence=LEAST_CONFIDENCE, enlargement=enlargement)
	info = RecogImageInfo.createFromRecognizer(area.left, area.top, width, height, recognizer)
	results: queue.SimpleQueue = queue.SimpleQueue()
	recognizer.recognize(
		screenBitmap.toPixelArray(pixels, width, height, info.recogWidth, info.recogHeight, isCrisp),
		info,
		results.put,
	)
	while True:
		if look.cancelled.is_set():
			recognizer.cancel()
			return None
		try:
			result = results.get(timeout=0.1)
			break
		except queue.Empty:
			continue
	if isinstance(result, Exception):
		raise result
	return [[(word["text"], _whereIs(word, info)) for word in words] for words in result.data]


def _textOf(lines: list[_Line]) -> str:
	"""What is said of lines of text: each without the signs before and after it that lines round it were
	recognized as, and none that is nothing but signs or one stroke, as pictures are recognized."""
	texts = []
	for line in lines:
		words = [word.strip(_LINE_SIGNS) for word, _where in line]
		isText = [any(character.isalnum() for character in word) for word in words]
		if not any(isText):
			continue
		text = " ".join(words[isText.index(True) : len(words) - isText[::-1].index(True)])
		if text not in _STROKES:
			texts.append(text)
	return "\n".join(texts)


def _withOneBackground(rows: list[bytes], plain: bytes) -> list[bytes]:
	"""The rows of a picture with its plain background also in the parts that have another one, such as the
	highlighted line of a menu. Tesseract takes such a part for a picture, and leaves its text out: it was
	the chosen line of a menu that was not read."""
	width = len(rows[0]) // 4
	step = CELL_WIDTH * 4
	colours: dict[_Cell, bytes] = {}
	for top in range(0, len(rows) - CELL_HEIGHT + 1, CELL_HEIGHT):
		first, *others = rows[top : top + CELL_HEIGHT]
		others = [row for row in others if row != first]
		for column in range(width // CELL_WIDTH):
			start, end = column * step, (column + 1) * step
			piece = first[start:end]
			if piece == piece[:4] * CELL_WIDTH and all(row[start:end] == piece for row in others):
				colours[column, top // CELL_HEIGHT] = piece[:4]
	byColour: dict[bytes, set[_Cell]] = defaultdict(set)
	for cell, colour in colours.items():
		if colour != plain:
			byColour[colour].add(cell)
	patches = []
	for colour, cells in byColour.items():
		for left, top, right, bottom in _groups(cells):
			across, down = right - left, bottom - top
			if across * CELL_WIDTH >= LEAST_PATCH_WIDTH and down * CELL_HEIGHT >= LEAST_PATCH_HEIGHT:
				patches.append((across * down, colour, (left, top, right, bottom)))
	patches.sort(key=lambda patch: patch[0], reverse=True)

	def isOf(colour: bytes, x: int, y: int) -> bool:
		return 0 <= x < width and 0 <= y < len(rows) and rows[y][x * 4 : x * 4 + 4] == colour

	evened = [bytearray(row) for row in rows]
	for size, colour, (left, top, right, bottom) in patches[:MOST_PATCHES]:
		found = [colours.get((x, y)) for y in range(top, bottom) for x in range(left, right)]
		own, mixed = found.count(colour), found.count(None)
		# It is the background of something only when there is more than itself in it, and little that is
		# the background of something else, as in the corner that two bars make round a page.
		if mixed < 3 or own * 4 < size or (size - own - mixed) * 20 > size:
			continue
		left, right = left * CELL_WIDTH, right * CELL_WIDTH
		top, bottom = top * CELL_HEIGHT, bottom * CELL_HEIGHT
		# Its edges are seldom those of cells.
		for _step in range(CELL_HEIGHT):
			top -= isOf(colour, left, top - 1) or isOf(colour, right - 1, top - 1)
			bottom += isOf(colour, left, bottom) or isOf(colour, right - 1, bottom)
		for _step in range(CELL_WIDTH):
			left -= isOf(colour, left - 1, top) or isOf(colour, left - 1, bottom - 1)
			right += isOf(colour, right, top) or isOf(colour, right, bottom - 1)
		tables = _toBackground(colour, plain)
		for y in range(top, bottom):
			for channel, table in enumerate(tables):
				part = slice(left * 4 + channel, right * 4, 4)
				evened[y][part] = rows[y][part].translate(table)
	return [bytes(row) for row in evened]


def _toBackground(colour: bytes, plain: bytes) -> list[bytes]:
	"""For blue, green and red, what each value becomes when colour becomes plain, and what is furthest from
	colour becomes furthest from plain."""
	isDark = sum(plain[:3]) < 3 * 128
	tables = []
	for own, new in zip(colour[:3], plain[:3], strict=True):
		reach, room = max(own, 255 - own), (255 if isDark else 0) - new
		tables.append(bytes(round(new + room * abs(value - own) / reach) for value in range(256)))
	return tables


def _whereIs(word: dict, info) -> RectLTRB:
	"""Where a recognized word is on the screen."""
	return RectLTRB(
		info.convertXToScreen(word["x"]),
		info.convertYToScreen(word["y"]),
		info.convertXToScreen(word["x"] + word["width"]),
		info.convertYToScreen(word["y"] + word["height"]),
	)


def _isMiddleIn(word: RectLTRB, parts: list[RectLTRB]) -> bool:
	"""Whether the middle of a word is in one of the parts."""
	x, y = (word.left + word.right) / 2, (word.top + word.bottom) / 2
	return any(part.left <= x < part.right and part.top <= y < part.bottom for part in parts)
