# A part of Linda (NVDA for Linux)
# Covered by the GNU General Public License, version 2 or later (see copying.txt).
# Follows the design of the Resource Monitor add-on for NVDA
# (https://github.com/kefaslungu/resourceMonitor, GPL) by Alex Hall, Joseph Lee,
# Kefas Lungu, Beqa Gozalishvili, Tuukka Ojala, Ethin Probst, Kevin Derome, Wencong,
# Jonathan Rodriguez, and other NVDA contributors.

"""Receive and send rates of the connected network interfaces, from /sys/class/net.

A rate needs two readings with time between them. ``TrafficMeasurement`` takes the first one when
the command is pressed and the second one from a timer, so the main thread never waits.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .formatting import formatSize
from .gpu import _parseInt, _readText

#: Milliseconds between the two readings.
SAMPLE_INTERVAL_MS = 500

#: Interface flags from linux/if.h.
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8


@dataclass(frozen=True)
class InterfaceTraffic:
	"""Bytes an interface has received and sent since it came up."""

	received: int
	sent: int


def readTraffic(sysNetRoot: str = "/sys/class/net") -> dict[str, InterfaceTraffic]:
	"""Return the byte counters of every interface that has a connection, loopback excluded.

	:raises OSError: When the interfaces cannot be listed.
	"""
	traffic = {}
	for name in sorted(os.listdir(sysNetRoot)):
		directory = os.path.join(sysNetRoot, name)
		try:
			flags = int(_readText(os.path.join(directory, "flags")) or "0", 16)
		except ValueError:
			continue
		if not flags & _IFF_UP or flags & _IFF_LOOPBACK:
			continue
		if _readText(os.path.join(directory, "carrier")) != "1":
			continue
		received = _parseInt(_readText(os.path.join(directory, "statistics", "rx_bytes")))
		sent = _parseInt(_readText(os.path.join(directory, "statistics", "tx_bytes")))
		if received is not None and sent is not None:
			traffic[name] = InterfaceTraffic(received, sent)
	return traffic


def formatRate(bytesPerSecond: float, sizeStyle: str | None = None) -> str:
	"""Format a transfer rate using the configured (or specified) size notation."""
	# Translators: A network transfer rate. {size} is an amount of data with its unit, such as 1.50 MB.
	return _("{size} per second").format(size=formatSize(bytesPerSecond, sizeStyle))


def formatTrafficReport(
	before: Mapping[str, InterfaceTraffic],
	after: Mapping[str, InterfaceTraffic],
	elapsed: float,
	sizeStyle: str | None = None,
) -> str:
	"""Format the rates between two readings, the busiest interface first."""
	if not after:
		# Translators: Reported when no network interface is connected.
		return _("No connected network interfaces.")
	rates = []
	for name, now in after.items():
		then = before.get(name)
		# An interface that came up between the readings, or whose counters began again, has no rate yet.
		if then is None or elapsed <= 0 or now.received < then.received or now.sent < then.sent:
			continue
		received, sent = (now.received - then.received) / elapsed, (now.sent - then.sent) / elapsed
		if round(received) or round(sent):
			rates.append((name, received, sent))
	if not rates:
		# Translators: Reported when no network interface received or sent anything while it was measured.
		return _("No network traffic.")
	rates.sort(key=lambda rate: (-(rate[1] + rate[2]), rate[0]))
	return " ".join(
		# Translators: The receive and send rates of one network interface. {interface} is its name.
		# For example: wlan0: receive 1.50 MB per second, send 128.00 KB per second.
		_("{interface}: receive {receiveRate}, send {sendRate}.").format(
			interface=name,
			receiveRate=formatRate(received, sizeStyle),
			sendRate=formatRate(sent, sizeStyle),
		)
		for name, received, sent in rates
	)


class TrafficMeasurement:
	"""One measurement at a time. A new one replaces the one that is running."""

	def __init__(self) -> None:
		self._number = 0
		self.isRunning = False
		self._copyWhenDone = False

	def start(self, done: Callable[[str, bool], None]) -> None:
		"""Measure, and then call ``done`` with the report and whether a copy was asked for meanwhile."""
		import core

		self._number += 1
		self.isRunning, self._copyWhenDone = True, False
		began = time.monotonic()
		try:
			before = readTraffic()
		except OSError:
			before = {}
		core.callLater(SAMPLE_INTERVAL_MS, self._finish, self._number, began, before, done)

	def copyWhenDone(self) -> bool:
		"""Ask for a copy of the measurement that is running. False when none is."""
		self._copyWhenDone = self.isRunning
		return self.isRunning

	def cancel(self) -> None:
		"""Let the measurement that is running end without a report."""
		self._number += 1
		self.isRunning = False

	def _finish(
		self,
		number: int,
		began: float,
		before: Mapping[str, InterfaceTraffic],
		done: Callable[[str, bool], None],
	) -> None:
		if number != self._number:
			return
		self.isRunning = False
		try:
			report = formatTrafficReport(before, readTraffic(), time.monotonic() - began)
		except OSError:
			# Translators: Reported when the traffic of the network interfaces cannot be read.
			report = _("Unable to get network traffic information.")
		done(report, self._copyWhenDone)
