"""
Interface for CANtact devices from Linklayer Labs
"""

import logging
import math
import time
from collections.abc import Sequence
from typing import Any
from unittest.mock import Mock

from can import BitTiming, BitTimingFd, BusABC, CanProtocol, Message
from can.exceptions import (
    CanInitializationError,
    CanInterfaceNotImplementedError,
    CanOperationError,
    error_check,
)
from can.typechecking import AutoDetectedConfig
from can.util import (
    _warn_listen_only_deprecated,
    check_or_adjust_timing_clock,
    deprecated_args_alias,
)

logger = logging.getLogger(__name__)

try:
    import cantact
except ImportError:
    cantact = None
    logger.warning(
        "The CANtact module is not installed. Install it using `pip install cantact`"
    )


class CantactBus(BusABC):
    """CANtact interface"""

    @staticmethod
    def _detect_available_configs() -> Sequence[AutoDetectedConfig]:
        try:
            interface = cantact.Interface()
        except (NameError, SystemError, AttributeError):
            logger.debug(
                "Could not import or instantiate cantact, so no configurations are available"
            )
            return []

        channels: list[AutoDetectedConfig] = []
        for i in range(interface.channel_count()):
            channels.append({"interface": "cantact", "channel": i})
        return channels

    @deprecated_args_alias(
        deprecation_start="4.2.0", deprecation_end="5.0.0", bit_timing="timing"
    )
    def __init__(
        self,
        channel: int,
        bitrate: int = 500_000,
        poll_interval: float = 0.01,
        monitor: bool | None = None,
        timing: BitTiming | BitTimingFd | None = None,
        listen_only: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """
        :param int channel:
            Channel number (zero indexed, labeled on multi-channel devices)
        :param int bitrate:
            Bitrate in bits/s
        :param monitor:
            If true, operate in listen-only monitoring mode.
            If ``listen_only`` is also given with a contradicting value,
            :class:`ValueError` is raised.

            .. deprecated:: 4.7.0
                Use ``listen_only`` instead.
        :param timing:
            Optional :class:`~can.BitTiming` instance to use for custom bit timing setting.
            If this argument is set then it overrides the bitrate argument. The
            `f_clock` value of the timing instance must be set to 24_000_000 (24MHz)
            for standard CAN.
            CAN FD and the :class:`~can.BitTimingFd` class are not supported.
        :param listen_only:
            If true, operate in listen-only monitoring mode. In this mode,
            :meth:`send` raises :class:`~can.exceptions.CanOperationError`.
            If ``None`` (the default), the monitor mode of the device is left
            unchanged.
        """
        if monitor is not None:
            _warn_listen_only_deprecated("The 'monitor' argument", "'listen_only'")
            if listen_only is not None and listen_only != bool(monitor):
                raise ValueError(
                    f"monitor={monitor!r} contradicts listen_only={listen_only!r}"
                )
            listen_only = bool(monitor)
        self._listen_only = bool(listen_only)

        if kwargs.get("_testing", False):
            self.interface = MockInterface()
        else:
            if cantact is None:
                raise CanInterfaceNotImplementedError(
                    "The CANtact module is not installed. "
                    "Install it using `python -m pip install cantact`"
                )
            with error_check(
                "Cannot create the cantact.Interface", CanInitializationError
            ):
                self.interface = cantact.Interface()

        self.channel = int(channel)
        self.channel_info = f"CANtact: ch:{channel}"
        self._can_protocol = CanProtocol.CAN_20

        # Configure the interface
        with error_check("Cannot setup the cantact.Interface", CanInitializationError):
            if isinstance(timing, BitTiming):
                timing = check_or_adjust_timing_clock(timing, valid_clocks=[24_000_000])

                # use custom bit timing
                self.interface.set_bit_timing(
                    int(channel),
                    int(timing.brp),
                    int(timing.tseg1),
                    int(timing.tseg2),
                    int(timing.sjw),
                )
            elif isinstance(timing, BitTimingFd):
                raise NotImplementedError(
                    f"CAN FD is not supported by {self.__class__.__name__}."
                )
            else:
                # use bitrate
                self.interface.set_bitrate(int(channel), int(bitrate))

            self.interface.set_enabled(int(channel), True)
            if listen_only is not None:
                self.interface.set_monitor(int(channel), listen_only)
            self.interface.start()

        super().__init__(
            channel=channel,
            bitrate=bitrate,
            poll_interval=poll_interval,
            **kwargs,
        )

    def _recv_internal(self, timeout: float | None) -> tuple[Message | None, bool]:
        # cantact takes the timeout as u64 milliseconds and holds the GIL while
        # it waits, so wait in steps of at most 200 ms until the timeout expires.
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with error_check("Cannot receive message"):
                left = 0.2 if deadline is None else deadline - time.monotonic()
                frame = self.interface.recv(math.ceil(min(max(left, 0), 0.2) * 1000))
            if frame is not None:
                break
            if deadline is not None and time.monotonic() >= deadline:
                # timeout occurred
                return None, False

        msg = Message(
            arbitration_id=frame["id"],
            is_extended_id=frame["extended"],
            timestamp=frame["timestamp"],
            is_remote_frame=frame["rtr"],
            dlc=frame["dlc"],
            data=frame["data"][: frame["dlc"]],
            channel=frame["channel"],
            is_rx=(not frame["loopback"]),  # received if not loopback frame
        )
        return msg, False

    def send(self, msg: Message, timeout: float | None = None) -> None:
        if self._listen_only:
            raise CanOperationError("Cannot send in listen-only mode")
        with error_check("Cannot send message"):
            self.interface.send(
                self.channel,
                msg.arbitration_id,
                bool(msg.is_extended_id),
                bool(msg.is_remote_frame),
                msg.dlc,
                msg.data,
            )

    def shutdown(self) -> None:
        super().shutdown()
        with error_check("Cannot shutdown interface"):
            self.interface.stop()


def mock_recv(timeout: int) -> dict[str, Any] | None:
    if timeout > 0:
        return {
            "id": 0x123,
            "extended": False,
            "timestamp": time.time(),
            "loopback": False,
            "rtr": False,
            "dlc": 8,
            "data": [1, 2, 3, 4, 5, 6, 7, 8],
            "channel": 0,
        }
    else:
        # simulate timeout when timeout = 0
        return None


class MockInterface:
    """
    Mock interface to replace real interface when testing.
    This allows for tests to run without actual hardware.
    """

    start = Mock()
    set_bitrate = Mock()
    set_bit_timing = Mock()
    set_enabled = Mock()
    set_monitor = Mock()
    stop = Mock()
    send = Mock()
    channel_count = Mock(return_value=1)

    recv = Mock(side_effect=mock_recv)
