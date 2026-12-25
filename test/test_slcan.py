#!/usr/bin/env python

import unittest.mock
from typing import cast, Optional

import pytest
from serial.serialutil import SerialBase

import can.interfaces.slcan

from .config import IS_PYPY

"""
Mentioned in #1010 & #1490

> PyPy works best with pure Python applications. Whenever you use a C extension module,
> it runs much slower than in CPython. The reason is that PyPy can't optimize C extension modules since they're not fully supported.
> In addition, PyPy has to emulate reference counting for that part of the code, making it even slower.

https://realpython.com/pypy-faster-python/#it-doesnt-work-well-with-c-extensions
"""
TIMEOUT = 0.5 if IS_PYPY else 0.01  # 0.001 is the default set in slcanBus


class SerialMock(SerialBase):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        self._input_buffer = b""
        self._output_buffer = b""

    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False
        self._input_buffer = b""
        self._output_buffer = b""

    def read(self, size: int = -1, /) -> bytes:
        if size > 0:
            data = self._input_buffer[:size]
            self._input_buffer = self._input_buffer[size:]
            return data
        return b""

    def write(self, b: bytes, /) -> Optional[int]:
        self._output_buffer = b
        if b == b"N\r":
            self.set_input_buffer(b"NA123\r")
        elif b == b"V\r":
            self.set_input_buffer(b"V1013\r")
        return len(b)

    def set_input_buffer(self, expected: bytes) -> None:
        self._input_buffer = expected

    def get_output_buffer(self) -> bytes:
        return self._output_buffer

    def reset_input_buffer(self) -> None:
        self._input_buffer = b""

    @property
    def in_waiting(self) -> int:
        return len(self._input_buffer)

    @classmethod
    def serial_for_url(cls, *args, **kwargs) -> SerialBase:
        return cls(*args, **kwargs)


