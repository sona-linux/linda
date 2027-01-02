"""What is no text is taken out of the picture of a window, and text is left as it is.

nix develop . -c python3 -m pytest -q tests/linux/test_textPicture.py
"""

import math

import cairo
import harness
import pytest

textPicture = harness.textPicture()

WIDTH, HEIGHT = 900, 420
LINES = (
	"The Quick Brown Fox JUMPS over 0123456789",
	"GOQD gqyj BIMWT ILEFH @ & % # $ [x] (y) {z}",
	"= + - _ / ! ? ; : Save as, Cancel, OK, Illinois",
)
LIGHT, DARK = (0.94, 0.94, 0.94), (0.15, 0.15, 0.18)


def _picture(text, size: int, colour, background, decorate=None) -> list[bytes]:
	surface = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH, HEIGHT)
	context = cairo.Context(surface)
	context.set_source_rgb(*background)
	context.paint()
	if decorate:
		decorate(context)
	context.select_font_face("DejaVu Sans")
	context.set_font_size(size)
	context.set_source_rgb(*colour)
	for index, line in enumerate(text):
		context.move_to(40, 60 + index * size * 2)
		context.show_text(line)
	surface.flush()
	data, stride = bytes(surface.get_data()), surface.get_stride()
	return [data[y * stride : y * stride + WIDTH * 4] for y in range(HEIGHT)]


def _colour(rgb) -> bytes:
	"""A colour as it is in a picture's pixels."""
	return _picture((), 10, rgb, rgb)[0][:4]


@pytest.mark.parametrize("size", [9, 11, 13, 16, 20, 28, 40])
@pytest.mark.parametrize(
	("colour", "background"),
	[((0, 0, 0), LIGHT), ((1, 1, 1), DARK), ((0.1, 0.25, 0.8), LIGHT)],
)
def test_textIsLeftAsItIs(size: int, colour, background):
	rows = _picture(LINES, size, colour, background)
	assert textPicture.withTextAlone(rows, _colour(background)) == rows


def _frame(context) -> None:
	context.rectangle(20.5, 30.5, 300, 45)
	context.stroke()


def _disc(context) -> None:
	context.arc(25, 55, 9, 0, 2 * math.pi)
	context.fill()


def _line(context) -> None:
	context.rectangle(10, 90, 600, 1)
	context.fill()


def _underline(context) -> None:
	context.rectangle(40, 62, 9, 1)
	context.fill()


def _dots(context) -> None:
	context.set_dash((1, 1))
	context.rectangle(30.5, 40.5, 120, 30)
	context.stroke()


@pytest.mark.parametrize("draw", [_frame, _disc, _line, _underline, _dots])
def test_whatIsNoTextIsTakenOut(draw):
	def decorate(context) -> None:
		context.set_line_width(1)
		context.set_source_rgb(0.5, 0.1, 0.1)
		draw(context)

	plain = _picture(("No", "Yes"), 13, (0, 0, 0), LIGHT)
	decorated = _picture(("No", "Yes"), 13, (0, 0, 0), LIGHT, decorate)
	assert decorated != plain
	assert textPicture.withTextAlone(decorated, _colour(LIGHT)) == plain
