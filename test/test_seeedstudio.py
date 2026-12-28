"""
Tests for the Seeed Studio USB-CAN analyzer interface
"""

import contextlib
import struct
import warnings
from unittest.mock import patch

import pytest
from serial import serial_for_url

import can
from can.interfaces.seeedstudio import SeeedBus


@pytest.mark.parametrize(
    ("operation_mode", "listen_only", "device_mode", "can_send"),
    [
        ("normal", True, 0x02, False),
        ("loopback", True, 0x03, True),
        ("silent", None, 0x02, False),
        ("loopback_and_silent", None, 0x03, True),
        ("loopback_and_silent", True, 0x03, True),
    ],
)
def test_listen_only(operation_mode, listen_only, device_mode, can_send) -> None:
    """
    Test Scope:
        Listen-only mode of the Seeed Studio interface, with and without
        loopback, requested with listen_only or with the deprecated
        operation modes silent and loopback_and_silent.
    Preconditions:
        A mocked serial port.
    Events:
        Create a bus with listen_only=True and operation_mode normal or
        loopback, with operation_mode silent and listen_only None, or with
        operation_mode loopback_and_silent and listen_only None or True, and
        send a message.
    Evaluate:
        The deprecated operation modes emit a DeprecationWarning. The init
        frame selects silent mode (0x02) or loopback and silent mode (0x03).
        In silent mode, send raises CanOperationError and writes nothing; in
        loopback and silent mode, the message is written.
    """
    deprecated = (
        pytest.deprecated_call()
        if operation_mode in ("silent", "loopback_and_silent")
        else contextlib.nullcontext()
    )
    with (
        patch("can.interfaces.seeedstudio.seeedstudio.serial.Serial") as serial,
        deprecated,
    ):
        bus = SeeedBus("port", operation_mode=operation_mode, listen_only=listen_only)
    write = serial.return_value.write
    init_frame = write.call_args.args[0]
    assert init_frame[2] == 0x12
    assert init_frame[13] == device_mode

    msg = can.Message(arbitration_id=0x123, data=[1, 2, 3], is_extended_id=False)
    if can_send:
        bus.send(msg)
        assert write.call_count == 2
    else:
        with pytest.raises(can.CanOperationError):
            bus.send(msg)
        assert write.call_count == 1
    bus.shutdown()


@pytest.mark.parametrize(
    ("operation_mode", "listen_only"),
    [
        ("silent", False),
        ("loopback_and_silent", False),
        ("loopbak", True),
        ("loopbak", None),
    ],
)
def test_invalid_operation_mode(operation_mode, listen_only) -> None:
    """
    Test Scope:
        Rejection of an operation mode that is unknown or contradicts
        listen_only.
    Preconditions:
        A mocked serial port.
    Events:
        Create a bus with a deprecated silent operation mode and
        listen_only=False, or with an unknown operation mode and listen_only
        True or None.
    Evaluate:
        ValueError is raised and the serial port is not opened.
    """
    with (
        patch("can.interfaces.seeedstudio.seeedstudio.serial.Serial") as serial,
        warnings.catch_warnings(),
        pytest.raises(ValueError),
    ):
        warnings.simplefilter("ignore", DeprecationWarning)
        SeeedBus("port", operation_mode=operation_mode, listen_only=listen_only)
    serial.assert_not_called()