class slcanTestCase(unittest.TestCase):
    @unittest.mock.patch("serial.serial_for_url", SerialMock.serial_for_url)
    def setUp(self):
        self.bus = cast(
            can.interfaces.slcan.slcanBus,
            can.Bus(
                "loop://",
                interface="slcan",
                sleep_after_open=0,
                timeout=TIMEOUT,
                bitrate=500000,
            ),
        )
        self.serial = cast(SerialMock, self.bus.serialPortOrig)
        self.serial.reset_input_buffer()

    def tearDown(self):
        self.bus.shutdown()

    def test_recv_extended(self):
        self.serial.set_input_buffer(b"T12ABCDEF2AA55\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 2)
        self.assertSequenceEqual(msg.data, [0xAA, 0x55])

        # Ewert Energy Systems CANDapter specific
        self.serial.set_input_buffer(b"x12ABCDEF2AA55\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 2)
        self.assertSequenceEqual(msg.data, [0xAA, 0x55])

    def test_send_extended(self):
        payload = b"T12ABCDEF2AA55\r"
        msg = can.Message(
            arbitration_id=0x12ABCDEF, is_extended_id=True, data=[0xAA, 0x55]
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_standard(self):
        self.serial.set_input_buffer(b"t4563112233\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x456)
        self.assertEqual(msg.is_extended_id, False)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 3)
        self.assertSequenceEqual(msg.data, [0x11, 0x22, 0x33])

    def test_send_standard(self):
        payload = b"t4563112233\r"
        msg = can.Message(
            arbitration_id=0x456, is_extended_id=False, data=[0x11, 0x22, 0x33]
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_standard_remote(self):
        self.serial.set_input_buffer(b"r1238\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.is_extended_id, False)
        self.assertEqual(msg.is_remote_frame, True)
        self.assertEqual(msg.dlc, 8)

    def test_send_standard_remote(self):
        payload = b"r1238\r"
        msg = can.Message(
            arbitration_id=0x123, is_extended_id=False, is_remote_frame=True, dlc=8
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_extended_remote(self):
        self.serial.set_input_buffer(b"R12ABCDEF6\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, True)
        self.assertEqual(msg.dlc, 6)

    def test_send_extended_remote(self):
        payload = b"R12ABCDEF6\r"
        msg = can.Message(
            arbitration_id=0x12ABCDEF, is_extended_id=True, is_remote_frame=True, dlc=6
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_fd(self):
        self.serial.set_input_buffer(b"d123A303132333435363738393a3b3c3d3e3f\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.is_extended_id, False)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.is_fd, True)
        self.assertEqual(msg.bitrate_switch, False)
        self.assertEqual(msg.dlc, 16)
        self.assertSequenceEqual(
            msg.data,
            [
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )

    def test_send_fd(self):
        payload = b"d123A303132333435363738393A3B3C3D3E3F\r"
        msg = can.Message(
            arbitration_id=0x123,
            is_extended_id=False,
            is_fd=True,
            data=[
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_fd_extended(self):
        self.serial.set_input_buffer(b"D12ABCDEFA303132333435363738393A3B3C3D3E3F\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 16)
        self.assertEqual(msg.bitrate_switch, False)
        self.assertTrue(msg.is_fd)
        self.assertSequenceEqual(
            msg.data,
            [
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )

    def test_send_fd_extended(self):
        payload = b"D12ABCDEFA303132333435363738393A3B3C3D3E3F\r"
        msg = can.Message(
            arbitration_id=0x12ABCDEF,
            is_extended_id=True,
            is_fd=True,
            data=[
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_fd_brs(self):
        self.serial.set_input_buffer(b"b123A303132333435363738393a3b3c3d3e3f\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.is_extended_id, False)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.is_fd, True)
        self.assertEqual(msg.bitrate_switch, True)
        self.assertEqual(msg.dlc, 16)
        self.assertSequenceEqual(
            msg.data,
            [
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )

    def test_send_fd_brs(self):
        payload = b"b123A303132333435363738393A3B3C3D3E3F\r"
        msg = can.Message(
            arbitration_id=0x123,
            is_extended_id=False,
            is_fd=True,
            bitrate_switch=True,
            data=[
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_recv_fd_brs_extended(self):
        self.serial.set_input_buffer(b"B12ABCDEFA303132333435363738393A3B3C3D3E3F\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 16)
        self.assertEqual(msg.bitrate_switch, True)
        self.assertTrue(msg.is_fd)
        self.assertSequenceEqual(
            msg.data,
            [
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )

    def test_send_fd_brs_extended(self):
        payload = b"B12ABCDEFA303132333435363738393A3B3C3D3E3F\r"
        msg = can.Message(
            arbitration_id=0x12ABCDEF,
            is_extended_id=True,
            is_fd=True,
            bitrate_switch=True,
            data=[
                0x30,
                0x31,
                0x32,
                0x33,
                0x34,
                0x35,
                0x36,
                0x37,
                0x38,
                0x39,
                0x3A,
                0x3B,
                0x3C,
                0x3D,
                0x3E,
                0x3F,
            ],
        )
        self.bus.send(msg)
        self.assertEqual(payload, self.serial.get_output_buffer())

        self.serial.set_input_buffer(payload)
        rx_msg = self.bus.recv(TIMEOUT)
        self.assertTrue(msg.equals(rx_msg, timestamp_delta=None))

    def test_send_unrepresentable_frame_is_rejected(self):
        # The ASCII protocol reads every field at a fixed offset, so a frame
        # it cannot represent would go out as a different frame, or as a line
        # the receiving side drops as malformed. Nothing must be written.
        for msg in (
            # no error flag: the error class would go out as a data frame
            can.Message(
                arbitration_id=0x123,
                is_extended_id=False,
                is_error_frame=True,
                data=[0xAA],
            ),
            # identifiers wider than their field shift the DLC and data along
            can.Message(arbitration_id=0x800, is_extended_id=False, data=[0xAA]),
            can.Message(arbitration_id=-1, is_extended_id=False, data=[0xAA]),
            can.Message(arbitration_id=0x20000000, is_extended_id=True, data=[0xAA]),
            # the classic DLC digit is a data length of 0 to 8
            can.Message(arbitration_id=0x123, is_extended_id=False, data=[1] * 9),
            can.Message(
                arbitration_id=0x123,
                is_extended_id=False,
                is_remote_frame=True,
                dlc=9,
            ),
            # the DLC and the data that follows it must agree
            can.Message(
                arbitration_id=0x123, is_extended_id=False, dlc=2, data=[1, 2, 3]
            ),
            can.Message(arbitration_id=0x123, is_extended_id=False, dlc=3, data=[1]),
            # CAN FD data is at most 64 bytes
            can.Message(
                arbitration_id=0x123, is_extended_id=False, is_fd=True, data=[1] * 65
            ),
            can.Message(
                arbitration_id=0x123,
                is_extended_id=False,
                is_fd=True,
                dlc=12,
                data=[1] * 9,
            ),
            # CAN FD has no remote frames: this would go out as a classic one
            can.Message(
                arbitration_id=0x123,
                is_extended_id=False,
                is_fd=True,
                is_remote_frame=True,
                dlc=3,
            ),
        ):
            with self.subTest(msg=msg):
                self.serial._output_buffer = b""
                with self.assertRaises(can.CanOperationError):
                    self.bus.send(msg)
                self.assertEqual(self.serial.get_output_buffer(), b"")


    def test_send_fd_pads_to_valid_length(self):
        for bitrate_switch, command in ((False, b"d"), (True, b"b")):
            with self.subTest(bitrate_switch=bitrate_switch):
                msg = can.Message(
                    arbitration_id=0x123,
                    is_extended_id=False,
                    is_fd=True,
                    bitrate_switch=bitrate_switch,
                    data=[1] * 9,
                )
                self.bus.send(msg)
                self.assertEqual(
                    self.serial.get_output_buffer(),
                    command + b"1239" + b"01" * 9 + b"00" * 3 + b"\r",
                )

    def test_partial_recv(self):
        self.serial.set_input_buffer(b"T12ABCDEF")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNone(msg)

        self.serial.set_input_buffer(b"2AA55\rT12")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x12ABCDEF)
        self.assertEqual(msg.is_extended_id, True)
        self.assertEqual(msg.is_remote_frame, False)
        self.assertEqual(msg.dlc, 2)
        self.assertSequenceEqual(msg.data, [0xAA, 0x55])

        msg = self.bus.recv(TIMEOUT)
        self.assertIsNone(msg)

        self.serial.set_input_buffer(b"ABCDEF2AA55\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)

    def test_recv_malformed_frame_is_dropped(self):
        valid = b"t4563112233\r"
        for malformed in (
            b"t1238112233445566778\r",  # 15 of 16 data digits
            b"t12381\r",  # 1 of 16 data digits
            b"t1238112233\r",  # 3 of 8 data bytes
            b"T12ABCDEF8AABB\r",  # 2 of 8 data bytes
            b"d123F1122334455\r",  # 5 of 64 data bytes
            b"t12G2AA55\r",  # invalid identifier
            b"t123X\r",  # invalid DLC
            b"t123\r",  # no DLC
            b"R12\r",  # cut short inside the identifier
            b"t2320102\r",  # t12320102 with a digit of the identifier lost
            b"t1231AAt4561BB\r",  # two frames joined by a lost terminator
            b"t1233010203040506\r",  # more data than the DLC says
            b"t1239001122334455667788\r",  # classic DLC of 9
            b"T000001239001122334455667788\r",  # extended classic DLC of 9
            b"r1239\r",  # remote DLC of 9
            b"R000001239\r",  # extended remote DLC of 9
            b"t8000\r",  # standard identifier above 0x7FF
            b"T200000000\r",  # extended identifier above 0x1FFFFFFF
            b"t1232AABB12G4\r",  # a timestamp that is not hex
            b"t1232AABB+1A2\r",  # a timestamp with a sign
            b"t1232AABB 1A2\r",  # a timestamp with a space
            b"t1232AABB1_A2\r",  # a timestamp with an underscore
        ):
            with self.subTest(malformed=malformed):
                self.serial.set_input_buffer(malformed + valid)
                with self.assertLogs("can.interfaces.slcan", "WARNING"):
                    msg = self.bus.recv(1)
                self.assertIsNotNone(msg)
                self.assertEqual(msg.arbitration_id, 0x456)
                self.assertEqual(msg.dlc, 3)
                self.assertSequenceEqual(msg.data, [0x11, 0x22, 0x33])

    def test_recv_non_utf8_bytes_are_dropped(self):
        valid = b"t4563112233\r"
        for noise in (
            b"\xff\r",  # on its own
            b"\xfft1231AA\r",  # in front of a frame
            b"t123\xff1AA\r",  # inside a frame
        ):
            with self.subTest(noise=noise):
                self.serial.set_input_buffer(noise + valid)
                msg = self.bus.recv(1)
                self.assertIsNotNone(msg)
                self.assertEqual(msg.arbitration_id, 0x456)
                self.assertSequenceEqual(msg.data, [0x11, 0x22, 0x33])

    def test_recv_frame_with_timestamp(self):
        self.serial.set_input_buffer(b"t1232AABB1A2B\r")
        msg = self.bus.recv(TIMEOUT)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.dlc, 2)
        self.assertSequenceEqual(msg.data, [0xAA, 0xBB])

    def test_version(self):
        hw_ver, sw_ver = self.bus.get_version(0)
        self.assertEqual(b"V\r", self.serial.get_output_buffer())
        self.assertEqual(hw_ver, 10)
        self.assertEqual(sw_ver, 13)

    def test_serial_number(self):
        sn = self.bus.get_serial_number(0)
        self.assertEqual(b"N\r", self.serial.get_output_buffer())
        self.assertEqual(sn, "A123")


@unittest.mock.patch("serial.serial_for_url", SerialMock.serial_for_url)
def test_listen_only() -> None:
    """
    Test Scope:
        Listen-only mode of the slcan interface.
    Preconditions:
        A mocked serial port.
    Events:
        Create a listen-only bus and try to send a message.
    Evaluate:
        The channel is opened with the L command, send raises
        CanOperationError and nothing more is written.
    """
    bus = can.Bus(
        "loop://",
        interface="slcan",
        sleep_after_open=0,
        timeout=TIMEOUT,
        bitrate=500000,
        listen_only=True,
    )
    serial = cast("SerialMock", bus.serialPortOrig)
    assert serial.get_output_buffer() == b"L\r"

    with pytest.raises(can.CanOperationError):
        bus.send(can.Message(arbitration_id=0x123, data=[0xAA]))
    assert serial.get_output_buffer() == b"L\r"

    bus.shutdown()


if __name__ == "__main__":
    unittest.main()
