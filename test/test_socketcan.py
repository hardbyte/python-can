#!/usr/bin/env python

"""
Test functions in `can.interfaces.socketcan.socketcan`.
"""

import ctypes
import errno
import os
import select
import socket
import struct
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import ExitStack
from unittest.mock import Mock, patch

import can
from can.interfaces.socketcan.constants import (
    CAN_BCM_TX_DELETE,
    CAN_BCM_TX_SETUP,
    SETTIMER,
    SO_TIMESTAMPNS,
    STARTTIMER,
    TX_COUNTEVT,
)
from can.interfaces.socketcan.socketcan import (
    RECEIVED_TIMESTAMP_STRUCT,
    BcmMsgHead,
    SocketcanBus,
    bcm_header_factory,
    bind_socket,
    build_bcm_header,
    build_bcm_transmit_header,
    build_bcm_tx_delete_header,
    build_bcm_update_header,
    build_can_frame,
    capture_message,
)

from .config import IS_LINUX, IS_PYPY, IS_WINDOWS, TEST_INTERFACE_SOCKETCAN

if IS_WINDOWS:

    def get_fd_limit() -> int:
        """Get the current limit on the number of file descriptors."""
        return ctypes.CDLL("msvcrt")._getmaxstdio()

else:
    import resource

    def get_fd_limit() -> int:
        """Get the current limit on the number of file descriptors."""
        return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


