"""Exercise asyncio's file-descriptor receive path without CAN hardware."""

import asyncio
import socket
import unittest
from collections import deque

import can


class ReadableBus(can.BusABC):
    """Use a real selectable socket to signal queued backend results."""

    def __init__(self):
        self.reader, self.writer = socket.socketpair()
        self.results = deque()
        super().__init__(channel="async-error-test")

    def send(self, msg, timeout=None):
        raise NotImplementedError

    def fileno(self):
        return self.reader.fileno()

    def inject(self, result):
        self.results.append(result)
        self.writer.sendall(b"x")

    def _recv_internal(self, timeout):
        self.reader.recv(1)
        result = self.results.popleft()
        if isinstance(result, Exception):
            raise result
        return result, True

    def shutdown(self):
        super().shutdown()
        self.reader.close()
        self.writer.close()


class AsyncReceiveErrorTest(unittest.IsolatedAsyncioTestCase):
    async def test_receive_error_reaches_buffered_reader_in_order(self):
        loop = asyncio.get_running_loop()
        if not isinstance(loop, asyncio.SelectorEventLoop):
            self.skipTest("requires a selectable file-descriptor event loop")
        loop_errors = []
        loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
        reader = can.AsyncBufferedReader()
        first = can.Message(arbitration_id=1)
        following = can.Message(arbitration_id=2)
        failure = can.CanOperationError("interface disconnected")
        with ReadableBus() as bus, can.Notifier(bus, [reader], loop=loop) as notifier:
            self.assertIn(bus.fileno(), notifier._readers)
            bus.inject(first)
            bus.inject(failure)
            bus.inject(following)
            self.assertIs(await asyncio.wait_for(reader.get_message(), 1), first)
            with self.assertRaises(can.CanOperationError) as caught:
                await asyncio.wait_for(anext(reader), 1)
            self.assertIs(caught.exception, failure)
            self.assertIs(await asyncio.wait_for(reader.get_message(), 1), following)
            self.assertIs(notifier.exception, failure)
        self.assertEqual(loop_errors, [])

    async def test_unhandled_receive_error_reaches_loop(self):
        loop = asyncio.get_running_loop()
        if not isinstance(loop, asyncio.SelectorEventLoop):
            self.skipTest("requires a selectable file-descriptor event loop")
        failed = loop.create_future()
        loop.set_exception_handler(lambda _loop, context: failed.set_result(context))
        failure = can.CanOperationError("interface disconnected")
        with ReadableBus() as bus, can.Notifier(bus, [], loop=loop) as notifier:
            bus.inject(failure)
            context = await asyncio.wait_for(failed, 1)
            self.assertIs(context["exception"], failure)
            self.assertIs(notifier.exception, failure)

    async def test_get_message_raises_error_and_stop_rejects_new_errors(self):
        reader = can.AsyncBufferedReader()
        failure = can.CanOperationError("receive failed")
        reader.on_error(failure)
        reader.stop()
        reader.on_error(can.CanOperationError("after stop"))
        with self.assertRaises(can.CanOperationError) as caught:
            await reader.get_message()
        self.assertIs(caught.exception, failure)
        self.assertTrue(reader.buffer.empty())
