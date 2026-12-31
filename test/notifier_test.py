#!/usr/bin/env python

import asyncio
import io
import socket
import threading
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


class ErrorCollector(can.Listener):
    def __init__(self) -> None:
        self.messages: list[can.Message] = []
        self.errors: list[Exception] = []

    def on_message_received(self, msg: can.Message) -> None:
        self.messages.append(msg)

    def on_error(self, exc: Exception) -> None:
        self.errors.append(exc)


class RaisingListener(ErrorCollector):
    def on_message_received(self, msg: can.Message) -> None:
        raise ValueError("listener failed")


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

    def test_add_and_remove_listeners_while_receiving(self):
        # Only fails without the fix on a free-threaded build.
        with (
            can.Bus("test", interface="virtual") as sender,
            can.Bus("test", interface="virtual") as receiver,
        ):
            reader = can.BufferedReader()
            with can.Notifier(receiver, [reader], 0.1) as notifier:
                done = threading.Event()

                def send() -> None:
                    while not done.is_set():
                        sender.send(can.Message(arbitration_id=1))

                thread = threading.Thread(target=send)
                thread.start()
                try:
                    end = time.monotonic() + 1.0
                    while time.monotonic() < end:
                        listeners = [can.BufferedReader() for _ in range(20)]
                        for listener in listeners:
                            notifier.add_listener(listener)
                        for listener in listeners:
                            notifier.remove_listener(listener)
                finally:
                    done.set()
                    thread.join()

                self.assertIsNone(notifier.exception)
                self.assertEqual(notifier.listeners, {reader})
                self.assertIsNotNone(reader.get_message(1))

    def test_listener_errors_stay_with_their_listener(self):
        """
        Test Scope:
            Exceptions raised by listeners of a threaded Notifier.
        Preconditions:
            A threaded Notifier on a virtual bus with a listener that raises and
            handles its own errors, a listener that raises and keeps the default
            ``on_error`` and has a raising ``stop``, a listener whose
            ``on_message_received`` and ``on_error`` both raise, and a
            well-behaved listener.
        Events:
            Two messages are sent on the bus.
        Evaluate:
            The well-behaved listener receives both messages and no errors, the
            raising listener receives its own two errors and stays registered,
            the two listeners with unhandled errors are removed and logged once
            each, the one with ``stop`` is stopped and its failure is logged,
            and ``Notifier.exception`` holds a listener error.
        """

        class Unhandled(can.Listener):
            def __init__(self):
                self.stopped = False

            def on_message_received(self, msg):
                raise RuntimeError("callable failed")

            def stop(self):
                self.stopped = True
                raise OSError("stop failed")

        class BrokenHandler(RaisingListener):
            def on_error(self, exc):
                raise KeyError("handler failed")

        unhandled = Unhandled()
        raising = RaisingListener()
        broken = BrokenHandler()
        bystander = ErrorCollector()
        with (
            can.Bus("isolate", interface="virtual", receive_own_messages=True) as bus,
            self.assertLogs("can.Notifier", "ERROR") as logs,
            can.Notifier(bus, [unhandled, raising, broken, bystander], 0.1) as notifier,
        ):
            bus.send(can.Message(arbitration_id=1))
            bus.send(can.Message(arbitration_id=2))
            deadline = time.monotonic() + 1
            while (len(bystander.messages) < 2 or len(raising.errors) < 2) and (
                time.monotonic() < deadline
            ):
                time.sleep(0.01)

        self.assertEqual([m.arbitration_id for m in bystander.messages], [1, 2])
        self.assertEqual(bystander.errors, [])
        self.assertEqual(len(raising.errors), 2)
        self.assertTrue(all(isinstance(e, ValueError) for e in raising.errors))
        self.assertIsInstance(notifier.exception, (RuntimeError, ValueError))
        self.assertEqual(notifier.listeners, {raising, bystander})
        self.assertTrue(unhandled.stopped)
        logged = [str(r.exc_info[1]) for r in logs.records if r.exc_info]
        self.assertEqual(logged.count("callable failed"), 1)
        self.assertEqual(logged.count("listener failed"), 1)
        self.assertIn("handler failed", "\n".join(logs.output))
        self.assertIn("stop failed", "\n".join(logs.output))


