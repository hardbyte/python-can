#!/usr/bin/env python

import asyncio
import io
import socket
import time
import unittest
from collections import deque

import can

from .config import TEST_INTERFACE_SOCKETCAN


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


class RaisingListener(can.Listener):
    def on_message_received(self, msg: can.Message) -> None:
        raise ValueError("listener failed")


class ErrorCollector(can.Listener):
    def __init__(self, event: asyncio.Event) -> None:
        self.event = event
        self.errors: list[Exception] = []

    def on_message_received(self, msg: can.Message) -> None:
        pass

    def on_error(self, exc: Exception) -> None:
        self.errors.append(exc)
        self.event.set()


class NotifierTest(unittest.TestCase):
    def test_single_bus(self):
        with can.Bus("test", interface="virtual", receive_own_messages=True) as bus:
            reader = can.BufferedReader()
            notifier = can.Notifier(bus, [reader], 0.1)
            self.assertFalse(notifier.stopped)
            msg = can.Message()
            bus.send(msg)
            self.assertIsNotNone(reader.get_message(1))
            notifier.stop()
            self.assertTrue(notifier.stopped)

    def test_multiple_bus(self):
        with (
            can.Bus(0, interface="virtual", receive_own_messages=True) as bus1,
            can.Bus(1, interface="virtual", receive_own_messages=True) as bus2,
        ):
            reader = can.BufferedReader()
            notifier = can.Notifier([bus1, bus2], [reader], 0.1)
            self.assertFalse(notifier.stopped)
            msg = can.Message()
            bus1.send(msg)
            time.sleep(0.1)
            bus2.send(msg)
            recv_msg = reader.get_message(1)
            self.assertIsNotNone(recv_msg)
            self.assertEqual(recv_msg.channel, 0)
            recv_msg = reader.get_message(1)
            self.assertIsNotNone(recv_msg)
            self.assertEqual(recv_msg.channel, 1)
            notifier.stop()
            self.assertTrue(notifier.stopped)

    def test_context_manager(self):
        with can.Bus("test", interface="virtual", receive_own_messages=True) as bus:
            reader = can.BufferedReader()
            with can.Notifier(bus, [reader], 0.1) as notifier:
                self.assertFalse(notifier.stopped)
                msg = can.Message()
                bus.send(msg)
                self.assertIsNotNone(reader.get_message(1))
                notifier.stop()
                self.assertTrue(notifier.stopped)

    def test_registry(self):
        with can.Bus("test", interface="virtual", receive_own_messages=True) as bus:
            reader = can.BufferedReader()
            with can.Notifier(bus, [reader], 0.1) as notifier:
                # creating a second notifier for the same bus must fail
                self.assertRaises(ValueError, can.Notifier, bus, [reader], 0.1)

                # find_instance must return the existing instance
                self.assertEqual(can.Notifier.find_instances(bus), (notifier,))

            # Notifier is stopped, find_instances() must return an empty tuple
            self.assertEqual(can.Notifier.find_instances(bus), ())

            # now the first notifier is stopped, a new notifier can be created without error:
            with can.Notifier(bus, [reader], 0.1) as notifier:
                # the next notifier call should fail again since there is an active notifier already
                self.assertRaises(ValueError, can.Notifier, bus, [reader], 0.1)

                # find_instance must return the existing instance
                self.assertEqual(can.Notifier.find_instances(bus), (notifier,))


