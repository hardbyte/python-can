"""
This module contains the implementation of :class:`~can.Notifier`.
"""

import asyncio
import functools
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractContextManager
from types import TracebackType
from typing import (
    Any,
    Final,
    NamedTuple,
)

from can.bus import BusABC
from can.listener import Listener
from can.message import Message

logger = logging.getLogger("can.Notifier")

MessageRecipient = Listener | Callable[[Message], Awaitable[None] | None]


class _BusNotifierPair(NamedTuple):
    bus: "BusABC"
    notifier: "Notifier"


class _NotifierRegistry:
    """A registry to manage the association between CAN buses and Notifiers.

    This class ensures that a bus is not added to multiple active Notifiers.
    """

    def __init__(self) -> None:
        """Initialize the registry with an empty list of bus-notifier pairs and a threading lock."""
        self.pairs: list[_BusNotifierPair] = []
        self.lock = threading.Lock()

    def register(self, bus: BusABC, notifier: "Notifier") -> None:
        """Register a bus and its associated notifier.

        Ensures that a bus is not added to multiple active :class:`~can.Notifier` instances.

        :param bus:
            The CAN bus to register.
        :param notifier:
            The :class:`~can.Notifier` instance associated with the bus.
        :raises ValueError:
            If the bus is already assigned to an active Notifier.
        """
        with self.lock:
            for pair in self.pairs:
                if bus is pair.bus and not pair.notifier.stopped:
                    raise ValueError(
                        "A bus can not be added to multiple active Notifier instances."
                    )
            self.pairs.append(_BusNotifierPair(bus, notifier))

    def unregister(self, bus: BusABC, notifier: "Notifier") -> None:
        """Unregister a bus and its associated notifier.

        Removes the bus-notifier pair from the registry.

        :param bus:
            The CAN bus to unregister.
        :param notifier:
            The :class:`~can.Notifier` instance associated with the bus.
        """
        with self.lock:
            registered_pairs_to_remove: list[_BusNotifierPair] = []
            for pair in self.pairs:
                if pair.bus is bus and pair.notifier is notifier:
                    registered_pairs_to_remove.append(pair)
            for pair in registered_pairs_to_remove:
                self.pairs.remove(pair)

    def find_instances(self, bus: BusABC) -> tuple["Notifier", ...]:
        """Find the :class:`~can.Notifier` instances associated with a given CAN bus.

        This method searches the registry for the :class:`~can.Notifier`
        that is linked to the specified bus. If the bus is found, the
        corresponding :class:`~can.Notifier` instances are returned. If the bus is not
        found in the registry, an empty tuple is returned.

        :param bus:
            The CAN bus for which to find the associated :class:`~can.Notifier` .
        :return:
            A tuple of :class:`~can.Notifier` instances associated with the given bus.
        """
        instance_list = []
        with self.lock:
            for pair in self.pairs:
                if bus is pair.bus:
                    instance_list.append(pair.notifier)
        return tuple(instance_list)


