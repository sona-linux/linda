# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Taking out of a picture of a window what is no text, before its text is recognized.

Tesseract is made for printed pages. In a window it takes the frame of a button for letters, reads an icon
together with the word next to it, and leaves out what it makes no sense of: "No" and "Yes" with a round
icon before them and a line under their first letter came out as "o".

The picture is taken apart into the connected shapes that stand out from its background. Frames, lines,
icons, the patterns of scroll bars and the lines under letters are known by their form, and get the
background's colour. The rules are strict, as a frame that stays costs less than a letter that goes.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property

#: How much a pixel differs from the background, in one of its colours, to stand out from it.
CONTRAST = 48
#: The pixels from the edges of a frame that are the frame, and the same at its corners, which are round.
EDGE, CORNER = 2, 8
#: The least pixels, across and down, of a frame.
LEAST_FRAME = 24, 12
#: The least length and the most thickness of a line that separates parts of a window. A dash is shorter.
LEAST_LINE, MOST_LINE_THICKNESS = 80, 3
#: The least and the most pixels, across and down, of an icon. The dot of a large letter is smaller.
LEAST_ICON, MOST_ICON = 14, 64
#: The least pixels inside an icon by which its colours are judged, and the most of them, as a share, that
#: have the same colour. The inside of a letter has one colour.
LEAST_INSIDE, MOST_OF_ONE_COLOUR = 12, 0.35
#: The least and the most pixels of the line under a letter that is pressed with Alt.
LEAST_UNDERLINE, MOST_UNDERLINE = 5, 40
#: A dotted line, as round the control that has the focus: the same dot and gap again and again.
_DOTTED_ACROSS = re.compile(rb"(?<!\x01)(\x01{1,2}\x00{1,2})\1{7,}(?:\x01{1,2}(?!\x01))?")
_DOTTED_DOWN = re.compile(rb"(?<!\x01)(\x01{1,2}\x00{1,2})\1{4,}(?:\x01{1,2}(?!\x01))?")
_RUN = re.compile(rb"\x01+")

#: Pixels next to each other in one row: the row, the first column and the one after the last.
_Run = tuple[int, int, int]


@dataclass(frozen=True)
class _Shape:
	"""Pixels that stand out and touch each other."""

	runs: list[_Run]

	@cached_property
	def left(self) -> int:
		return min(first for _y, first, _end in self.runs)

	@cached_property
	def right(self) -> int:
		return max(end for _y, _first, end in self.runs)

	@property
	def top(self) -> int:
		return self.runs[0][0]

	@property
	def bottom(self) -> int:
		return self.runs[-1][0] + 1

	@property
	def width(self) -> int:
		return self.right - self.left

	@property
	def height(self) -> int:
		return self.bottom - self.top

	@cached_property
	def size(self) -> int:
		return sum(end - first for _y, first, end in self.runs)

	def isAround(self, other: "_Shape") -> bool:
		return (
			self.left < other.left
			and self.top < other.top
			and other.right < self.right
			and other.bottom < self.bottom
		)


def withTextAlone(rows: list[bytes], background: bytes) -> list[bytes]:
	"""The rows of a picture, four bytes a pixel in the order blue, green, red and one unused, with what is
	no text in the background's colour."""
	width = len(rows[0]) // 4
	mask = _standingOut(rows, background)
	gone = _dottedLines(mask, width)
	_clear(mask, width, gone)
	shapes = _shapes(mask, width)
	for shape in shapes:
		if _isFrame(shape, shapes):
			gone += _edgesOf(shape)
		elif _isLine(shape) or _isPattern(shape) or _isIcon(shape, rows) or _isUnderline(shape, shapes):
			gone += shape.runs
	if not gone:
		return rows
	_clear(mask, width, gone)
	cleaned = [bytearray(row) for row in rows]
	for y, first, end in gone:
		# Round it too, where it is smoothed, but not where something else is.
		for row in range(max(0, y - 1), min(len(rows), y + 2)):
			for x in range(max(0, first - 1), min(width, end + 1)):
				if not mask[row * width + x]:
					cleaned[row][x * 4 : x * 4 + 4] = background
	return [bytes(row) for row in cleaned]


