#!/usr/bin/env python

"""
Unit tests for the udp_multicast interface that do not need a multicast socket.
The socket layer is replaced by a mock, so they run on every host.

Run only this test:
pytest test/test_udp_multicast.py
"""

import unittest
from unittest.mock import patch

try:
    import msgpack
except ImportError:
    msgpack = None

import can
from can.interfaces.udp_multicast import UdpMulticastBus
from can.interfaces.udp_multicast import bus as udp_multicast_bus
from can.interfaces.udp_multicast.utils import is_msgpack_installed, pack_message


@unittest.skipUnless(
    is_msgpack_installed(raise_exception=False),
    "msgpack not installed",
)
class UdpMulticastBusTestCase(unittest.TestCase):
    SENDER = ("192.168.0.23", 43113)

    def setUp(self):
        # replace the socket layer so that no multicast group is joined
        patcher = patch.object(udp_multicast_bus, "GeneralPurposeUdpMulticastBus")
        # this is the GeneralPurposeUdpMulticastBus instance that self.bus reads from
        self.udp_socket = patcher.start().return_value
        self.addCleanup(patcher.stop)

        self.bus = UdpMulticastBus(channel=UdpMulticastBus.DEFAULT_GROUP_IPv4)
        self.addCleanup(self.bus.shutdown)

    def test_valid_message_is_received(self):
        sent = can.Message(arbitration_id=0x123, data=[1, 2, 3], is_extended_id=False)
        datagram = pack_message(sent)
        self.udp_socket.recv.return_value = (datagram, self.SENDER, 1.5)

        msg, already_filtered = self.bus._recv_internal(0.0)

        self.assertIsInstance(msg, can.Message)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.data, bytearray([1, 2, 3]))
        # the timestamp of the transport replaces the one packed into the datagram
        self.assertEqual(msg.timestamp, 1.5)
        self.assertFalse(already_filtered)

    def test_malformed_datagram_is_dropped(self):
        """
        A datagram that is not a valid message is bad input from another host and must
        not raise out of the bus, since that would stop a Notifier's receive thread.
        """
        malformed_datagrams = (
            b"\x00",  # a msgpack integer instead of a map
            b"",  # no data at all
            msgpack.packb({"arbitration_id": -1}),  # rejected by Message._check()
        )
        for data in malformed_datagrams:
            with self.subTest(data=data):
                self.udp_socket.recv.return_value = (data, self.SENDER, 0.0)

                with self.assertLogs(
                    "can.interfaces.udp_multicast.bus", level="WARNING"
                ) as logs:
                    self.assertEqual(self.bus._recv_internal(0.0), (None, False))

                # the sender is named so that the offending host can be found
                self.assertTrue(any(str(self.SENDER) in line for line in logs.output))

    def test_socket_error_is_still_raised(self):
        self.udp_socket.recv.side_effect = can.CanOperationError("socket went down")

        with self.assertRaises(can.CanOperationError):
            self.bus._recv_internal(0.0)