class Notifier(AbstractContextManager["Notifier"]):

    _registry: Final = _NotifierRegistry()

    def __init__(
        self,
        bus: BusABC | list[BusABC],
        listeners: Iterable[MessageRecipient],
        timeout: float = 1.0,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        """Manages the distribution of :class:`~can.Message` instances to listeners.

        Supports multiple buses and listeners.

        .. Note::

            Remember to call :meth:`~can.Notifier.stop` after all messages are received as
            many listeners carry out flush operations to persist data.

        If receiving from a bus fails, the notifier calls
        :meth:`~can.Listener.on_error` of every listener that implements it. After
        such a bus error, reception from that bus continues only if the notifier
        runs without an event loop and at least one listener handled the error.

        If a listener, or a coroutine it returned, raises an exception, the notifier
        calls :meth:`~can.Listener.on_error` of that listener only and keeps
        delivering messages to the other listeners. If the listener does not handle
        the exception, the notifier logs it and, while running, removes the
        listener and calls its ``stop()`` method.

        An exception counts as handled if ``on_error()`` returns normally. If
        ``on_error()`` raises :class:`NotImplementedError` or any other exception,
        the original exception counts as not handled; any other exception is also
        logged.


        :param bus:
            A :ref:`bus` or a list of buses to consume messages from.
        :param listeners:
            An iterable of :class:`~can.Listener` or callables that receive a :class:`~can.Message`
            and return nothing.
        :param timeout:
            An optional maximum number of seconds to wait for any :class:`~can.Message`.
        :param loop:
            An :mod:`asyncio` event loop to schedule the ``listeners`` in.
        :raises ValueError:
            If a passed in *bus* is already assigned to an active :class:`~can.Notifier`.
        """
        self.listeners: set[MessageRecipient] = set(listeners)
        self._bus_list: list[BusABC] = []
        self.timeout = timeout
        self._loop = loop

        #: The most recent exception raised by a bus or a listener,
        #: whether or not it was handled.
        self.exception: Exception | None = None

        self._stopped = False
        self._paused = False
        self._lock = threading.Lock()

        self._readers: list[int | threading.Thread] = []
        self._tasks: set[asyncio.Task] = set()
        _bus_list: list[BusABC] = bus if isinstance(bus, list) else [bus]
        for each_bus in _bus_list:
            self.add_bus(each_bus)

    @property
    def bus(self) -> BusABC | tuple["BusABC", ...]:
        """Return the associated bus or a tuple of buses."""
        if len(self._bus_list) == 1:
            return self._bus_list[0]
        return tuple(self._bus_list)

    def add_bus(self, bus: BusABC) -> None:
        """Add a bus for notification.

        :param bus:
            CAN bus instance.
        :raises ValueError:
            If the *bus* is already assigned to an active :class:`~can.Notifier`.
        """
        # add bus to notifier registry
        Notifier._registry.register(bus, self)

        # add bus to internal bus list
        self._bus_list.append(bus)

        file_descriptor: int = -1
        try:
            file_descriptor = bus.fileno()
        except NotImplementedError:
            # Bus doesn't support fileno, we fall back to thread based reader
            pass

        if self._loop is not None and file_descriptor >= 0:
            # Use bus file descriptor to watch for messages
            self._loop.add_reader(file_descriptor, self._on_message_available, bus)
            self._readers.append(file_descriptor)
        else:
            reader_thread = threading.Thread(
                target=self._rx_thread,
                args=(bus,),
                name=f'{self.__class__.__qualname__} for bus "{bus.channel_info}"',
            )
            reader_thread.daemon = True
            reader_thread.start()
            self._readers.append(reader_thread)

    def stop(self, timeout: float = 5.0) -> None:
        """Stop notifying Listeners when new :class:`~can.Message` objects arrive
        and call :meth:`~can.Listener.stop` on each Listener.

        Queued message delivery callbacks are ignored after stopping. Already
        scheduled coroutine tasks are not cancelled.

        :param timeout:
            Max time in seconds to wait for receive threads to finish.
            Should be longer than timeout given at instantiation.
        """
        self._stopped = True
        end_time = time.time() + timeout
        for reader in self._readers:
            if isinstance(reader, threading.Thread):
                now = time.time()
                if now < end_time:
                    reader.join(end_time - now)
            elif self._loop:
                # reader is a file descriptor
                self._loop.remove_reader(reader)
        for listener in tuple(self.listeners):
            if hasattr(listener, "stop"):
                listener.stop()

        # remove bus from registry
        for bus in self._bus_list:
            Notifier._registry.unregister(bus, self)

    def pause(self) -> None:
        """Discard incoming messages until :meth:`~can.Notifier.resume` is called.

        The notifier keeps reading from the bus, so the receive buffer does not
        overflow. Listeners are not stopped and can still receive bus errors.
        """
        self._paused = True

    def resume(self) -> None:
        """Pass incoming messages to the listeners again after :meth:`~can.Notifier.pause`.

        Messages that were received while paused are not delivered.
        """
        self._paused = False

    def _rx_thread(self, bus: BusABC) -> None:
        # determine message handling callable early, not inside while loop
        if self._loop:
            handle_message: Callable[[Message], Any] = functools.partial(
                self._loop.call_soon_threadsafe,
                self._on_message_received,  # type: ignore[arg-type]
            )
        else:
            handle_message = self._on_message_received

        while not self._stopped:
            try:
                if msg := bus.recv(self.timeout):
                    with self._lock:
                        handle_message(msg)
            except Exception as exc:  # pylint: disable=broad-except
                self.exception = exc
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self._on_error, exc)
                    # Raise anyway
                    raise
                elif not self._on_error(exc):
                    # If it was not handled, raise the exception here
                    raise
                else:
                    # It was handled, so only log it
                    logger.debug("suppressed exception: %s", exc)

    def _on_message_available(self, bus: BusABC) -> None:
        try:
            msg = bus.recv(0)
        except Exception as exc:  # pylint: disable=broad-except
            self._loop.remove_reader(bus.fileno())  # type: ignore[union-attr]
            self.exception = exc
            if not self._on_error(exc):
                raise
            logger.debug("suppressed exception: %s", exc)
        else:
            if msg:
                self._on_message_received(msg)

    def _on_message_received(self, msg: Message) -> None:
        if self._paused:
            return
        for callback in tuple(self.listeners):
            if self._stopped:
                return
            try:
                res = callback(msg)
            except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-except
                self._on_listener_error(callback, exc)
                continue
            if res and self._loop and asyncio.iscoroutine(res):
                # Schedule coroutine and keep a reference to the task
                task = self._loop.create_task(res)
                self._tasks.add(task)
                task.add_done_callback(functools.partial(self._on_task_done, callback))

    def _on_task_done(self, callback: MessageRecipient, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return

        exc = task.exception()
        # BaseException from the task has already escaped the event loop.
        if not isinstance(exc, Exception):
            return

        self._on_listener_error(callback, exc)

    def _on_listener_error(self, callback: MessageRecipient, exc: Exception) -> None:
        """Pass an exception raised by a listener to that listener only.

        Log the exception if the listener does not handle it, and stop and
        remove the listener while the notifier runs.
        """
        self.exception = exc
        if self._call_error_handler(callback, exc):
            logger.debug("suppressed exception: %s", exc)
        elif not self._stopped and callback in self.listeners:
            self.remove_listener(callback)
            logger.error(
                "removed listener %r after unhandled exception", callback, exc_info=exc
            )
            if hasattr(callback, "stop"):
                try:
                    callback.stop()
                except Exception:  # pylint: disable=broad-except
                    logger.exception("stopping listener %r failed", callback)
        else:
            logger.error("unhandled exception in listener %r", callback, exc_info=exc)

    def _on_error(self, exc: Exception) -> bool:
        """Calls ``on_error()`` for all listeners if they implement it.

        :returns: ``True`` if at least one error handler was called.
        """
        was_handled = False

        for listener in tuple(self.listeners):
            if self._call_error_handler(listener, exc):
                was_handled = True

        return was_handled

    @staticmethod
    def _call_error_handler(listener: MessageRecipient, exc: Exception) -> bool:
        """Call ``on_error()`` of *listener* if it implements it.

        :returns: ``True`` if the error handler returned normally.
        """
        on_error: Callable[[Exception], None] | None = getattr(
            listener, "on_error", None
        )
        if on_error is None:
            return False
        try:
            on_error(exc)
        except NotImplementedError:
            return False
        except Exception:  # pylint: disable=broad-except
            logger.exception("error handler of listener %r failed", listener)
            return False
        return True

    def add_listener(self, listener: MessageRecipient) -> None:
        """Add new Listener to the notification set.

        :param listener: Listener to be added to the list to be notified
        """
        self.listeners.add(listener)

    def remove_listener(self, listener: MessageRecipient) -> None:
        """Remove a listener from the notification set. This method
        throws an exception if the given listener is not part of the
        stored listeners.

        :param listener: Listener to be removed from the set to be notified
        :raises ValueError: if `listener` was never added to this notifier
        """
        try:
            self.listeners.remove(listener)
        except KeyError:
            raise ValueError(
                f"{listener!r} is not a listener of this notifier"
            ) from None

    @property
    def stopped(self) -> bool:
        """Return ``True``, if Notifier was properly shut down with :meth:`~can.Notifier.stop`."""
        return self._stopped

    @staticmethod
    def find_instances(bus: BusABC) -> tuple["Notifier", ...]:
        """Find :class:`~can.Notifier` instances associated with a given CAN bus.

        This method searches the registry for the :class:`~can.Notifier`
        that is linked to the specified bus. If the bus is found, the
        corresponding :class:`~can.Notifier` instances are returned. If the bus is not
        found in the registry, an empty tuple is returned.

        :param bus:
            The CAN bus for which to find the associated :class:`~can.Notifier` .
        :return:
            A tuple of :class:`~can.Notifier` instances associated with the given bus.
        """
        return Notifier._registry.find_instances(bus)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if not self._stopped:
            self.stop()