@pytest.mark.parametrize(
    ("filters", "can_id", "can_mask", "extended_frame", "received"),
    [
        ([{"can_id": 0x456, "can_mask": 0x7FF}], 0x456, 0x7FF, False, True),
        (
            [{"can_id": 0x123, "can_mask": 0x7FF, "extended": True}],
            0x123,
            0x7FF,
            False,
            False,
        ),
        (
            [{"can_id": 0x123, "can_mask": 0x7FF, "extended": False}],
            0x123,
            0x7FF,
            True,
            False,
        ),
        (
            [
                {"can_id": 0x456, "can_mask": 0x7FF},
                {"can_id": 0x789, "can_mask": 0x7FF},
            ],
            0,
            0,
            False,
            False,
        ),
        (None, 0, 0, False, True),
    ],
)
def test_set_filters(filters, can_id, can_mask, extended_frame, received) -> None:
    """
    Test Scope:
        Hardware and software filtering after set_filters.
    Preconditions:
        A bus on a loopback serial port, which does not filter, created with
        a single filter for ID 0x123.
    Events:
        Call set_filters with a single filter, a single filter with the
        extended key set to True or False, two filters, or None, then let the
        device deliver a frame with ID 0x123: an extended frame for the
        filter with extended False, else a standard frame.
    Evaluate:
        The init frame of the constructor carries ID 0x123 and mask 0x7FF.
        A new init frame carries the ID and mask of the single filter, or 0
        for none or several filters. recv returns the frame unchecked for a
        single filter without the extended key, and drops it when the
        software check of the filters fails.
    """
    port = serial_for_url("loop://", timeout=0)
    with patch(
        "can.interfaces.seeedstudio.seeedstudio.serial.Serial", return_value=port
    ):
        bus = SeeedBus("port", can_filters=[{"can_id": 0x123, "can_mask": 0x7FF}])
    assert port.read(20)[5:13] == struct.pack("<II", 0x123, 0x7FF)

    bus.set_filters(filters)
    init_frame = port.read(20)
    assert init_frame[2] == 0x12
    assert init_frame[5:13] == struct.pack("<II", can_id, can_mask)

    if extended_frame:
        port.write(bytes([0xAA, 0xE1, 0x23, 0x01, 0x00, 0x00, 0xFF, 0x55]))
    else:
        port.write(bytes([0xAA, 0xC1, 0x23, 0x01, 0xFF, 0x55]))
    assert (bus.recv(0) is not None) == received
    bus.shutdown()


def test_set_filters_write_error() -> None:
    """
    Test Scope:
        Filtering after set_filters fails to send the init frame.
    Preconditions:
        A bus on a loopback serial port, which does not filter, created with
        a single filter for ID 0x456.
    Events:
        Make the serial write fail, call set_filters with a single filter for
        ID 0x789, then let the device deliver a standard frame with ID 0x123.
    Evaluate:
        set_filters raises CanInitializationError and recv drops the frame.
    """
    port = serial_for_url("loop://", timeout=0)
    with patch(
        "can.interfaces.seeedstudio.seeedstudio.serial.Serial", return_value=port
    ):
        bus = SeeedBus("port", can_filters=[{"can_id": 0x456, "can_mask": 0x7FF}])
    port.read(20)
    with (
        patch.object(port, "write", side_effect=OSError),
        pytest.raises(can.CanInitializationError),
    ):
        bus.set_filters([{"can_id": 0x789, "can_mask": 0x7FF}])
    port.write(bytes([0xAA, 0xC1, 0x23, 0x01, 0xFF, 0x55]))
    assert bus.recv(0) is None
    bus.shutdown()


@pytest.mark.parametrize(
    "msg",
    [
        can.Message(arbitration_id=0x123, is_fd=True, data=[1, 2]),
        can.Message(arbitration_id=0x123, is_fd=True, data=bytes(16)),
        can.Message(arbitration_id=0x123, is_fd=True, data=bytes(32)),
        can.Message(arbitration_id=0x123, is_fd=True, data=bytes(64)),
        can.Message(arbitration_id=0x123, data=bytes(12), check=False),
        can.Message(arbitration_id=0x123, is_remote_frame=True, dlc=9, check=False),
    ],
)
def test_send_fd_and_oversized_dlc_rejected(msg: can.Message) -> None:
    """
    Test Scope:
        Rejection of CAN FD frames and frames with DLC > 8 on send.
    Preconditions:
        A SeeedBus on a loopback serial port.
    Events:
        Call send() with a CAN FD frame or a frame with DLC > 8.
    Evaluate:
        CanOperationError is raised and nothing is written to the serial port.
    """
    port = serial_for_url("loop://", timeout=0)
    with patch(
        "can.interfaces.seeedstudio.seeedstudio.serial.Serial", return_value=port
    ):
        bus = SeeedBus("port")
    port.read(20)  # discard init frame
    with pytest.raises(can.CanOperationError):
        bus.send(msg)
    assert port.read(100) == b""
    bus.shutdown()