class AsyncNotifierTest(unittest.TestCase):
    def test_receive_error_reaches_buffered_reader_in_order(self):
        """
        Test Scope:
            A bus receive error in an asyncio Notifier.
        Preconditions:
            An asyncio Notifier on a bus with an AsyncBufferedReader and a
            listener whose ``on_error`` raises.
        Events:
            The bus yields a message, a receive error and another message.
        Evaluate:
            The reader yields the first message and then raises the receive
            error, receives nothing after it, ``Notifier.exception`` holds the
            error, and the event loop's exception handler is never called.
        """

        async def run_it():
            loop = asyncio.get_running_loop()
            if not isinstance(loop, asyncio.SelectorEventLoop):
                self.skipTest("requires a selectable file-descriptor event loop")
            loop_errors = []
            loop.set_exception_handler(
                lambda _loop, context: loop_errors.append(context)
            )
            reader = can.AsyncBufferedReader()
            broken = ErrorCollector()
            broken.on_error = lambda exc: {}["handler failed"]
            first = can.Message(arbitration_id=1)
            following = can.Message(arbitration_id=2)
            failure = can.CanOperationError("interface disconnected")
            with (
                ReadableBus() as bus,
                can.Notifier(bus, [reader, broken], loop=loop) as notifier,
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

    def test_unhandled_listener_error_is_logged(self):
        """
        Test Scope:
            Unhandled exception of a coroutine listener in an asyncio Notifier.
        Preconditions:
            An asyncio Notifier on a virtual bus with a coroutine callable that
            has no ``on_error`` and fails once released, and a well-behaved
            listener.
        Events:
            Two messages are sent on the bus; once both coroutines have started
            and the well-behaved listener has both messages, the coroutines are
            released and fail.
        Evaluate:
            The well-behaved listener receives both messages and no errors, the
            failing callable is removed, both failures are logged, the error is
            stored in ``Notifier.exception``, and the event loop's exception
            handler is not called.
        """

        started = []
        release = asyncio.Event()

        async def raising_callable(msg):
            started.append(msg)
            await release.wait()
            raise RuntimeError("callable failed")

        async def run_it():
            loop = asyncio.get_running_loop()
            loop_errors = []
            loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))
            bystander = ErrorCollector()
            with (
                can.Bus(
                    "unhandled", interface="virtual", receive_own_messages=True
                ) as bus,
                self.assertLogs("can.Notifier", "ERROR") as logs,
                can.Notifier(
                    bus, [raising_callable, bystander], 0.1, loop=loop
                ) as notifier,
            ):
                bus.send(can.Message(arbitration_id=1))
                bus.send(can.Message(arbitration_id=2))
                for _ in range(100):
                    if len(bystander.messages) == 2 and len(started) == 2:
                        break
                    await asyncio.sleep(0.01)
                release.set()
                for _ in range(100):
                    if len([r for r in logs.records if r.exc_info]) == 2:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual([m.arbitration_id for m in bystander.messages], [1, 2])
            self.assertEqual(bystander.errors, [])
            self.assertEqual(notifier.listeners, {bystander})
            self.assertIsInstance(notifier.exception, RuntimeError)
            self.assertEqual(len([r for r in logs.records if r.exc_info]), 2)
            self.assertEqual(loop_errors, [])

        asyncio.run(run_it())

    def test_listener_failing_after_stop_is_not_stopped_again(self):
        """
        Test Scope:
            Unhandled exception of a coroutine returned by a listener after
            ``Notifier.stop()`` in an asyncio Notifier.
        Preconditions:
            An asyncio Notifier on a virtual bus with a listener that has no
            ``on_error``, counts its ``stop()`` calls, and returns a coroutine
            that fails once released.
        Events:
            A message is sent on the bus, the Notifier is stopped while the
            coroutine waits, then the coroutine is released and fails.
        Evaluate:
            The failure is logged once and the listener's ``stop()`` was called
            exactly once.
        """

        class FailingListener(can.Listener):
            def __init__(self) -> None:
                self.started = asyncio.Event()
                self.release = asyncio.Event()
                self.stop_calls = 0

            def on_message_received(self, msg: can.Message) -> None:
                raise NotImplementedError

            async def __call__(self, msg: can.Message) -> None:
                self.started.set()
                await self.release.wait()
                raise RuntimeError("listener failed")

            def stop(self) -> None:
                self.stop_calls += 1

        async def run_it():
            listener = FailingListener()
            with (
                can.Bus("late", interface="virtual", receive_own_messages=True) as bus,
                self.assertLogs("can.Notifier", "ERROR") as logs,
            ):
                with can.Notifier(
                    bus, [listener], 0.1, loop=asyncio.get_running_loop()
                ):
                    bus.send(can.Message())
                    await asyncio.wait_for(listener.started.wait(), 1)
                listener.release.set()
                for _ in range(100):
                    if logs.records:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(listener.stop_calls, 1)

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
        """
        Test Scope:
            Exception of a synchronous listener in an asyncio Notifier, read
            through a receive thread (virtual) or a file descriptor (socketcan).
        Preconditions:
            An asyncio Notifier with a raising listener that handles its own
            errors and a well-behaved listener.
        Events:
            A message is sent on the bus.
        Evaluate:
            Only the raising listener receives the error, the well-behaved
            listener receives the message, and ``Notifier.exception`` holds the
            error.
        """
        raising = RaisingListener()
        bystander = ErrorCollector()
        with can.Bus(channel, interface=interface, receive_own_messages=True) as bus:
            notifier = can.Notifier(
                bus,
                [raising, bystander],
                0.1,
                loop=asyncio.get_running_loop(),
            )
            try:
                if interface == "socketcan":
                    self.assertIn(bus.fileno(), notifier._readers)
                bus.send(can.Message())
                for _ in range(100):
                    if raising.errors and bystander.messages:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(len(raising.errors), 1)
                self.assertIsInstance(raising.errors[0], ValueError)
                self.assertEqual(len(bystander.messages), 1)
                self.assertEqual(bystander.errors, [])
                self.assertIs(notifier.exception, raising.errors[0])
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
        """
        Test Scope:
            Exception of a coroutine returned by a listener in an asyncio Notifier.
        Preconditions:
            An asyncio Notifier on a virtual bus with a listener whose coroutine
            raises and which handles its own errors, and a well-behaved listener.
        Events:
            A message is sent on the bus.
        Evaluate:
            Only the raising listener receives the error, the well-behaved
            listener receives the message, and ``Notifier.exception`` holds the
            error.
        """

        class AsyncRaisingListener(ErrorCollector):
            async def __call__(self, msg: can.Message) -> None:
                raise RuntimeError("async listener failed")

        async def run_it():
            raising = AsyncRaisingListener()
            bystander = ErrorCollector()
            with can.Bus(
                "async-listener-error", interface="virtual", receive_own_messages=True
            ) as bus:
                notifier = can.Notifier(
                    bus,
                    [raising, bystander],
                    0.1,
                    loop=asyncio.get_running_loop(),
                )
                try:
                    bus.send(can.Message())
                    for _ in range(100):
                        if raising.errors and bystander.messages:
                            break
                        await asyncio.sleep(0.01)
                    self.assertEqual(len(raising.errors), 1)
                    self.assertIsInstance(raising.errors[0], RuntimeError)
                    self.assertEqual(len(bystander.messages), 1)
                    self.assertEqual(bystander.errors, [])
                    self.assertIs(notifier.exception, raising.errors[0])
                finally:
                    notifier.stop()

        asyncio.run(run_it())


if __name__ == "__main__":
    unittest.main()
