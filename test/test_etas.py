"""
Tests for the ETAS BOA interface, with the BOA libraries replaced by stubs.
"""

import ctypes
import importlib
import sys
import unittest
from unittest.mock import Mock, patch

import can


class _FakeLibrary:
    """Every BOA function succeeds; the frame filter calls are recorded."""

    def __init__(self, installed: list[tuple[int, int, int, int]]) -> None:
        self._installed = installed

    def __getattr__(self, name: str) -> Mock:
        if name == "OCI_AddCANFrameFilterEx":
            function = Mock(side_effect=self._add)
        elif name == "OCI_RemoveCANFrameFilterEx":
            function = Mock(side_effect=self._remove)
        elif name == "OCI_GetTimerCapabilities":
            function = Mock(side_effect=self._timer_capabilities)
        else:
            function = Mock(return_value=0)
        setattr(self, name, function)
        return function

    @staticmethod
    def _filters(filter_list, count: int) -> list[tuple[int, int, int, int]]:
        return [
            (
                filter_list[i].contents.frameIDValue,
                filter_list[i].contents.frameIDMask,
                filter_list[i].contents.flagsValue,
                filter_list[i].contents.flagsMask,
            )
            for i in range(count)
        ]

    @staticmethod
    def _timer_capabilities(_controller, capabilities) -> int:
        capabilities._obj.tickFrequency = 1_000_000
        return 0

    def _add(self, _queue, filter_list, count: int) -> int:
        self._installed.extend(self._filters(filter_list, count))
        return 0

    def _remove(self, _queue, filter_list, count: int) -> int:
        for entry in self._filters(filter_list, count):
            self._installed.remove(entry)
        return 0


class EtasBusTest(unittest.TestCase):
    def setUp(self) -> None:
        self.installed: list[tuple[int, int, int, int]] = []
        library = _FakeLibrary(self.installed)
        windll = Mock()
        windll.LoadLibrary.return_value = library

        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ("can.interfaces.etas", "can.interfaces.etas.boa"):
            sys.modules.pop(name, None)
        windll_patch = patch.object(ctypes, "windll", windll, create=True)
        windll_patch.start()
        self.addCleanup(windll_patch.stop)
        self.etas = importlib.import_module("can.interfaces.etas")

    def _bus(self, **kwargs) -> can.BusABC:
        bus = can.Bus(
            interface="etas",
            channel="ETAS://USB/ES581.4:1/CAN:1",
            ignore_config=True,
            **kwargs,
        )
        self.assertIsInstance(bus, self.etas.EtasBus)
        self.addCleanup(bus.shutdown)
        return bus

    def test_constructor_filters_are_installed(self):
        selfreception = self.etas.OCI_CAN_MSG_FLAG_SELFRECEPTION
        extended = self.etas.OCI_CAN_MSG_FLAG_EXTENDED
        self._bus(
            can_filters=[
                {"can_id": 0x123, "can_mask": 0x7FF},
                {"can_id": 0x18FF0000, "can_mask": 0x1FFF0000, "extended": True},
            ]
        )
        self.assertEqual(
            self.installed,
            [
                (0x123, 0x7FF, 0, selfreception),
                (0x18FF0000, 0x1FFF0000, extended, selfreception | extended),
            ],
        )

    def test_no_constructor_filters_accepts_all(self):
        self._bus(receive_own_messages=True)
        self.assertEqual(self.installed, [(0, 0, 0, 0)])

    def test_set_filters_replaces_constructor_filters(self):
        """
        Test Scope:
            EtasBus.set_filters removes every filter installed by the constructor.
        Preconditions:
            An EtasBus created with two standard-ID filters.
        Events:
            set_filters is called with one different filter.
        Evaluate:
            Only the new filter remains installed in the receive queue.
        """
        bus = self._bus(
            can_filters=[
                {"can_id": 0x123, "can_mask": 0x7FF},
                {"can_id": 0x124, "can_mask": 0x7FF},
            ]
        )
        bus.set_filters([{"can_id": 0x456, "can_mask": 0x7FF}])
        self.assertEqual(
            self.installed,
            [(0x456, 0x7FF, 0, self.etas.OCI_CAN_MSG_FLAG_SELFRECEPTION)],
        )

    def test_extended_false_filter_rejects_extended_frames(self):
        """
        Test Scope:
            A filter with "extended": False installs a BOA filter that
            requires the extended flag to be clear.
        Preconditions:
            An EtasBus created with a standard-ID filter that sets "extended": False.
        Events:
            The constructor installs the filter.
        Evaluate:
            The extended flag is in flagsMask and not in flagsValue, so the
            controller drops extended frames whose ID matches can_id and can_mask.
        """
        selfreception = self.etas.OCI_CAN_MSG_FLAG_SELFRECEPTION
        extended = self.etas.OCI_CAN_MSG_FLAG_EXTENDED
        self._bus(can_filters=[{"can_id": 0x123, "can_mask": 0x7FF, "extended": False}])
        self.assertEqual(
            self.installed,
            [(0x123, 0x7FF, 0, selfreception | extended)],
        )

    def test_filter_id_bits_outside_mask_are_ignored(self):
        """
        Test Scope:
            A standard-ID filter whose can_id has bits outside can_mask and
            above the 11-bit identifier range installs a BOA filter whose
            frameIDValue holds only the bits covered by can_mask.
        Preconditions:
            An EtasBus created with the filter can_id=0x18FF0123,
            can_mask=0x7FF, "extended": False.
        Events:
            The constructor installs the filter.
        Evaluate:
            The installed frameIDValue is 0x123 and has no bits above the
            11-bit range, which BOA documents as a filter that passes no frames.
        """
        selfreception = self.etas.OCI_CAN_MSG_FLAG_SELFRECEPTION
        extended = self.etas.OCI_CAN_MSG_FLAG_EXTENDED
        self._bus(
            can_filters=[{"can_id": 0x18FF0123, "can_mask": 0x7FF, "extended": False}]
        )
        self.assertEqual(
            self.installed,
            [(0x123, 0x7FF, 0, selfreception | extended)],
        )


if __name__ == "__main__":
    unittest.main()