class SocketCANTest(unittest.TestCase):
    def setUp(self):
        self._ctypes_sizeof = ctypes.sizeof
        self._ctypes_alignment = ctypes.alignment

    @unittest.skipIf(sys.version_info >= (3, 14), "Fails on Python 3.14 or newer")
    @patch("ctypes.sizeof")
    @patch("ctypes.alignment")
    def test_bcm_header_factory_32_bit_sizeof_long_4_alignof_long_4(
        self, ctypes_sizeof, ctypes_alignment
    ):
        """This tests a 32-bit platform (ex. Debian Stretch on i386), where:

        * sizeof(long) == 4
        * sizeof(long long) == 8
        * alignof(long) == 4
        * alignof(long long) == 4
        """

        def side_effect_ctypes_sizeof(value):
            type_to_size = {
                ctypes.c_longlong: 8,
                ctypes.c_long: 4,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 8,
            }
            return type_to_size[value]

        def side_effect_ctypes_alignment(value):
            type_to_alignment = {
                ctypes.c_longlong: 4,
                ctypes.c_long: 4,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 4,
            }
            return type_to_alignment[value]

        ctypes_sizeof.side_effect = side_effect_ctypes_sizeof
        ctypes_alignment.side_effect = side_effect_ctypes_alignment

        fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
        ]
        BcmMsgHead = bcm_header_factory(fields)

        expected_fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
            # We expect 4 bytes of padding
            ("pad_0", ctypes.c_uint8),
            ("pad_1", ctypes.c_uint8),
            ("pad_2", ctypes.c_uint8),
            ("pad_3", ctypes.c_uint8),
        ]
        self.assertEqual(expected_fields, BcmMsgHead._fields_)

    @unittest.skipIf(sys.version_info >= (3, 14), "Fails on Python 3.14 or newer")
    @patch("ctypes.sizeof")
    @patch("ctypes.alignment")
    def test_bcm_header_factory_32_bit_sizeof_long_4_alignof_long_long_8(
        self, ctypes_sizeof, ctypes_alignment
    ):
        """This tests a 32-bit platform (ex. Raspbian Stretch on armv7l), where:

        * sizeof(long) == 4
        * sizeof(long long) == 8
        * alignof(long) == 4
        * alignof(long long) == 8
        """

        def side_effect_ctypes_sizeof(value):
            type_to_size = {
                ctypes.c_longlong: 8,
                ctypes.c_long: 4,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 8,
            }
            return type_to_size[value]

        def side_effect_ctypes_alignment(value):
            type_to_alignment = {
                ctypes.c_longlong: 8,
                ctypes.c_long: 4,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 8,
            }
            return type_to_alignment[value]

        ctypes_sizeof.side_effect = side_effect_ctypes_sizeof
        ctypes_alignment.side_effect = side_effect_ctypes_alignment

        fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
        ]
        BcmMsgHead = bcm_header_factory(fields)

        expected_fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
            # We expect 4 bytes of padding
            ("pad_0", ctypes.c_uint8),
            ("pad_1", ctypes.c_uint8),
            ("pad_2", ctypes.c_uint8),
            ("pad_3", ctypes.c_uint8),
        ]
        self.assertEqual(expected_fields, BcmMsgHead._fields_)

    @unittest.skipIf(sys.version_info >= (3, 14), "Fails on Python 3.14 or newer")
    @patch("ctypes.sizeof")
    @patch("ctypes.alignment")
    def test_bcm_header_factory_64_bit_sizeof_long_8_alignof_long_8(
        self, ctypes_sizeof, ctypes_alignment
    ):
        """This tests a 64-bit platform (ex. Ubuntu 18.04 on x86_64), where:

        * sizeof(long) == 8
        * sizeof(long long) == 8
        * alignof(long) == 8
        * alignof(long long) == 8
        """

        def side_effect_ctypes_sizeof(value):
            type_to_size = {
                ctypes.c_longlong: 8,
                ctypes.c_long: 8,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 8,
            }
            return type_to_size[value]

        def side_effect_ctypes_alignment(value):
            type_to_alignment = {
                ctypes.c_longlong: 8,
                ctypes.c_long: 8,
                ctypes.c_uint8: 1,
                ctypes.c_uint16: 2,
                ctypes.c_uint32: 4,
                ctypes.c_uint64: 8,
            }
            return type_to_alignment[value]

        ctypes_sizeof.side_effect = side_effect_ctypes_sizeof
        ctypes_alignment.side_effect = side_effect_ctypes_alignment

        fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
        ]
        BcmMsgHead = bcm_header_factory(fields)

        expected_fields = [
            ("opcode", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("count", ctypes.c_uint32),
            # We expect 4 bytes of padding
            ("pad_0", ctypes.c_uint8),
            ("pad_1", ctypes.c_uint8),
            ("pad_2", ctypes.c_uint8),
            ("pad_3", ctypes.c_uint8),
            ("ival1_tv_sec", ctypes.c_long),
            ("ival1_tv_usec", ctypes.c_long),
            ("ival2_tv_sec", ctypes.c_long),
            ("ival2_tv_usec", ctypes.c_long),
            ("can_id", ctypes.c_uint32),
            ("nframes", ctypes.c_uint32),
        ]
        self.assertEqual(expected_fields, BcmMsgHead._fields_)

    def test_build_bcm_header(self):
        def _find_u32_fmt_char() -> str:
            for _fmt in ("H", "I", "L", "Q"):
                if struct.calcsize(_fmt) == 4:
                    return _fmt

        def _standard_size_little_endian_to_native(data: bytes) -> bytes:
            std_le_fmt = "<IIIllllII"
            native_fmt = "@" + std_le_fmt[1:].replace("I", _find_u32_fmt_char())
            aligned_data = struct.pack(native_fmt, *struct.unpack(std_le_fmt, data))
            padded_data = aligned_data + b"\x00" * ((8 - len(aligned_data) % 8) % 8)
            return padded_data

        expected_result = _standard_size_little_endian_to_native(
            b"\x02\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x01\x04\x00\x00"
            b"\x01\x00\x00\x00"
        )

        self.assertEqual(
            expected_result,
            build_bcm_header(
                opcode=CAN_BCM_TX_DELETE,
                flags=0,
                count=0,
                ival1_seconds=0,
                ival1_usec=0,
                ival2_seconds=0,
                ival2_usec=0,
                can_id=0x401,
                nframes=1,
            ),
        )

    def test_build_bcm_tx_delete_header(self):
        can_id = 0x401
        flags = 0
        bcm_buffer = build_bcm_tx_delete_header(can_id=can_id, flags=flags)
        result = BcmMsgHead.from_buffer_copy(bcm_buffer)

        self.assertEqual(CAN_BCM_TX_DELETE, result.opcode)
        self.assertEqual(flags, result.flags)
        self.assertEqual(0, result.count)
        self.assertEqual(0, result.ival1_tv_sec)
        self.assertEqual(0, result.ival1_tv_usec)
        self.assertEqual(0, result.ival2_tv_sec)
        self.assertEqual(0, result.ival2_tv_usec)
        self.assertEqual(can_id, result.can_id)
        self.assertEqual(1, result.nframes)

    def test_build_bcm_transmit_header_initial_period_0(self):
        can_id = 0x401
        flags = 0
        count = 42
        bcm_buffer = build_bcm_transmit_header(
            can_id=can_id,
            count=count,
            initial_period=0,
            subsequent_period=2,
            msg_flags=flags,
        )
        result = BcmMsgHead.from_buffer_copy(bcm_buffer)

        self.assertEqual(CAN_BCM_TX_SETUP, result.opcode)
        # SETTIMER and STARTTIMER should be added to the initial flags
        self.assertEqual(flags | SETTIMER | STARTTIMER, result.flags)
        self.assertEqual(count, result.count)
        self.assertEqual(0, result.ival1_tv_sec)
        self.assertEqual(0, result.ival1_tv_usec)
        self.assertEqual(2, result.ival2_tv_sec)
        self.assertEqual(0, result.ival2_tv_usec)
        self.assertEqual(can_id, result.can_id)
        self.assertEqual(1, result.nframes)

    def test_build_bcm_transmit_header_initial_period_1_24(self):
        can_id = 0x401
        flags = 0
        count = 42
        bcm_buffer = build_bcm_transmit_header(
            can_id=can_id,
            count=count,
            initial_period=1.24,
            subsequent_period=2,
            msg_flags=flags,
        )
        result = BcmMsgHead.from_buffer_copy(bcm_buffer)

        self.assertEqual(CAN_BCM_TX_SETUP, result.opcode)
        # SETTIMER, STARTTIMER, TX_COUNTEVT should be added to the initial flags
        self.assertEqual(flags | SETTIMER | STARTTIMER | TX_COUNTEVT, result.flags)
        self.assertEqual(count, result.count)
        self.assertEqual(1, result.ival1_tv_sec)
        self.assertEqual(240000, result.ival1_tv_usec)
        self.assertEqual(2, result.ival2_tv_sec)
        self.assertEqual(0, result.ival2_tv_usec)
        self.assertEqual(can_id, result.can_id)
        self.assertEqual(1, result.nframes)

    def test_build_bcm_update_header(self):
        can_id = 0x401
        flags = 0
        bcm_buffer = build_bcm_update_header(can_id=can_id, msg_flags=flags)
        result = BcmMsgHead.from_buffer_copy(bcm_buffer)

        self.assertEqual(CAN_BCM_TX_SETUP, result.opcode)
        self.assertEqual(flags, result.flags)
        self.assertEqual(0, result.count)
        self.assertEqual(0, result.ival1_tv_sec)
        self.assertEqual(0, result.ival1_tv_usec)
        self.assertEqual(0, result.ival2_tv_sec)
        self.assertEqual(0, result.ival2_tv_usec)
        self.assertEqual(can_id, result.can_id)
        self.assertEqual(1, result.nframes)

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "Only run when vcan0 is available")
    def test_bus_creation_can(self):
        bus = can.Bus(interface="socketcan", channel="vcan0", fd=False)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_20)

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "Only run when vcan0 is available")
    def test_bus_creation_can_fd(self):
        bus = can.Bus(interface="socketcan", channel="vcan0", fd=True)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_FD)

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "Only run when vcan0 is available")
    def test_can_filters_apply_from_bind(self):
        """
        Test Scope:
            Kernel filtering of frames that arrive while SocketcanBus is created.
        Preconditions:
            A sender bus on vcan0. bind_socket is wrapped so that the sender
            transmits ID 0x88 and then ID 0x7FF right after the receiving
            socket is bound.
        Events:
            Create a bus on vcan0 with can_filters for ID 0x700/0x700, then
            receive twice with a timeout of 0.1 s.
        Evaluate:
            The first recv() returns ID 0x7FF and the second returns None: the
            non-matching frame sent before it was not queued.
        """
        sender = can.Bus(interface="socketcan", channel="vcan0")
        self.addCleanup(sender.shutdown)

        def bind_then_send(sock, channel):
            bind_socket(sock, channel)
            sender.send(can.Message(arbitration_id=0x88, is_extended_id=False))
            sender.send(can.Message(arbitration_id=0x7FF, is_extended_id=False))

        with patch(
            "can.interfaces.socketcan.socketcan.bind_socket", side_effect=bind_then_send
        ):
            bus = can.Bus(
                interface="socketcan",
                channel="vcan0",
                can_filters=[{"can_id": 0x700, "can_mask": 0x700}],
            )
        self.addCleanup(bus.shutdown)

        self.assertEqual(bus.recv(0.1).arbitration_id, 0x7FF)
        self.assertIsNone(bus.recv(0.1))

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "Only run when vcan0 is available")
    def test_recv_timeout_does_not_busy_wait(self):
        """
        Test Scope:
            CPU usage of SocketcanBus.recv() while waiting for a message.
        Preconditions:
            A bus on vcan0.
        Events:
            Call recv() with a timeout of 0.2 s.
        Evaluate:
            The calling thread used less than 0.05 s of CPU time during recv(),
            i.e. it blocked instead of polling in a loop.
        """
        with can.Bus(interface="socketcan", channel="vcan0") as bus:
            start = time.thread_time()
            bus.recv(0.2)
            self.assertLess(time.thread_time() - start, 0.05)

    @unittest.skipUnless(IS_LINUX and IS_PYPY, "Only test when run on Linux with PyPy")
    def test_pypy_socketcan_support(self):
        """Wait for PyPy raw CAN socket support

        This test shall document raw CAN socket support under PyPy. Once this test fails, it is likely that PyPy
        either implemented raw CAN socket support or at least changed the error that is thrown.
        https://github.com/pypy/pypy/issues/3808
        https://github.com/hardbyte/python-can/issues/1479
        """
        try:
            can.Bus(interface="socketcan", channel="vcan0", bitrate=500000)
        except OSError as e:
            if "unknown address family" not in str(e):
                warnings.warn(
                    "Please check if PyPy has implemented raw CAN socket support! "
                    "See: https://github.com/pypy/pypy/issues/3808"
                )

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "Only run when vcan0 is available")
    @unittest.skipUnless(
        get_fd_limit() > 1024,
        "Only run when the system supports high file limit",
    )
    def test_high_socket_fileno(self):
        """send() and recv() succeed when socket fileno > 1023."""
        num_open_files = len(os.listdir("/proc/self/fd"))
        num_files_to_open = 1024 - num_open_files
        with ExitStack() as stack:
            for _ in range(num_files_to_open):
                stack.enter_context(tempfile.TemporaryFile())

            bus1 = can.Bus(interface="socketcan", channel="vcan0")
            bus2 = can.Bus(interface="socketcan", channel="vcan0")
            msg = can.Message(
                is_extended_id=False,
                arbitration_id=0x100,
                data=[1, 2, 3, 4, 5, 6, 7, 8],
            )

            timeout = 1.0 if IS_PYPY else 0.1
            bus1.send(msg)
            recv_msg = bus2.recv(timeout)
            self.assertIsNotNone(recv_msg)
            self.assertEqual(recv_msg.arbitration_id, 0x100)
            self.assertEqual(recv_msg.data, bytearray([1, 2, 3, 4, 5, 6, 7, 8]))

    def test_capture_message(self):
        ancillary_data = [
            (
                socket.SOL_SOCKET,
                SO_TIMESTAMPNS,
                RECEIVED_TIMESTAMP_STRUCT.pack(1_700_000_000, 123_456_000),
            )
        ]
        defaults = {"timestamp": 1_700_000_000.123456, "is_extended_id": False}
        # Every pair of boolean fields differs in at least one message, so swapped
        # arguments in the Message() call of capture_message() cannot go unnoticed.
        for kwargs in (
            {"arbitration_id": 0x123, "channel": "vcan0", "data": [1, 2, 3]},
            {"arbitration_id": 0x1ABCDEF, "is_extended_id": True, "is_rx": False},
            {"arbitration_id": 0x7FF, "is_remote_frame": True, "dlc": 4},
            {"arbitration_id": 0x004, "is_error_frame": True, "data": bytes(8)},
            {"arbitration_id": 0x456, "is_fd": True, "data": range(12)},
            {"arbitration_id": 0x456, "is_fd": True, "bitrate_switch": True},
            {"arbitration_id": 0x456, "is_fd": True, "error_state_indicator": True},
        ):
            with self.subTest(**kwargs):
                expected = can.Message(**{**defaults, **kwargs})
                sock = Mock()
                sock.recvmsg.return_value = (
                    build_can_frame(expected),
                    ancillary_data,
                    0 if expected.is_rx else socket.MSG_DONTROUTE,
                    ("vcan0",),
                )

                received = capture_message(
                    sock, get_channel=expected.channel is not None
                )

                self.assertTrue(
                    received.equals(expected), f"{received!r} != {expected!r}"
                )

    @staticmethod
    def _bus_with_mock_socket(send_side_effect) -> SocketcanBus:
        bus = SocketcanBus.__new__(SocketcanBus)
        bus.channel = "vcan0"
        bus.socket = Mock()
        bus.socket.send.side_effect = send_side_effect
        bus._tx_epoll = Mock()
        bus._tx_epoll.poll.return_value = [(3, select.EPOLLOUT)]
        return bus

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_retries_on_enobufs(self):
        """send() retries while the device queue is full (ENOBUFS) until the timeout"""
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        frame_len = len(build_can_frame(msg))
        enobufs = OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS))
        bus = self._bus_with_mock_socket([enobufs, enobufs, frame_len])

        with patch("time.sleep") as sleep:
            bus.send(msg, timeout=1.0)

        self.assertEqual(bus.socket.send.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_raises_enobufs_after_timeout(self):
        """send() gives up with the ENOBUFS error once the timeout has expired"""
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        enobufs = OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS))

        # with a zero timeout the error is raised right away
        bus = self._bus_with_mock_socket(enobufs)
        with self.assertRaises(can.CanOperationError) as ctx:
            bus.send(msg, timeout=0)
        self.assertEqual(ctx.exception.error_code, errno.ENOBUFS)
        self.assertEqual(bus.socket.send.call_count, 1)

        # with a timeout it keeps retrying until the timeout has expired
        bus = self._bus_with_mock_socket(enobufs)
        with self.assertRaises(can.CanOperationError) as ctx:
            bus.send(msg, timeout=0.05)
        self.assertEqual(ctx.exception.error_code, errno.ENOBUFS)
        self.assertGreater(bus.socket.send.call_count, 1)

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_does_not_retry_other_errors(self):
        """send() does not retry errors other than ENOBUFS"""
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        bus = self._bus_with_mock_socket(OSError(errno.ENETDOWN, "Network is down"))

        with self.assertRaises(can.CanOperationError) as ctx:
            bus.send(msg, timeout=1.0)
        self.assertEqual(ctx.exception.error_code, errno.ENETDOWN)
        self.assertEqual(bus.socket.send.call_count, 1)

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_without_timeout_waits_until_writable(self):
        # send(timeout=None) waits indefinitely, as documented by BusABC.
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        bus = self._bus_with_mock_socket([16])
        bus._tx_epoll.poll.side_effect = [[], [(3, select.EPOLLOUT)]]

        bus.send(msg, timeout=None)

        self.assertEqual(bus.socket.send.call_count, 1)
        self.assertEqual(
            [call.args[0] for call in bus._tx_epoll.poll.call_args_list],
            [-1, -1],
        )

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_without_timeout_retries_enobufs(self):
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        enobufs = OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS))
        bus = self._bus_with_mock_socket([enobufs, 16])

        with patch("can.interfaces.socketcan.socketcan.time.sleep") as sleep:
            bus.send(msg, timeout=None)

        self.assertEqual(bus.socket.send.call_count, 2)
        sleep.assert_called_once()

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_surfaces_epoll_error_events(self):
        # EPOLLERR/EPOLLHUP must not be masked as a full buffer.
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        for event in (select.EPOLLERR, select.EPOLLHUP):
            with self.subTest(event=event):
                error = OSError(errno.ENETDOWN, os.strerror(errno.ENETDOWN))
                bus = self._bus_with_mock_socket(error)
                bus._tx_epoll.poll.return_value = [(3, event)]

                with self.assertRaises(can.CanOperationError) as ctx:
                    bus.send(msg, timeout=1)

                self.assertEqual(ctx.exception.error_code, errno.ENETDOWN)
                self.assertEqual(bus.socket.send.call_count, 1)

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_rejects_negative_timeout(self):
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        bus = self._bus_with_mock_socket([16])

        with self.assertRaises(ValueError):
            bus.send(msg, timeout=-1)

        bus._tx_epoll.poll.assert_not_called()
        bus.socket.send.assert_not_called()

    @unittest.skipUnless(IS_LINUX, "epoll is only available on Linux")
    def test_send_zero_timeout_raises_when_not_writable(self):
        msg = can.Message(arbitration_id=0x123, data=[1, 2, 3])
        bus = self._bus_with_mock_socket([16])
        bus._tx_epoll.poll.return_value = []

        with self.assertRaises(can.CanOperationError):
            bus.send(msg, timeout=0)

        bus._tx_epoll.poll.assert_called_once_with(0.0)
        bus.socket.send.assert_not_called()

    def test_recv_raises_pending_socket_error(self):
        """
        Test Scope:
            SocketcanBus.recv() when the socket reports an error but no data,
            as it does when the CAN interface goes down.
        Preconditions:
            A bus with a mocked socket whose recvmsg() raises ENETDOWN and a
            mocked epoll that reports only EPOLLERR.
        Events:
            Call recv() with a timeout of 0.1 s.
        Evaluate:
            recv() raises CanOperationError with error code ENETDOWN.
        """
        bus = SocketcanBus.__new__(SocketcanBus)
        bus.channel = "vcan0"
        bus._is_filtered = False
        bus.socket = Mock()
        bus.socket.recvmsg.side_effect = OSError(errno.ENETDOWN, "Network is down")
        bus._rx_epoll = Mock()
        bus._rx_epoll.poll.return_value = [(3, select.EPOLLERR)]

        with self.assertRaises(can.CanOperationError) as ctx:
            bus.recv(timeout=0.1)
        self.assertEqual(ctx.exception.error_code, errno.ENETDOWN)

    def test_init_ignores_so_timestampns_oserror(self):
        """SocketcanBus.__init__ tolerates ENOPROTOOPT on SO_TIMESTAMPNS."""
        mock_socket = Mock()
        mock_socket.fileno.return_value = 3

        def setsockopt_side_effect(level, optname, value):
            if level == socket.SOL_SOCKET and optname == SO_TIMESTAMPNS:
                raise OSError(errno.ENOPROTOOPT, "Protocol not available")

        mock_socket.setsockopt.side_effect = setsockopt_side_effect
        mock_epoll = Mock()
        mock_epoll.closed = False

        with (
            patch(
                "can.interfaces.socketcan.socketcan.create_socket",
                return_value=mock_socket,
            ),
            patch("can.interfaces.socketcan.socketcan.bind_socket"),
            patch(
                "can.interfaces.socketcan.socketcan.select.epoll",
                create=True,
                return_value=mock_epoll,
            ),
            patch(
                "can.interfaces.socketcan.socketcan.select.EPOLLIN",
                1,
                create=True,
            ),
            patch(
                "can.interfaces.socketcan.socketcan.select.EPOLLOUT",
                4,
                create=True,
            ),
        ):
            bus = SocketcanBus(channel="vcan0")
            bus.shutdown()

    def test_capture_message_without_ancillary_data(self):
        """capture_message falls back to time.time() if ancillary_data is empty."""
        expected = can.Message(
            timestamp=1_700_000_000.5,
            arbitration_id=0x123,
            is_extended_id=False,
            data=[1, 2, 3],
        )
        sock = Mock()
        sock.recvmsg.return_value = (build_can_frame(expected), [], 0, ("vcan0",))

        with patch(
            "can.interfaces.socketcan.socketcan.time.time",
            return_value=1_700_000_000.5,
        ):
            received = capture_message(sock)

        self.assertIsNotNone(received)
        self.assertTrue(received.equals(expected), f"{received!r} != {expected!r}")

    def test_bind_socket_adds_channel_to_oserror(self):
        """bind_socket() keeps the original OSError and notes the channel"""
        sock = Mock()
        sock.bind.side_effect = OSError(errno.ENODEV, "No such device")

        with self.assertRaises(OSError) as ctx:
            bind_socket(sock, "vcan42")

        sock.bind.assert_called_once_with(("vcan42",))
        # the error stays a plain OSError, so callers can still inspect it
        self.assertEqual(ctx.exception.errno, errno.ENODEV)
        self.assertEqual(ctx.exception.strerror, "No such device")
        self.assertTrue(
            any("vcan42" in note for note in ctx.exception.__notes__),
            f"channel missing from {ctx.exception.__notes__!r}",
        )


if __name__ == "__main__":
    unittest.main()
