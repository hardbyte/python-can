#!/usr/bin/env python

import queue
import socket
import threading
import unittest
from unittest import mock

import can
from can.interfaces.socketcand import socketcand


class TestConvertAsciiMessageToCanMessage(unittest.TestCase):
    def test_valid_frame_message(self):
        # Example: < frame 123 1680000000.0 01020304 >
        ascii_msg = "< frame 123 1680000000.0 01020304 >"
        msg = socketcand.convert_ascii_message_to_can_message(ascii_msg)
        self.assertIsInstance(msg, can.Message)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.timestamp, 1680000000.0)
        self.assertEqual(msg.data, bytearray([1, 2, 3, 4]))
        self.assertEqual(msg.dlc, 4)
        self.assertFalse(msg.is_extended_id)
        self.assertTrue(msg.is_rx)

    def test_valid_error_message(self):
        # Example: < error 1ABCDEF0 1680000001.0 >
        ascii_msg = "< error 1ABCDEF0 1680000001.0 >"
        msg = socketcand.convert_ascii_message_to_can_message(ascii_msg)
        self.assertIsInstance(msg, can.Message)
        self.assertEqual(msg.arbitration_id, 0x1ABCDEF0)
        self.assertEqual(msg.timestamp, 1680000001.0)
        self.assertEqual(msg.data, bytearray([0]))
        self.assertEqual(msg.dlc, 1)
        self.assertTrue(msg.is_extended_id)
        self.assertTrue(msg.is_error_frame)
        self.assertTrue(msg.is_rx)

    def test_invalid_message(self):
        ascii_msg = "< unknown 123 0.0 >"
        msg = socketcand.convert_ascii_message_to_can_message(ascii_msg)
        self.assertIsNone(msg)

    def test_missing_ending_character(self):
        ascii_msg = "< frame 123 1680000000.0 01020304"
        msg = socketcand.convert_ascii_message_to_can_message(ascii_msg)
        self.assertIsNone(msg)


class TestConvertCanMessageToAsciiMessage(unittest.TestCase):
    def test_standard_frame(self):
        msg = can.Message(
            arbitration_id=0x123, data=[0x01, 0x02, 0x03, 0x04], is_extended_id=False
        )
        self.assertEqual(
            socketcand.convert_can_message_to_ascii_message(msg),
            "< send 123 4 1 2 3 4 >",
        )

    def test_extended_frame(self):
        msg = can.Message(
            arbitration_id=0x1AAAAAAA, data=[0x01, 0xF1], is_extended_id=True
        )
        self.assertEqual(
            socketcand.convert_can_message_to_ascii_message(msg),
            "< send 1AAAAAAA 2 1 f1 >",
        )

    def test_remote_frame_is_refused(self):
        msg = can.Message(
            arbitration_id=0x403, is_remote_frame=True, is_extended_id=False
        )
        with self.assertRaises(can.CanOperationError):
            socketcand.convert_can_message_to_ascii_message(msg)

    def test_error_frame_is_refused(self):
        # "< send >" has no error flag, the error class would go out as the
        # identifier of a normal data frame
        msg = can.Message(
            arbitration_id=0x20000004, is_error_frame=True, data=[0, 0x10]
        )
        with self.assertRaises(can.CanOperationError):
            socketcand.convert_can_message_to_ascii_message(msg)

    def test_fd_frame_is_refused(self):
        # "< send >" has no CAN FD flags and socketcand rejects more than 8 bytes
        for length in (8, 12, 64):
            with self.subTest(length=length):
                msg = can.Message(
                    arbitration_id=0x123,
                    is_extended_id=False,
                    is_fd=True,
                    data=bytes(range(length)),
                )
                with self.assertRaises(can.CanOperationError):
                    socketcand.convert_can_message_to_ascii_message(msg)