def _standingOut(rows: list[bytes], background: bytes) -> bytearray:
	"""One byte for each pixel: 1 where it stands out from the background."""
	pixels = b"".join(rows)
	found = 0
	for channel in range(3):
		table = bytes(abs(value - background[channel]) >= CONTRAST for value in range(256))
		found |= int.from_bytes(pixels[channel::4].translate(table), "big")
	return bytearray(found.to_bytes(len(pixels) // 4, "big"))


def _clear(mask: bytearray, width: int, runs: list[_Run]) -> None:
	for y, first, end in runs:
		mask[y * width + first : y * width + end] = bytes(end - first)


def _dottedLines(mask: bytearray, width: int) -> list[_Run]:
	"""The dotted lines across, and those down from or up to an end of one."""
	found: list[_Run] = []
	ends: set[int] = set()
	for start in range(0, len(mask), width):
		for line in _DOTTED_ACROSS.finditer(mask, start, start + width):
			beside = sum(
				mask[line.start() + step : line.end() + step].count(1)
				for step in (-width, width)
				if 0 <= start + step < len(mask)
			)
			if beside * 4 > line.end() - line.start():
				# A row of the strokes of letters.
				continue
			first, end = line.start() - start, line.end() - start
			found.append((start // width, first, end))
			for x in (first, end):
				ends.update(range(max(0, x - 4), min(width, x + 4)))
	for x in ends:
		for line in _DOTTED_DOWN.finditer(bytes(mask[x::width])):
			found += [(y, x, x + 1) for y in range(line.start(), line.end())]
	return found


def _shapes(mask: bytearray, width: int) -> list[_Shape]:
	#: For each run, a run found earlier that it is connected with, or itself.
	earlier: list[int] = []
	runs: list[_Run] = []

	def firstOf(run: int) -> int:
		while earlier[run] != run:
			earlier[run] = earlier[earlier[run]]
			run = earlier[run]
		return run

	above = range(0)
	for start in range(0, len(mask), width):
		row = range(len(runs), len(runs))
		first = above.start
		for match in _RUN.finditer(mask, start, start + width):
			run = len(runs)
			left, right = match.start() - start, match.end() - start
			runs.append((start // width, left, right))
			earlier.append(run)
			row = range(row.start, run + 1)
			while first < above.stop and runs[first][2] < left:
				first += 1
			for other in range(first, above.stop):
				if runs[other][1] > right:
					break
				one, two = sorted((firstOf(other), firstOf(run)))
				earlier[two] = one
		above = row
	found: dict[int, list[_Run]] = defaultdict(list)
	for index, run in enumerate(runs):
		found[firstOf(index)].append(run)
	return [_Shape(shapeRuns) for shapeRuns in found.values()]


def _isLine(shape: _Shape) -> bool:
	return shape.height <= MOST_LINE_THICKNESS and shape.width >= LEAST_LINE


def _isPattern(shape: _Shape) -> bool:
	"""Whether every other pixel stands out, as in the bar of an old scroll bar."""
	return min(shape.width, shape.height) >= 8 and len(shape.runs) >= 0.4 * shape.width * shape.height


def _isFrame(shape: _Shape, shapes: list[_Shape]) -> bool:
	"""Whether it is thin, lies along its own edges, and has something in it or is as long as a field."""
	width, height = shape.width, shape.height
	if width < LEAST_FRAME[0] or height < LEAST_FRAME[1]:
		return False
	top = bottom = onEdge = 0
	left: set[int] = set()
	right: set[int] = set()
	for y, first, end in shape.runs:
		if y < shape.top + EDGE or y >= shape.bottom - EDGE:
			onEdge += end - first
		else:
			onEdge += max(0, min(end, shape.left + EDGE) - first)
			onEdge += max(0, end - max(first, shape.right - EDGE))
		if y == shape.top:
			top += end - first
		if y == shape.bottom - 1:
			bottom += end - first
		if first < shape.left + EDGE:
			left.add(y)
		if end > shape.right - EDGE:
			right.add(y)
	isClosed = (
		onEdge >= 0.7 * shape.size
		and min(top, bottom) >= 0.4 * width
		and min(len(left), len(right)) >= 0.4 * height
	)
	# Half of a raised or sunken frame, the other half of which is nearly as light as the background.
	isHalf = (
		onEdge >= 0.95 * shape.size
		and max(top, bottom) >= 0.8 * width
		and max(len(left), len(right)) >= 0.8 * height
	)
	if not isClosed and not isHalf:
		return False
	return width >= 2.5 * height or any(shape.isAround(other) for other in shapes)


def _edgesOf(frame: _Shape) -> list[_Run]:
	"""What of a frame is the frame: a letter may touch a line in it, and is part of the same shape."""
	edges = []
	for y, first, end in frame.runs:
		if y < frame.top + EDGE or y >= frame.bottom - EDGE:
			edges.append((y, first, end))
			continue
		isNearCorner = y < frame.top + CORNER or y >= frame.bottom - CORNER
		reach = CORNER if isNearCorner else EDGE
		if first < frame.left + reach:
			edges.append((y, first, min(end, frame.left + reach)))
		if end > frame.right - reach:
			edges.append((y, max(first, frame.right - reach), end))
	return edges


def _isIcon(shape: _Shape, rows: list[bytes]) -> bool:
	"""Whether it is a small solid shape, such as a disc, or one of many colours. A letter is neither."""
	width, height = shape.width, shape.height
	if not all(LEAST_ICON <= side <= MOST_ICON for side in (width, height)):
		return False
	if max(width, height) > 1.6 * min(width, height) or shape.size < 0.45 * width * height:
		return False
	area = _areaAround(shape.runs)
	if shape.size >= 0.92 * area and len(shape.runs) <= 1.1 * height:
		return True
	if shape.size < 0.7 * area:
		return False
	inRow: dict[int, list[_Run]] = defaultdict(list)
	for run in shape.runs:
		inRow[run[0]].append(run)
	inside: Counter[tuple[int, int, int]] = Counter()
	for y, first, end in shape.runs:
		for x in range(first + 1, end - 1):
			if all(any(run[1] <= x < run[2] for run in inRow.get(row, ())) for row in (y - 1, y + 1)):
				blue, green, red = rows[y][x * 4 : x * 4 + 3]
				inside[blue >> 4, green >> 4, red >> 4] += 1
	count = inside.total()
	return count >= LEAST_INSIDE and inside.most_common(1)[0][1] <= MOST_OF_ONE_COLOUR * count


def _areaAround(runs: list[_Run]) -> float:
	"""The area of the smallest shape without a dent that runs fit in."""
	corners = sorted({(x, row) for y, first, end in runs for x in (first, end) for row in (y, y + 1)})

	def half(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
		line: list[tuple[int, int]] = []
		for x, y in points:
			while len(line) > 1:
				(x0, y0), (x1, y1) = line[-2:]
				if (x1 - x0) * (y - y0) > (y1 - y0) * (x - x0):
					break
				line.pop()
			line.append((x, y))
		return line[:-1]

	outline = half(corners) + half(corners[::-1])
	following = outline[1:] + outline[:1]
	return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(outline, following, strict=True))) / 2


def _isUnderline(shape: _Shape, shapes: list[_Shape]) -> bool:
	"""Whether it is the line under one letter."""
	if shape.height > 2 or not LEAST_UNDERLINE <= shape.width < MOST_UNDERLINE:
		return False
	if len(shape.runs) != shape.height:
		return False
	return any(
		other.height >= 7
		and shape.top - 3 <= other.bottom < shape.top
		and other.left >= shape.left - 2
		and other.right <= shape.right + 2
		and other.width >= shape.width / 2
		for other in shapes
	)
