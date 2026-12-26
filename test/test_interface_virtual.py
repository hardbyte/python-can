#!/usr/bin/env python

"""
This module tests :meth:`can.interface.virtual`.
"""

import unittest
from concurrent.futures import ThreadPoolExecutor

import pytest

from can import Bus, CanOperationError, Message

EXAMPLE_MSG1 = Message(timestamp=1639739471.5565314, arbitration_id=0x481, data=b"\x01")


class TestMessageFiltering(unittest.TestCase):
    def setUp(self):
        self.node1 = Bus("test", interface="virtual", preserve_timestamps=True)
        self.node2 = Bus("test", interface="virtual")

    def tearDown(self):
        self.node1.shutdown()
        self.node2.shutdown()

    def test_sendmsg(self):
        self.node2.send(EXAMPLE_MSG1)
        r = self.node1.recv(0.1)
        assert r.timestamp != EXAMPLE_MSG1.timestamp
        assert r.arbitration_id == EXAMPLE_MSG1.arbitration_id
        assert r.data == EXAMPLE_MSG1.data

    def test_sendmsg_preserve_timestamp(self):
        self.node1.send(EXAMPLE_MSG1)
        r = self.node2.recv(0.1)
        assert r.timestamp == EXAMPLE_MSG1.timestamp
        assert r.arbitration_id == EXAMPLE_MSG1.arbitration_id
        assert r.data == EXAMPLE_MSG1.data


def test_listen_only() -> None:
    """
    Test Scope:
        Listen-only mode of the virtual interface.
    Preconditions:
        A listen-only bus and a normal bus on the same virtual channel.
    Events:
        The normal bus sends a message, then the listen-only bus tries to send one
        and to switch listen_only off.
    Evaluate:
        Only the listen-only bus reports listen_only, it receives the message,
        its own send raises CanOperationError and nothing reaches the normal bus.
        Setting listen_only raises NotImplementedError.
    """
    with (
        Bus("listen_only", interface="virtual", listen_only=True) as listener,
        Bus("listen_only", interface="virtual") as sender,
    ):
        assert listener.listen_only
        assert not sender.listen_only

        sender.send(EXAMPLE_MSG1)
        received = listener.recv(0.1)
        assert received is not None
        assert received.arbitration_id == EXAMPLE_MSG1.arbitration_id

        with pytest.raises(CanOperationError):
            listener.send(EXAMPLE_MSG1)
        assert sender.recv(0) is None

        with pytest.raises(NotImplementedError):
            listener.listen_only = False


def test_shutdown_during_send() -> None:
    """
    Test Scope:
        Delivery to the remaining receivers when a receiver shuts down.
    Preconditions:
        Two receivers with full queues between the first and last receivers.
    Events:
        After the first receiver gets the second message, shut it down and
        close the second full queue before draining the first full queue.
    Evaluate:
        Both remaining receivers get the second message.
    """
    with (
        Bus("shutdown", interface="virtual") as sender,
        Bus("shutdown", interface="virtual") as first,
        Bus("shutdown", interface="virtual", rx_queue_size=1) as slow,
        Bus("shutdown", interface="virtual", rx_queue_size=1) as leaving,
        Bus("shutdown", interface="virtual") as last,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        sender.send(EXAMPLE_MSG1, timeout=0)
        assert first.recv(0) is not None
        assert last.recv(0) is not None

        # The sender cannot reach leaving or last until slow has room.
        pending = executor.submit(sender.send, EXAMPLE_MSG1, timeout=2)
        assert first.recv(1) is not None
        first.shutdown()
        leaving.shutdown()
        assert slow.recv(0) is not None
        pending.result()

        assert slow.recv(0) is not None
        assert last.recv(0) is not None


if __name__ == "__main__":
    unittest.main()
