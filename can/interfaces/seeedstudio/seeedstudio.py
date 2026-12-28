"""
To Support the Seeed USB-Can analyzer interface. The device will appear
as a serial port, for example "/dev/ttyUSB0" on Linux machines
or "COM1" on Windows.
https://www.seeedstudio.com/USB-CAN-Analyzer-p-2888.html
SKU 114991193
"""

import io
import logging
import struct
from time import time
from typing import Any

import can
from can import BusABC, CanProtocol, Message
from can.typechecking import CanFilters
from can.util import _warn_listen_only_deprecated

logger = logging.getLogger("seeedbus")

try:
    import serial
except ImportError:
    logger.warning(
        "You won't be able to use the serial can backend without "
        "the serial module installed!"
    )
    serial = None


class SeeedBus(BusABC):
    """
    Enable basic can communication over a USB-CAN-Analyzer device.
    """

    BITRATE = {
        1000000: 0x01,
        800000: 0x02,
        500000: 0x03,
        400000: 0x04,
        250000: 0x05,
        200000: 0x06,
        125000: 0x07,
        100000: 0x08,
        50000: 0x09,
        20000: 0x0A,
        10000: 0x0B,
        5000: 0x0C,
    }

    FRAMETYPE = {"STD": 0x01, "EXT": 0x02}

    OPERATIONMODE = {
        "normal": 0x00,
        "loopback": 0x01,
        "silent": 0x02,
        "loopback_and_silent": 0x03,
    }

    def __init__(
        self,
        channel: str,
        baudrate: int = 2000000,
        timeout: float = 0.1,
        frame_type: str = "STD",
        operation_mode: str = "normal",
        bitrate: int = 500000,
        can_filters: CanFilters | None = None,
        listen_only: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """
        :param str channel:
            The serial device to open. For example "/dev/ttyS1" or
            "/dev/ttyUSB0" on Linux or "COM1" on Windows systems.

        :param baudrate:
            The default matches required baudrate

        :param float timeout:
            Timeout for the serial device in seconds (default 0.1).

        :param str frame_type:
            STD or EXT, to select standard or extended messages

        :param operation_mode
            normal or loopback. With ``listen_only``, loopback selects the
            device's loopback and silent mode.

            .. deprecated:: 4.7.0
                The ``"silent"`` and ``"loopback_and_silent"`` modes are
                deprecated. Use ``listen_only=True`` instead, combined with
                ``"loopback"`` for ``"loopback_and_silent"``. With
                ``listen_only=False``, these modes raise :class:`ValueError`.

        :param bitrate
            CAN bus bit rate, selected from available list.

        :param can_filters:
            A list of CAN filter dictionaries. If one filter is provided,
            it will be used by the high-performance hardware filter. If
            zero or more than one filter is provided, software-based
            filtering will be used. The ``extended`` key cannot be passed
            to the hardware filter, so a filter with this key is also
            checked in software. :meth:`~can.BusABC.set_filters` applies new
            filters the same way. Defaults to None (no filtering).

        :param listen_only:
            If True, open the device in silent mode. In silent mode,
            :meth:`send` raises :class:`~can.exceptions.CanOperationError`,
            unless ``operation_mode`` is loopback: then sent messages are not
            put on the bus, but only looped back by the device. If False or
            None (the default), the device opens in normal mode.

        :raises ValueError:
            If ``operation_mode`` is invalid or contradicts ``listen_only``.
        :raises can.CanInitializationError: If the given parameters are invalid.
        :raises can.CanInterfaceNotImplementedError: If the serial module is not installed.
        """

        if serial is None:
            raise can.CanInterfaceNotImplementedError(
                "the serial module is not installed"
            )

        self.bit_rate = bitrate
        self.frame_type = frame_type
        if operation_mode not in self.OPERATIONMODE:
            raise ValueError(f"Invalid operation_mode {operation_mode!r}")
        if operation_mode in ("silent", "loopback_and_silent"):
            loopback = operation_mode == "loopback_and_silent"
            _warn_listen_only_deprecated(
                f"The operation_mode '{operation_mode}'",
                (
                    "'listen_only=True' with operation_mode 'loopback'"
                    if loopback
                    else "'listen_only=True'"
                ),
            )
            if listen_only is not None and not listen_only:
                raise ValueError(
                    f"operation_mode {operation_mode!r} contradicts listen_only=False"
                )
            listen_only = True
            operation_mode = "loopback" if loopback else "normal"
        if listen_only:
            operation_mode = (
                "loopback_and_silent" if operation_mode == "loopback" else "silent"
            )
        self._listen_only = bool(listen_only)
        self.op_mode = operation_mode
        # in listen-only mode, sending is only possible with loopback
        self._send_blocked = operation_mode == "silent"
        # set by _apply_filters()
        self._is_filtered = False
        self.filter_id = self.mask_id = struct.pack("<I", 0)
        self._can_protocol = CanProtocol.CAN_20

        if not channel:
            raise can.CanInitializationError("Must specify a serial port.")

        self.channel_info = "Serial interface: " + channel
        try:
            self.ser = serial.Serial(
                channel, baudrate=baudrate, timeout=timeout, rtscts=False
            )
        except ValueError as error:
            raise can.CanInitializationError(
                "could not create the serial device"
            ) from error

        # BusABC.__init__ calls _apply_filters(), which sends the init frame
        super().__init__(channel=channel, can_filters=can_filters, **kwargs)

    def _apply_filters(self, filters: CanFilters | None) -> None:
        can_id = 0x00
        can_mask = 0x00
        is_filtered = False
        self._is_filtered = False

        if filters and len(filters) == 1:
            hw_filter = filters[0]
            can_id = hw_filter["can_id"]
            can_mask = hw_filter["can_mask"]
            # the extended key cannot be passed to the device
            is_filtered = "extended" not in hw_filter

        self.filter_id = struct.pack("<I", can_id)
        self.mask_id = struct.pack("<I", can_mask)
        self.init_frame()
        self._is_filtered = is_filtered

    def shutdown(self):
        """
        Close the serial interface.
        """
        super().shutdown()
        self.ser.close()

    def init_frame(self) -> None:
        """
        Send init message to setup the device for comms. this is called during
        interface creation and by :meth:`~can.BusABC.set_filters`.
        """
        byte_msg = bytearray()
        byte_msg.append(0xAA)  # Frame Start Byte 1
        byte_msg.append(0x55)  # Frame Start Byte 2
        byte_msg.append(0x12)  # Initialization Message ID
        byte_msg.append(SeeedBus.BITRATE[self.bit_rate])  # CAN Baud Rate
        byte_msg.append(SeeedBus.FRAMETYPE[self.frame_type])
        byte_msg.extend(self.filter_id)
        byte_msg.extend(self.mask_id)
        byte_msg.append(SeeedBus.OPERATIONMODE[self.op_mode])
        byte_msg.append(0x01)  # Follows 'Send once' in windows app.

        byte_msg.extend([0x00] * 4)  # Manual bitrate config, details unknown.

        crc = sum(byte_msg[2:]) & 0xFF
        byte_msg.append(crc)

        logger.debug("init_frm:\t%s", byte_msg.hex())
        try:
            self.ser.write(byte_msg)
        except Exception as error:
            raise can.CanInitializationError("could send init frame") from error

    def flush_buffer(self):
        self.ser.flushInput()

    def status_frame(self):
        """
        Send status request message over the serial device.  The device will
        respond but details of error codes are unknown but are logged - DEBUG.
        """
        byte_msg = bytearray()
        byte_msg.append(0xAA)  # Frame Start Byte 1
        byte_msg.append(0x55)  # Frame Start Byte 2
        byte_msg.append(0x04)  # Status Message ID
        byte_msg.append(0x00)  # In response packet - Rx error count
        byte_msg.append(0x00)  # In response packet - Tx error count

        byte_msg.extend([0x00] * 14)

        crc = sum(byte_msg[2:]) & 0xFF
        byte_msg.append(crc)

        logger.debug("status_frm:\t%s", byte_msg.hex())
        self._write(byte_msg)

    def send(self, msg, timeout=None):
        """
        Send a message over the serial device.

        :param can.Message msg:
            Message to send.

        :param timeout:
            This parameter will be ignored. The timeout value of the channel is
            used instead.

        :raises can.CanOperationError:
            If the bus was opened in listen-only mode without loopback, or if
            *msg* is a CAN FD frame or has a DLC greater than 8.
        """
        if self._send_blocked:
            raise can.CanOperationError("Cannot send in listen-only mode")
        if msg.is_fd:
            raise can.CanOperationError(
                "CAN FD is not supported by the Seeed Studio interface"
            )
        if msg.dlc > 8:
            raise can.CanOperationError(
                "Seeed Studio interface only supports frames with a DLC of at most 8"
            )

        byte_msg = bytearray()
        byte_msg.append(0xAA)

        m_type = 0xC0
        if msg.is_extended_id:
            m_type += 1 << 5

        if msg.is_remote_frame:
            m_type += 1 << 4

        m_type += msg.dlc
        byte_msg.append(m_type)

        if msg.is_extended_id:
            a_id = struct.pack("<I", msg.arbitration_id)
        else:
            a_id = struct.pack("<H", msg.arbitration_id)

        byte_msg.extend(a_id)
        byte_msg.extend(msg.data)
        byte_msg.append(0x55)

        logger.debug("sending:\t%s", byte_msg.hex())
        self._write(byte_msg)

    def _write(self, byte_msg: bytearray) -> None:
        try:
            self.ser.write(byte_msg)
        except serial.PortNotOpenError as error:
            raise can.CanOperationError("writing to closed port") from error
        except serial.SerialTimeoutException as error:
            raise can.CanTimeoutError() from error

    def _recv_internal(self, timeout):
        """
        Read a message from the serial device.

        :param timeout:

            .. warning::
                This parameter will be ignored. The timeout value of the
                channel is used.

        :return:
            1.  a message that was read or None on timeout
            2.  a bool that is True if hw_filter is enabled, else False

        :rtype:
            can.Message, bool
        """
        try:
            # ser.read can return an empty string
            # or raise a SerialException
            rx_byte_1 = self.ser.read()

        except serial.PortNotOpenError as error:
            raise can.CanOperationError("reading from closed port") from error
        except serial.SerialException:
            return None, self._is_filtered

        if rx_byte_1 and ord(rx_byte_1) == 0xAA:
            try:
                rx_byte_2 = ord(self.ser.read())

                time_stamp = time()
                if rx_byte_2 == 0x55:
                    status = bytearray([0xAA, 0x55])
                    status += bytearray(self.ser.read(18))
                    logger.debug("status resp:\t%s", status.hex())

                else:
                    length = int(rx_byte_2 & 0x0F)
                    is_extended = bool(rx_byte_2 & 0x20)
                    is_remote = bool(rx_byte_2 & 0x10)
                    if is_extended:
                        s_3_4_5_6 = bytearray(self.ser.read(4))
                        arb_id = (struct.unpack("<I", s_3_4_5_6))[0]

                    else:
                        s_3_4 = bytearray(self.ser.read(2))
                        arb_id = (struct.unpack("<H", s_3_4))[0]

                    data = bytearray(self.ser.read(length))
                    end_packet = ord(self.ser.read())
                    if end_packet == 0x55:
                        msg = Message(
                            timestamp=time_stamp,
                            arbitration_id=arb_id,
                            is_extended_id=is_extended,
                            is_remote_frame=is_remote,
                            dlc=length,
                            data=data,
                        )
                        logger.debug("recv message: %s", str(msg))
                        return msg, self._is_filtered

                    else:
                        return None, self._is_filtered

            except serial.PortNotOpenError as error:
                raise can.CanOperationError("reading from closed port") from error
            except serial.SerialException as error:
                raise can.CanOperationError(
                    "failed to read message information"
                ) from error

        return None, self._is_filtered

    def fileno(self):
        try:
            return self.ser.fileno()
        except io.UnsupportedOperation as excption:
            logger.warning(
                "fileno is not implemented using current CAN bus: %s", str(excption)
            )
            return -1
