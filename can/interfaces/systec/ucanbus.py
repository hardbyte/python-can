import logging
from threading import Event
from typing import Any

from can import (
    BusABC,
    BusState,
    CanError,
    CanInitializationError,
    CanOperationError,
    CanProtocol,
    Message,
)
from can.typechecking import CanFilters
from can.util import _warn_listen_only_deprecated

from .constants import *
from .exceptions import UcanException
from .structures import *
from .ucan import UcanServer

log = logging.getLogger("can.systec")


class Ucan(UcanServer):
    """
    Wrapper around UcanServer to read messages with timeout using events.
    """

    def __init__(self):
        super().__init__()
        self._msg_received_event = Event()

    def can_msg_received_event(self, channel):
        self._msg_received_event.set()

    def read_can_msg(self, channel, count, timeout):
        self._msg_received_event.clear()
        if self.get_msg_pending(
            channel, PendingFlags.PENDING_FLAG_RX_DLL
        ) == 0 and not self._msg_received_event.wait(timeout):
            return None, False
        return super().read_can_msg(channel, 1)


class UcanBus(BusABC):
    """
    The CAN Bus implemented for the SYSTEC interface.
    """

    BITRATES = {
        10000: Baudrate.BAUD_10kBit,
        20000: Baudrate.BAUD_20kBit,
        50000: Baudrate.BAUD_50kBit,
        100000: Baudrate.BAUD_100kBit,
        125000: Baudrate.BAUD_125kBit,
        250000: Baudrate.BAUD_250kBit,
        500000: Baudrate.BAUD_500kBit,
        800000: Baudrate.BAUD_800kBit,
        1000000: Baudrate.BAUD_1MBit,
    }

    def __init__(
        self,
        channel: int,
        can_filters: CanFilters | None = None,
        listen_only: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """
        :param int channel:
            The Channel id to create this bus with.

        :param list can_filters:
            See :meth:`can.BusABC.set_filters`.

        :param listen_only:
            Open the channel in listen-only mode. In listen-only mode,
            :attr:`state` is ``BusState.PASSIVE`` and :meth:`send` raises
            :class:`~can.exceptions.CanOperationError`. The mode can be switched
            at runtime with :attr:`listen_only`. If False or None (the default),
            the channel opens in normal mode.

        Backend Configuration

        :param int bitrate:
            Channel bitrate in bit/s.
            Default is 500000.

        :param int device_number:
            The device number of the USB-CAN.
            Valid values: 0 through 254. Special value 255 is reserved to detect the first connected device (should only
            be used, in case only one module is connected to the computer).
            Default is 255.

        :param can.bus.BusState state:
            BusState of the channel.
            If ``listen_only`` is also given with a contradicting value,
            :class:`ValueError` is raised.

            .. deprecated:: 4.7.0
                Use ``listen_only`` instead.

        :param bool receive_own_messages:
            If messages transmitted should also be received back.
            Default is False.

        :param int rx_buffer_entries:
            The maximum number of entries in the receive buffer.
            Default is 4096.

        :param int tx_buffer_entries:
            The maximum number of entries in the transmit buffer.
            Default is 4096.

        :raises ValueError:
            If invalid input parameter were passed.

        :raises ~can.exceptions.CanInterfaceNotImplementedError:
            If the platform is not supported.

        :raises ~can.exceptions.CanInitializationError:
            If hardware or CAN interface initialization failed.
        """
        try:
            self._ucan = Ucan()
        except CanError:
            raise
        except Exception as exception:
            raise CanInitializationError(
                "The SYSTEC ucan library has not been initialized."
            ) from exception

        self.channel = int(channel)
        self._can_protocol = CanProtocol.CAN_20

        device_number = int(kwargs.get("device_number", ANY_MODULE))

        # configuration options
        bitrate = kwargs.get("bitrate", 500000)
        if bitrate not in self.BITRATES:
            raise ValueError(f"Invalid bitrate {bitrate}")

        state = kwargs.get("state")
        if state is not None:
            _warn_listen_only_deprecated("The 'state' argument", "'listen_only'")
            if state is not BusState.ACTIVE and state is not BusState.PASSIVE:
                raise ValueError("BusState must be Active or Passive")
            passive = state is BusState.PASSIVE
            if listen_only is not None and listen_only != passive:
                raise ValueError(
                    f"state={state} contradicts listen_only={listen_only!r}"
                )
            listen_only = passive
        self._listen_only = bool(listen_only)

        # get parameters
        self._params = {
            "mode": Mode.MODE_NORMAL
            | (Mode.MODE_TX_ECHO if kwargs.get("receive_own_messages") else 0)
            | (Mode.MODE_LISTEN_ONLY if self._listen_only else 0),
            "BTR": self.BITRATES[bitrate],
        }
        # get extra parameters
        if kwargs.get("rx_buffer_entries"):
            self._params["rx_buffer_entries"] = int(kwargs.get("rx_buffer_entries"))
        if kwargs.get("tx_buffer_entries"):
            self._params["tx_buffer_entries"] = int(kwargs.get("tx_buffer_entries"))

        try:
            self._ucan.init_hardware(device_number=device_number)
            self._ucan.init_can(self.channel, **self._params)
            hw_info_ex, _, _ = self._ucan.get_hardware_info()
            self.channel_info = (
                f"{self._ucan.get_product_code_message(hw_info_ex.product_code)}, "
                f"S/N {hw_info_ex.serial}, "
                f"CH {self.channel}, "
                f"BTR {self._ucan.get_baudrate_message(self.BITRATES[bitrate])}"
            )
        except UcanException as exception:
            raise CanInitializationError() from exception

        super().__init__(
            channel=channel,
            can_filters=can_filters,
            **kwargs,
        )

    def _recv_internal(self, timeout):
        try:
            message, _ = self._ucan.read_can_msg(self.channel, 1, timeout)
        except UcanException as exception:
            raise CanOperationError() from exception

        if not message:
            return None, False

        msg = Message(
            timestamp=float(message[0].time) / 1000.0,
            is_remote_frame=bool(message[0].frame_format & MsgFrameFormat.MSG_FF_RTR),
            is_extended_id=bool(message[0].frame_format & MsgFrameFormat.MSG_FF_EXT),
            arbitration_id=message[0].id,
            dlc=len(message[0].data),
            data=message[0].data,
        )
        # the driver filter also lets some messages of the other identifier type pass
        return msg, False

    def send(self, msg, timeout=None):
        """
        Sends one CAN message.

        When a transmission timeout is set the firmware tries to send
        a message within this timeout. If it could not be sent the firmware sets
        the "auto delete" state. Within this state all transmit CAN messages for
        this channel will be deleted automatically for not blocking the other channel.

        :param can.Message msg:
            The CAN message.

        :param float timeout:
            Transmit timeout in seconds (value 0 switches off the "auto delete")

        :raises ~can.exceptions.CanOperationError:
            If the message could not be sent, or if the channel is in
            listen-only mode.
        """
        if self._listen_only:
            raise CanOperationError("Cannot send in listen-only mode")
        try:
            if timeout is not None and timeout >= 0:
                self._ucan.set_tx_timeout(self.channel, int(timeout * 1000))

            message = CanMsg(
                msg.arbitration_id,
                MsgFrameFormat.MSG_FF_STD
                | (MsgFrameFormat.MSG_FF_EXT if msg.is_extended_id else 0)
                | (MsgFrameFormat.MSG_FF_RTR if msg.is_remote_frame else 0),
                msg.data,
                msg.dlc,
            )
            self._ucan.write_can_msg(self.channel, [message])
        except UcanException as exception:
            raise CanOperationError() from exception

    @staticmethod
    def _detect_available_configs():
        configs = []
        try:
            # index, is_used, hw_info_ex, init_info
            for _, _, hw_info_ex, _ in Ucan.enumerate_hardware():
                configs.append(
                    {
                        "interface": "systec",
                        "channel": Channel.CHANNEL_CH0,
                        "device_number": hw_info_ex.device_number,
                    }
                )
                if Ucan.check_support_two_channel(hw_info_ex):
                    configs.append(
                        {
                            "interface": "systec",
                            "channel": Channel.CHANNEL_CH1,
                            "device_number": hw_info_ex.device_number,
                        }
                    )
        except (NameError, UcanException):
            log.warning("The SYSTEC ucan library has not been initialized.")
        return configs

    def _apply_filters(self, filters):
        try:
            # without "extended", 11-bit and 29-bit IDs need different register values
            if filters and len(filters) == 1 and "extended" in filters[0]:
                can_id = filters[0]["can_id"]
                can_mask = filters[0]["can_mask"]
                extended = filters[0]["extended"]
                from_id = can_id & can_mask
                to_id = from_id | (~can_mask & (0x1FFFFFFF if extended else 0x7FF))
                rtr_only = filters[0].get("rtr_only", False)
                rtr_too = filters[0].get("rtr_too", True)
                self._ucan.set_acceptance(
                    self.channel,
                    Ucan.calculate_amr(extended, from_id, to_id, rtr_only, rtr_too),
                    Ucan.calculate_acr(extended, from_id, to_id, rtr_only, rtr_too),
                )
                log.info("Hardware filtering on ID 0x%X, mask 0x%X", can_id, can_mask)
            else:
                self._ucan.set_acceptance(self.channel)
                log.info("Hardware filtering has been disabled")
        except UcanException as exception:
            raise CanOperationError() from exception

    def flush_tx_buffer(self):
        """
        Flushes the transmit buffer.

        :raises ~can.exceptions.CanError:
            If flushing of the transmit buffer failed.
        """
        log.info("Flushing transmit buffer")
        try:
            self._ucan.reset_can(self.channel, ResetFlags.RESET_ONLY_TX_BUFF)
        except UcanException as exception:
            raise CanOperationError() from exception

    @staticmethod
    def create_filter(extended, from_id, to_id, rtr_only, rtr_too):
        """
        Creates a filter for :meth:`~can.BusABC.set_filters` from a range of CAN-IDs.

        The filter ignores every ID bit in which from_id and to_id differ, so it can
        match more IDs than the range. rtr_only and rtr_too are applied by the driver,
        and only if this is the only filter that is set.

        :param bool extended:
            if True parameters from_id and to_id contains 29-bit CAN-ID

        :param int from_id:
            first CAN-ID which should be received

        :param int to_id:
            last CAN-ID which should be received

        :param bool rtr_only:
            if True only RTR-Messages should be received, and rtr_too will be ignored

        :param bool rtr_too:
            if True CAN data frames and RTR-Messages should be received

        :return: Returns list with one filter containing a "can_id", a "can_mask", an "extended",
            a "rtr_only" and a "rtr_too" key.
        """
        return [
            {
                "can_id": from_id & to_id,
                "can_mask": ~(from_id ^ to_id) & (0x1FFFFFFF if extended else 0x7FF),
                "extended": extended,
                "rtr_only": rtr_only,
                "rtr_too": rtr_too,
            }
        ]

    @property
    def listen_only(self) -> bool:
        return self._listen_only

    @listen_only.setter
    def listen_only(self, value: bool) -> None:
        try:
            # close the CAN channel
            self._ucan.shutdown(self.channel, False)
            # set mode
            if value:
                self._params["mode"] |= Mode.MODE_LISTEN_ONLY
            else:
                self._params["mode"] &= ~Mode.MODE_LISTEN_ONLY
            # reinitialize CAN channel
            self._ucan.init_can(self.channel, **self._params)
        except UcanException as exception:
            raise CanOperationError() from exception
        self._listen_only = value

    @property
    def state(self):
        """Return the current state of the channel.

        .. deprecated:: 4.7.0
            Setting the state to switch listen-only mode is deprecated.
            Use :attr:`listen_only` instead.
        """
        return BusState.PASSIVE if self._listen_only else BusState.ACTIVE

    @state.setter
    def state(self, new_state):
        _warn_listen_only_deprecated("Setting 'bus.state'", "'bus.listen_only'")
        if new_state is BusState.ACTIVE or new_state is BusState.PASSIVE:
            self.listen_only = new_state is BusState.PASSIVE

    def shutdown(self):
        """
        Shuts down all CAN interfaces and hardware interface.
        """
        super().shutdown()
        try:
            self._ucan.shutdown()
        except UcanException as exception:
            log.error(exception)
