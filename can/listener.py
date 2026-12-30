"""
This module contains the implementation of `can.Listener` and some readers.
"""

import asyncio
import threading
import warnings
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from queue import Empty, SimpleQueue
from typing import Any, Self

from can.bus import BusABC
from can.message import Message


class Listener(ABC):
    """The basic listener that can be called directly to handle some
    CAN message::

        listener = SomeListener()
        msg = my_bus.recv()

        # now either call
        listener(msg)
        # or
        listener.on_message_received(msg)

        # Important to ensure all outputs are flushed
        listener.stop()
    """

    @abstractmethod
    def on_message_received(self, msg: Message) -> None:
        """This method is called to handle the given message.

        :param msg: the delivered message
        """

    def __call__(self, msg: Message) -> None:
        self.on_message_received(msg)

    def on_error(self, exc: Exception) -> None:
        """Handle an exception related to this listener.

        This method is called when receiving messages for this listener fails or
        when this listener fails to process a message. Return normally if the
        exception is handled. The default implementation raises
        :class:`NotImplementedError` to signal that this listener does not handle
        exceptions. See :class:`~can.Notifier` for how it calls this method.

        :param exc: The exception to handle
        """
        raise NotImplementedError()

    def stop(self) -> None:  # noqa: B027
        """
        Stop handling new messages, carry out any final tasks to ensure
        data is persisted and cleanup any open resources.

        Concrete implementations override.
        """


class RedirectReader(Listener):  # pylint: disable=abstract-method
    """
    A RedirectReader sends all received messages to another Bus.
    """

    def __init__(self, bus: BusABC, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.bus = bus

    def on_message_received(self, msg: Message) -> None:
        self.bus.send(msg)


class BufferedReader(Listener):  # pylint: disable=abstract-method
    """
    A BufferedReader is a subclass of :class:`~can.Listener` which implements a
    **message buffer**: that is, when the :class:`can.BufferedReader` instance is
    notified of a new message it pushes it into a queue of messages waiting to
    be serviced. The messages can then be fetched with
    :meth:`~can.BufferedReader.get_message`.

    Putting in messages after :meth:`~can.BufferedReader.stop` has been called will raise
    an exception, see :meth:`~can.BufferedReader.on_message_received`.

    :attr is_stopped: ``True`` if the reader has been stopped
    """

    def __init__(self) -> None:
        # set to "infinite" size
        self.buffer: SimpleQueue[Message] = SimpleQueue()
        self.is_stopped: bool = False

    def on_message_received(self, msg: Message) -> None:
        """Append a message to the buffer.

        :raises: RuntimeError
            if the reader has already been stopped
        """
        if self.is_stopped:
            raise RuntimeError("reader has already been stopped")
        else:
            self.buffer.put(msg)

    def get_message(self, timeout: float = 0.5) -> Message | None:
        """
        Attempts to retrieve the message that has been in the queue for the longest amount
        of time (FIFO). If no message is available, it blocks for given timeout or until a
        message is received (whichever is shorter), or else returns None. This method does
        not block after :meth:`can.BufferedReader.stop` has been called; queued
        messages can still be retrieved until the queue is empty.

        :param timeout: The number of seconds to wait for a new message.
            Use ``0`` to return immediately with the oldest queued message,
            or ``None`` if no message is available.
        :return: the received :class:`can.Message` or `None`, if the queue is empty.
        """
        try:
            if self.is_stopped:
                return self.buffer.get(block=False)
            else:
                return self.buffer.get(block=True, timeout=timeout)
        except Empty:
            return None

    def stop(self) -> None:
        """Prohibits any more additions to this reader."""
        self.is_stopped = True


class _ReaderStoppedError(RuntimeError):
    """Raised by :meth:`AsyncBufferedReader.get_message` after ``stop()``."""


class AsyncBufferedReader(
    Listener, AsyncIterator[Message]
):  # pylint: disable=abstract-method
    """A message buffer for use with :mod:`asyncio`.

    See :ref:`asyncio` for how to use with :class:`can.Notifier`.

    Can also be used as an asynchronous iterator::

        async for msg in reader:
            print(msg)

    The iteration ends once :meth:`stop` has been called and the messages
    buffered before that have been delivered.

    :attr is_stopped: ``True`` if the reader has been stopped
    """

    def __init__(self, **kwargs: Any) -> None:
        self._is_stopped: bool = False
        self._stop_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        # a ``None`` entry marks the end of the stream after ``stop()``
        self.buffer: asyncio.Queue[Message | Exception | None]

        if "loop" in kwargs:
            warnings.warn(
                "The 'loop' argument is deprecated since python-can 4.0.0 "
                "and has no effect starting with Python 3.10",
                DeprecationWarning,
                stacklevel=2,
            )
        self.buffer = asyncio.Queue()

    @property
    def is_stopped(self) -> bool:
        """``True`` if the reader has been stopped."""
        return self._is_stopped

    def on_message_received(self, msg: Message) -> None:
        """Append a message to the buffer.

        Must only be called inside an event loop!
        """
        self._loop = asyncio.get_running_loop()
        with self._stop_lock:
            if not self._is_stopped:
                self.buffer.put_nowait(msg)

    def on_error(self, exc: Exception) -> None:
        """Queue a receive error to be raised after earlier buffered messages.

        Must only be called inside an event loop!
        """
        self._loop = asyncio.get_running_loop()
        with self._stop_lock:
            if not self._is_stopped:
                self.buffer.put_nowait(exc)

    async def get_message(self) -> Message:
        """
        Retrieve the oldest queued message (FIFO) when awaited for::

            msg = await reader.get_message()

        Messages and errors buffered before :meth:`stop` was called are
        still delivered first.

        :return: The CAN message.
        :raises Exception: An error reported by the notifier, in receive order.
        :raises RuntimeError: If the reader has been stopped and the buffer
            has been drained.
        """
        self._loop = asyncio.get_running_loop()
        if self._is_stopped and self.buffer.empty():
            raise _ReaderStoppedError("reader has already been stopped")
        result = await self.buffer.get()
        if result is None:
            # keep the end marker queued so that every later call, and every
            # other waiter, also fails instead of waiting forever
            self.buffer.put_nowait(None)
            raise _ReaderStoppedError("reader has already been stopped")
        if isinstance(result, Exception):
            raise result
        return result

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Message:
        try:
            return await self.get_message()
        except _ReaderStoppedError:
            raise StopAsyncIteration from None

    def stop(self) -> None:
        """Prohibits any more additions to this reader.

        A pending or later :meth:`get_message` call raises
        :exc:`RuntimeError` once the buffered messages and errors have been
        delivered, instead of waiting forever for a message that can no
        longer arrive.
        """
        with self._stop_lock:
            if self._is_stopped:
                return
            self._is_stopped = True
        loop = self._loop
        try:
            if loop is not None and loop.is_running():
                try:
                    running_loop: asyncio.AbstractEventLoop | None = (
                        asyncio.get_running_loop()
                    )
                except RuntimeError:
                    running_loop = None
                if running_loop is not loop:
                    # wake a waiter in the reader's loop from another thread
                    loop.call_soon_threadsafe(self.buffer.put_nowait, None)
                    return
            self.buffer.put_nowait(None)
        except RuntimeError:
            # The reader's loop was closed while stopping, so no waiter can
            # be woken through it; get_message() still fails fast because
            # the reader is marked as stopped.
            pass
