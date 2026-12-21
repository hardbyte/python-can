"""Tests for the gs_usb interface."""

import copy
from unittest.mock import MagicMock, patch

import pytest
from gs_usb.gs_usb_frame import GS_USB_NONE_ECHO_ID

import can
from can.interfaces.gs_usb import (
    GsUsbBus,
    _find_gs_usb_devices,
)


@patch("can.interfaces.gs_usb.usb.core.find")
def test_find_devices_does_not_force_backend(mock_find):
    """Verify that _find_gs_usb_devices does not pass a backend argument,
    allowing pyusb to auto-detect the best available backend (WinUSB, libusbK, etc.)."""
    mock_find.return_value = []

    _find_gs_usb_devices()

    mock_find.assert_called_once()
    call_kwargs = mock_find.call_args[1]
    assert (
        "backend" not in call_kwargs
    ), "backend should not be specified so pyusb can auto-detect"
    assert call_kwargs["find_all"] is True


@patch("can.interfaces.gs_usb.usb.core.find")
def test_find_devices_with_args_does_not_force_backend(mock_find):
    """Verify that _find_gs_usb_devices with bus/address does not pass a backend argument."""
    mock_find.return_value = []

    _find_gs_usb_devices(bus=1, address=2)

    mock_find.assert_called_once()
    call_kwargs = mock_find.call_args[1]
    assert (
        "backend" not in call_kwargs
    ), "backend should not be specified so pyusb can auto-detect"
    assert call_kwargs["bus"] == 1
    assert call_kwargs["address"] == 2
    assert call_kwargs["find_all"] is True


@patch("can.interfaces.gs_usb.usb.core.find")
def test_find_devices_returns_raw_usb_devices(mock_find):
    """Verify that _find_gs_usb_devices returns the raw USB devices."""
    mock_dev1 = MagicMock()
    mock_dev2 = MagicMock()
    mock_find.return_value = [mock_dev1, mock_dev2]

    devices = _find_gs_usb_devices()

    assert len(devices) == 2
    assert devices[0] is mock_dev1
    assert devices[1] is mock_dev2


@patch("can.interfaces.gs_usb.usb.core.find")
def test_find_devices_returns_empty_list_when_no_devices(mock_find):
    """Verify that _find_gs_usb_devices returns an empty list when no devices are found."""
    mock_find.return_value = []

    devices = _find_gs_usb_devices()

    assert devices == []


@pytest.fixture
def gs_usb_device():
    """A :class:`GsUsbBus` on a mocked :class:`gs_usb.gs_usb.GsUsb` device."""
    with (
        patch("can.interfaces.gs_usb._find_gs_usb_devices", return_value=[MagicMock()]),
        patch("can.interfaces.gs_usb.GsUsb") as gs_usb_class,
    ):
        device = gs_usb_class.return_value
        device.device_capability.fclk_can = 48_000_000
        bus = GsUsbBus(channel=0)
        yield bus, device
        bus.shutdown()


def test_recv_internal_reads_frame_without_timeout(gs_usb_device):
    """A timeout of None blocks in the USB read (timeout 0) and returns the frame read."""
    bus, device = gs_usb_device

    def read(frame, timeout_ms):
        frame.can_id = 0x123
        frame.can_dlc = 2
        frame.data = [0xAA, 0xBB, 0, 0, 0, 0, 0, 0]
        frame.echo_id = GS_USB_NONE_ECHO_ID
        return True

    device.read.side_effect = read

    msg, already_filtered = bus._recv_internal(None)

    device.read.assert_called_once()
    assert device.read.call_args.kwargs["timeout_ms"] == 0
    assert not already_filtered
    assert msg.arbitration_id == 0x123
    assert msg.data == b"\xaa\xbb"
    assert msg.is_rx


def test_recv_internal_failed_read_without_timeout(gs_usb_device):
    """A failed read must not turn into a message, whatever the timeout."""
    bus, device = gs_usb_device
    device.read.return_value = False

    assert bus._recv_internal(None) == (None, False)
    device.read.assert_called_once()


@pytest.mark.parametrize(
    ("timeout", "timeout_ms"),
    [(0, 1), (0.0004, 1), (0.001, 1), (0.25, 250)],
)
def test_recv_internal_timeout_is_never_zero_milliseconds(
    gs_usb_device, timeout, timeout_ms
):
    """A read timeout of 0 blocks forever, so a finite timeout is at least 1 ms."""
    bus, device = gs_usb_device
    device.read.return_value = False

    assert bus._recv_internal(timeout) == (None, False)
    assert device.read.call_args.kwargs["timeout_ms"] == timeout_ms


@pytest.mark.parametrize(
    "msg",
    [
        can.Message(arbitration_id=0x123, data=[1, 2], is_extended_id=False),
        can.Message(arbitration_id=0x123, is_extended_id=False),
        can.Message(arbitration_id=0x123, is_remote_frame=True, dlc=3),
    ],
)
def test_send_does_not_modify_message(gs_usb_device, msg):
    """Padding the data to 8 bytes for the USB frame must not change the sent message."""
    bus, device = gs_usb_device
    expected = copy.deepcopy(msg)

    bus.send(msg)

    sent = device.send.call_args.args[0]
    assert bytes(sent.data) == bytes(expected.data).ljust(8, b"\x00")
    assert sent.can_dlc == expected.dlc
    assert msg.equals(expected)


def test_open_uses_device_clock_limits():
    """A clock whose only exact timing needs a BRP above the ISO limit is solved."""
    with (
        patch("can.interfaces.gs_usb._find_gs_usb_devices", return_value=[MagicMock()]),
        patch("can.interfaces.gs_usb.GsUsb") as gs_usb_class,
    ):
        device = gs_usb_class.return_value
        device.device_capability.fclk_can = 170_000_000
        bus = GsUsbBus(channel=0, bitrate=125_000)
        timing = device.set_timing.call_args.kwargs
        bit_time = 1 + timing["prop_seg"] + timing["phase_seg1"] + timing["phase_seg2"]
        assert timing["brp"] > 32
        assert 170_000_000 // (bit_time * timing["brp"]) == 125_000
        bus.shutdown()