class AsyncNotifierTest(unittest.TestCase):
    def test_receive_error_reaches_buffered_reader_in_order(self):
        async def run_it():
            loop = asyncio.get_running_loop()
            if not isinstance(loop, asyncio.SelectorEventLoop):
                self.skipTest("requires a selectable file-descriptor event loop")
            loop_errors = []
            loop.set_exception_handler(
                lambda _loop, context: loop_errors.append(context)
            )
            reader = can.AsyncBufferedReader()
            first = can.Message(arbitration_id=1)
            following = can.Message(arbitration_id=2)
            failure = can.CanOperationError("interface disconnected")
            with (
                ReadableBus() as bus,
                can.Notifier(bus, [reader], loop=loop) as notifier,
            ):
                bus.inject(first)
                bus.inject(failure)
                bus.inject(following)
                self.assertIs(await asyncio.wait_for(reader.get_message(), 1), first)
                with self.assertRaises(can.CanOperationError) as caught:
                    await asyncio.wait_for(anext(reader), 1)
                self.assertIs(caught.exception, failure)
                await asyncio.sleep(0.05)
                self.assertTrue(reader.buffer.empty())
                self.assertIs(notifier.exception, failure)
            self.assertEqual(loop_errors, [])

        asyncio.run(run_it())

    def test_unhandled_receive_error_reaches_loop(self):
        async def run_it():
            loop = asyncio.get_running_loop()
            if not isinstance(loop, asyncio.SelectorEventLoop):
                self.skipTest("requires a selectable file-descriptor event loop")
            failed = loop.create_future()
            loop.set_exception_handler(
                lambda _loop, context: failed.set_result(context)
            )
            failure = can.CanOperationError("interface disconnected")
            with ReadableBus() as bus, can.Notifier(bus, [], loop=loop) as notifier:
                bus.inject(failure)
                context = await asyncio.wait_for(failed, 1)
                self.assertIs(context["exception"], failure)
                self.assertIs(notifier.exception, failure)

        asyncio.run(run_it())

    def test_queued_message_is_not_delivered_after_stop(self):
        async def run_it():
            loop = asyncio.get_running_loop()
            errors = []
            loop.set_exception_handler(lambda loop, context: errors.append(context))
            stream = io.StringIO()
            writer = can.CanutilsLogWriter(stream)
            reader = can.BufferedReader()
            notifier = can.Notifier([], [writer, reader], loop=loop)
            delivered = can.Message(
                arbitration_id=0x123, is_extended_id=False, data=[0x12]
            )
            queued = can.Message(
                arbitration_id=0x456, is_extended_id=False, data=[0x34]
            )
            try:
                loop.call_soon_threadsafe(notifier._on_message_received, delivered)
                await asyncio.sleep(0)
                self.assertIn("123#12", stream.getvalue())

                loop.call_soon_threadsafe(notifier._on_message_received, queued)
                notifier.stop()
                await asyncio.sleep(0)

                self.assertTrue(stream.closed)
                self.assertIs(reader.get_message(timeout=0), delivered)
                self.assertIsNone(reader.get_message(timeout=0))
                self.assertEqual(errors, [])
            finally:
                notifier.stop()

        asyncio.run(run_it())

    def test_listener_can_stop_delivery_to_remaining_listeners(self):
        async def run_it():
            delivered = []

            def stop_and_record(msg):
                delivered.append(msg)
                notifier.stop()

            notifier = can.Notifier(
                [],
                [stop_and_record, lambda msg: stop_and_record(msg)],
                loop=asyncio.get_running_loop(),
            )
            message = can.Message()
            try:
                notifier._on_message_received(message)
                self.assertEqual(delivered, [message])
                self.assertTrue(notifier.stopped)
            finally:
                notifier.stop()

        asyncio.run(run_it())

    def test_active_listener_error_is_reported_to_event_loop(self):
        async def run_it():
            loop = asyncio.get_running_loop()
            errors = []
            loop.set_exception_handler(lambda loop, context: errors.append(context))

            def raising_listener(msg):
                raise ValueError("active listener failed")

            notifier = can.Notifier([], [raising_listener], loop=loop)
            try:
                loop.call_soon_threadsafe(notifier._on_message_received, can.Message())
                await asyncio.sleep(0)
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0]["exception"], ValueError)
                self.assertEqual(str(errors[0]["exception"]), "active listener failed")
            finally:
                notifier.stop()

        asyncio.run(run_it())

    def test_asyncio_notifier(self):
        async def run_it():
            with can.Bus("test", interface="virtual", receive_own_messages=True) as bus:
                reader = can.AsyncBufferedReader()
                notifier = can.Notifier(
                    bus, [reader], 0.1, loop=asyncio.get_running_loop()
                )
                bus.send(can.Message())
                recv_msg = await asyncio.wait_for(reader.get_message(), 0.5)
                self.assertIsNotNone(recv_msg)
                notifier.stop()

        asyncio.run(run_it())

    def test_sync_listener_error_calls_on_error_with_loop(self):
        asyncio.run(self._sync_listener_error("sync-listener-error", "virtual"))

    @unittest.skipUnless(TEST_INTERFACE_SOCKETCAN, "SocketCAN is not available")
    def test_sync_listener_error_calls_on_error_with_socketcan(self):
        asyncio.run(self._sync_listener_error("vcan0", "socketcan"))

    async def _sync_listener_error(self, channel, interface):
        event = asyncio.Event()
        collector = ErrorCollector(event)
        with can.Bus(channel, interface=interface, receive_own_messages=True) as bus:
            notifier = can.Notifier(
                bus,
                [RaisingListener(), collector],
                0.1,
                loop=asyncio.get_running_loop(),
            )
            try:
                if interface == "socketcan":
                    self.assertIn(bus.fileno(), notifier._readers)
                bus.send(can.Message())
                await asyncio.wait_for(event.wait(), 1.0)
                self.assertEqual(len(collector.errors), 1)
                self.assertIsInstance(collector.errors[0], ValueError)
                self.assertIs(notifier.exception, collector.errors[0])
            finally:
                notifier.stop()

    def test_keyboard_interrupt_from_coroutine_stops_notifier(self):
        listener = can.BufferedReader()

        async def raising_callback(msg: can.Message) -> None:
            raise KeyboardInterrupt

        async def run_it():
            with can.Bus("kbi", interface="virtual", receive_own_messages=True) as bus:
                with can.Notifier(
                    bus,
                    [raising_callback, listener],
                    0.1,
                    loop=asyncio.get_running_loop(),
                ):
                    bus.send(can.Message())
                    await asyncio.sleep(1)

        with self.assertRaises(KeyboardInterrupt):
            asyncio.run(run_it())
        self.assertTrue(listener.is_stopped)

    def test_async_listener_error_calls_on_error(self):
        async def run_it():
            event = asyncio.Event()
            collector = ErrorCollector(event)

            async def raising_callback(msg: can.Message) -> None:
                raise RuntimeError("async listener failed")

            with can.Bus(
                "async-listener-error", interface="virtual", receive_own_messages=True
            ) as bus:
                notifier = can.Notifier(
                    bus,
                    [raising_callback, collector],
                    0.1,
                    loop=asyncio.get_running_loop(),
                )
                try:
                    bus.send(can.Message())
                    await asyncio.wait_for(event.wait(), 0.5)
                    self.assertEqual(len(collector.errors), 1)
                    self.assertIsInstance(collector.errors[0], RuntimeError)
                    self.assertIs(notifier.exception, collector.errors[0])
                finally:
                    notifier.stop()

        asyncio.run(run_it())


if __name__ == "__main__":
    unittest.main()
