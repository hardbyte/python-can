"""
Tests for the Seeed Studio USB-CAN analyzer interface
"""

import contextlib
import warnings
from unittest.mock import patch

import pytest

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