class TestHandshake(unittest.TestCase):
    """The server replies arrive on a TCP stream, so a read can hold part
    of a reply or a reply followed by frames."""

    def _serve(self, chunks, close=False):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)

        def run():
            conn, _ = server.accept()
            with conn:
                for expected_cmd, reply_chunks in chunks:
                    if expected_cmd:
                        received = b""
                        while not received.endswith(b">"):
                            received += conn.recv(256)
                        self.assertEqual(received.decode("ascii"), expected_cmd)
                    for chunk in reply_chunks:
                        conn.sendall(chunk.encode("ascii"))
                        threading.Event().wait(0.05)
                # wait for the client to close the connection
                while not close and conn.recv(256):
                    pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        return server.getsockname()[1]

    def test_frames_in_same_read_as_rawmode_ok(self):
        port = self._serve(
            [
                (None, ["< hi >"]),
                ("< open can0 >", ["< ok >"]),
                ("< rawmode >", ["< ok >< frame 123 1680000000.0 0102 >"]),
            ]
        )
        with can.Bus(
            interface="socketcand", channel="can0", host="127.0.0.1", port=port
        ) as bus:
            msg = bus.recv(timeout=1)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.data, bytearray([1, 2]))
        self.assertEqual(msg.channel, "can0")

    def test_reply_split_over_reads(self):
        port = self._serve(
            [
                (None, ["< h", "i >"]),
                ("< open can0 >", ["< o", "k >"]),
                ("< rawmode >", ["< ok >"]),
            ]
        )
        with can.Bus(
            interface="socketcand", channel="can0", host="127.0.0.1", port=port
        ) as bus:
            self.assertIsNone(bus.recv(timeout=0.1))

    def test_unexpected_reply_raises(self):
        port = self._serve(
            [
                (None, ["< hi >"]),
                ("< open can0 >", ["< error could not open bus >"]),
            ]
        )
        with self.assertRaises(can.CanError):
            can.Bus(interface="socketcand", channel="can0", host="127.0.0.1", port=port)

    def test_non_socketcand_server_raises(self):
        # e.g. the port belongs to another service that keeps the connection open
        port = self._serve([(None, ["SSH-2.0-OpenSSH_9.6\r\n"])])
        with self.assertRaises(can.CanInitializationError):
            can.Bus(interface="socketcand", channel="can0", host="127.0.0.1", port=port)

    def test_recv_raises_after_server_closed(self):
        port = self._serve(
            [
                (None, ["< hi >"]),
                ("< open can0 >", ["< ok >"]),
                # the server sends a split frame and closes in the middle of another
                (
                    "< rawmode >",
                    ["< ok >", "< frame 1", "23 1.0 01 >< frame 124 2.0 02 >< fr"],
                ),
            ],
            close=True,
        )
        with can.Bus(
            interface="socketcand", channel="can0", host="127.0.0.1", port=port
        ) as bus:
            self.assertEqual(bus.recv(timeout=1).arbitration_id, 0x123)
            self.assertEqual(bus.recv(timeout=1).arbitration_id, 0x124)
            with self.assertRaisesRegex(can.CanOperationError, "closed"):
                bus.recv(timeout=1)

    def test_notifier_reports_closed_connection(self):
        port = self._serve(
            [
                (None, ["< hi >"]),
                ("< open can0 >", ["< ok >"]),
                ("< rawmode >", ["< ok >"]),
            ],
            close=True,
        )
        errors = queue.SimpleQueue()
        listener = can.BufferedReader()
        listener.on_error = errors.put
        with (
            can.Bus(
                interface="socketcand", channel="can0", host="127.0.0.1", port=port
            ) as bus,
            can.Notifier(bus, [listener], timeout=0.1),
        ):
            self.assertIsInstance(errors.get(timeout=2), can.CanOperationError)


class TestDetectBeacon(unittest.TestCase):
    """Anyone on the network can send a datagram to the beacon port, so a
    malformed one must not end the search for socketcand servers."""

    BEACON = (
        b'<CANBeacon name="host" type="SocketCAN" description="socketcand">'
        b"<URL>can://192.168.0.2:29536</URL>"
        b'<Bus name="vcan0"/>'
        b"</CANBeacon>"
    )

    def _detect(self, *datagrams):
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.recv.side_effect = list(datagrams)
        with (
            mock.patch.object(socketcand.socket, "socket", return_value=sock),
            mock.patch.object(
                socketcand.select, "select", return_value=([sock], [], [])
            ),
        ):
            return socketcand.detect_beacon(timeout_ms=1000)

    def test_valid_beacon(self):
        self.assertEqual(
            self._detect(self.BEACON),
            [
                {
                    "interface": "socketcand",
                    "host": "192.168.0.2",
                    "port": 29536,
                    "channel": "vcan0",
                }
            ],
        )

    def test_malformed_datagram_is_ignored(self):
        malformed = {
            "not UTF-8": b"\xff\xfe",
            "not XML": b"hello",
            "bus without name": b"<CANBeacon><Bus/></CANBeacon>",
            "invalid port": (
                b"<CANBeacon><URL>can://192.168.0.3:99999</URL>"
                b'<Bus name="can0"/></CANBeacon>'
            ),
        }
        for reason, datagram in malformed.items():
            with self.subTest(reason):
                configs = self._detect(datagram, self.BEACON)
                self.assertEqual([c["host"] for c in configs], ["192.168.0.2"])


if __name__ == "__main__":
    unittest.main()
