"""A GTK 3 window that registers nothing on the accessibility bus, as NO_AT_BRIDGE makes it, for Linda to
read from the screen.

Usage: silentWindow.py KIND TITLE. KIND is "controls", two buttons under a label; "menu", lines of which
one is highlighted, moved by the arrows as a game's menu is; "popup", two buttons of which the first
opens a menu, a window of its own; "question", two buttons with an icon, a line under a letter and a
dotted line round the one with the focus, as Java draws them; "empty", a window with no text, which
turns a square over at Tab; or "moving", a menu beside which something moves all the time. Prints
"ready" once the window is shown.
"""

import math
import os
import sys

os.environ["NO_AT_BRIDGE"] = "1"

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

LINES = ("Start a new journey", "Continue the journey", "Choose the language")
LINE_HEIGHT = 40


class Drawing(Gtk.DrawingArea):
	"""Draws everything itself, as a game does."""

	def __init__(self, kind: str) -> None:
		super().__init__(can_focus=True)
		self.kind = kind
		self.chosen = 0
		self.ticks = 0
		self.isTurned = False
		self.connect("draw", self._draw)
		self.connect("key-press-event", self._key)
		if kind == "moving":
			GLib.timeout_add(50, self._tick)

	def _tick(self) -> bool:
		self.ticks += 1
		self.queue_draw()
		return True

	def _key(self, _widget, event) -> bool:
		if event.keyval in (Gdk.KEY_Down, Gdk.KEY_Up):
			step = 1 if event.keyval == Gdk.KEY_Down else -1
			self.chosen = (self.chosen + step) % len(LINES)
		elif event.keyval == Gdk.KEY_Tab:
			self.chosen = 1 - self.chosen
		elif event.keyval == Gdk.KEY_space:
			self.isTurned = not self.isTurned
		self.queue_draw()
		return True

	def _drawQuestion(self, cairo) -> None:
		cairo.set_source_rgb(0.96, 0.96, 0.95)
		cairo.paint()
		cairo.select_font_face("DejaVu Sans")
		cairo.set_font_size(13)
		cairo.set_source_rgb(0.18, 0.2, 0.21)
		cairo.move_to(40, 25)
		cairo.show_text("Delete the old letters?")
		for index, (answer, colour) in enumerate((("Yes", (0.35, 0.75, 0.05)), ("No", (0.85, 0, 0)))):
			left, top = 190.5 - 90 * index, 50.5
			cairo.set_line_width(1)
			cairo.set_source_rgb(0.7, 0.7, 0.68)
			cairo.rectangle(left, top, 76, 36)
			cairo.stroke()
			cairo.set_source_rgb(*colour)
			cairo.arc(left + 24, top + 18, 9, 0, 2 * math.pi)
			cairo.fill()
			cairo.set_source_rgb(0.18, 0.2, 0.21)
			cairo.move_to(left + 38, top + 23)
			cairo.show_text(answer)
			cairo.rectangle(left + 37.5, top + 24.5, cairo.text_extents(answer[0]).x_advance, 1)
			cairo.fill()
			if index == self.chosen:
				cairo.set_source_rgb(0.5, 0.5, 0.5)
				cairo.set_dash((1, 1))
				cairo.rectangle(left + 12, top + 7, 52, 22)
				cairo.stroke()
				cairo.set_dash(())

	def _draw(self, _widget, cairo) -> None:
		if self.kind == "question":
			self._drawQuestion(cairo)
			return
		cairo.set_source_rgb(0.05, 0.05, 0.2)
		cairo.paint()
		if self.kind == "empty":
			if self.isTurned:
				cairo.set_source_rgb(0.9, 0.8, 0.3)
				cairo.rectangle(100, 80, 120, 90)
				cairo.fill()
			return
		cairo.select_font_face("DejaVu Sans")
		cairo.set_font_size(18)
		for index, line in enumerate(LINES):
			top = 20 + index * LINE_HEIGHT
			if index == self.chosen:
				cairo.set_source_rgb(0.9, 0.8, 0.3)
				cairo.rectangle(20, top, 360, LINE_HEIGHT)
				cairo.fill()
				cairo.set_source_rgb(0.05, 0.05, 0.2)
			else:
				cairo.set_source_rgb(0.9, 0.9, 0.9)
			cairo.move_to(40, top + 26)
			cairo.show_text(line)
		if self.kind == "moving":
			cairo.set_source_rgb(0.3, 0.8, 0.3)
			cairo.rectangle(40 + self.ticks * 13 % 300, 180, 60, 60)
			cairo.fill()


def controls() -> Gtk.Widget:
	box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, border_width=20)
	box.add(Gtk.Label(label="Delete the old letters?"))
	for label in ("Keep the letters", "Throw them away"):
		box.add(Gtk.Button(label=label))
	return box


def popup() -> Gtk.Widget:
	menu = Gtk.Menu()
	for label in ("Open the letter", "Print the letter"):
		menu.add(Gtk.MenuItem(label=label))
	menu.show_all()
	box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, border_width=20)
	box.add(Gtk.MenuButton(label="More to do", popup=menu))
	# Below the menu.
	box.pack_end(Gtk.Button(label="Nothing else"), False, False, 0)
	return box


kind, title = sys.argv[1:3]
window = Gtk.Window(title=title)
window.set_default_size(420, 280)
window.add({"controls": controls, "popup": popup}.get(kind, lambda: Drawing(kind))())
window.connect("destroy", Gtk.main_quit)
window.connect("map-event", lambda *_: GLib.idle_add(lambda: print("ready", flush=True)) and False)
window.show_all()
# GTK shows which button has the focus only once a key has been pressed.
window.set_focus_visible(True)
Gtk.main()
