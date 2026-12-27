from collections.abc import Iterator
from threading import RLock
from typing import TYPE_CHECKING, Any, cast

from . import typechecking
from .bus import BusState, CanProtocol
from .interface import Bus
from .message import Message

if TYPE_CHECKING:
    from .bus import BusABC

try:
    # Only raise an exception on instantiation but allow module
    # to be imported
    from wrapt import ObjectProxy

    import_exc = None
except ImportError as exc:
    ObjectProxy = None  # type: ignore[misc,assignment]
    import_exc = exc


class ThreadSafeBus(
    ObjectProxy
):  # pylint: disable=abstract-method  # type: ignore[assignment]
    """
    Contains a thread safe :class:`can.BusABC` implementation that
    wraps around an existing interface instance. All public methods
    of that base class are now safe to be called from multiple threads.
    The send and receive methods are synchronized separately.
    Default thread-based periodic sends share the send lock.

    Use this as a drop-in replacement for :class:`~can.BusABC`.

    .. note::

        This approach assumes that both :meth:`~can.BusABC.send` and
        :meth:`~can.BusABC._recv_internal` of the underlying bus instance can be
        called simultaneously, and that the methods use :meth:`~can.BusABC._recv_internal`
        instead of :meth:`~can.BusABC.recv` directly.
    """

    def __init__(
        self,
        channel: typechecking.Channel | None = None,
        interface: str | None = None,
        config_context: str | None = None,
        ignore_config: bool = False,
        **kwargs: Any,
    ) -> None:
        if import_exc is not None:
            raise import_exc

        super().__init__(
            Bus(
                channel=channel,
                interface=interface,
                config_context=config_context,
                ignore_config=ignore_config,
                **kwargs,
            )
        )

        # store wrapped bus as a proxy-local attribute. Name it with the
        # `_self_` prefix so wrapt won't forward it onto the wrapped object.
        self._self_wrapped = cast(
            "BusABC", object.__getattribute__(self, "__wrapped__")
        )

        # init locks for sending and receiving separately
        self._self_lock_send = RLock()
        self._self_lock_recv = RLock()

        # Default periodic tasks call the wrapped backend directly, so their
        # worker threads must share the lock used by explicit sends.
        self._self_wrapped._lock_send_periodic = self._self_lock_send  # type: ignore[assignment]

    # Without these two methods, ObjectProxy uses those of the wrapped bus, and
    # "with" and "for" bypass the locks.
    def __enter__(self) -> Any:
        self._self_wrapped.__enter__()
        return self

    def __iter__(self) -> Iterator[Message]:
        while True:
            msg = self.recv(timeout=1.0)
            if msg is not None:
                yield msg

    def recv(self, timeout: float | None = None) -> Message | None:
        with self._self_lock_recv:
            return self._self_wrapped.recv(timeout=timeout)

    # Other arguments than the message are passed on, as their defaults and names
    # differ between the interfaces. The default timeout of neovi is 0, for example.
    def send(self, msg: Message, *args: Any, **kwargs: Any) -> None:
        with self._self_lock_send:
            return self._self_wrapped.send(msg, *args, **kwargs)

    @property
    def filters(self) -> typechecking.CanFilters | None:
        with self._self_lock_recv:
            return self._self_wrapped.filters

    @filters.setter
    def filters(self, filters: typechecking.CanFilters | None) -> None:
        with self._self_lock_recv:
            self._self_wrapped.filters = filters

    def set_filters(self, filters: typechecking.CanFilters | None = None) -> None:
        with self._self_lock_recv:
            return self._self_wrapped.set_filters(filters=filters)

    def flush_tx_buffer(self, *args: Any, **kwargs: Any) -> None:
        with self._self_lock_send:
            return self._self_wrapped.flush_tx_buffer(*args, **kwargs)

    def shutdown(self) -> None:
        with self._self_lock_send, self._self_lock_recv:
            return self._self_wrapped.shutdown()

    @property
    def state(self) -> BusState:
        # Reading the state must not wait for the locks: a thread blocking in
        # recv() holds the receive lock for its whole timeout.
        return self._self_wrapped.state

    @state.setter
    def state(self, new_state: BusState) -> None:
        with self._self_lock_send, self._self_lock_recv:
            self._self_wrapped.state = new_state

    @property
    def listen_only(self) -> bool:
        # like state, reading must not wait for a thread blocking in recv()
        return self._self_wrapped.listen_only

    @listen_only.setter
    def listen_only(self, value: bool) -> None:
        with self._self_lock_send, self._self_lock_recv:
            self._self_wrapped.listen_only = value

    @property
    def protocol(self) -> CanProtocol:
        return self._self_wrapped.protocol
