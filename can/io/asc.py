"""
Contains handling of ASC logging files.

Example .asc files:
    - https://bitbucket.org/tobylorenz/vector_asc/src/master/src/Vector/ASC/tests/unittests/data/
    - under `test/data/logfile.asc`
"""

import itertools
import logging
import re
from collections.abc import Generator
from datetime import UTC, datetime, tzinfo
from typing import Any, Final, Literal, TextIO

from ..message import Message
from ..typechecking import StringPathLike
from ..util import channel2int, dlc2len, len2dlc
from .generic import TextIOMessageReader, TextIOMessageWriter

CAN_MSG_EXT = 0x80000000
CAN_ID_MASK = 0x1FFFFFFF
ASC_FLAG_REMOTE_FRAME = 0x10
ASC_FLAG_FD_FRAME = 0x1000
BASE_HEX = 16
BASE_DEC = 10
ASC_TRIGGER_REGEX: Final = re.compile(
    r"begin\s+triggerblock\s+\w+\s+(?P<datetime_string>.+)", re.IGNORECASE
)
ASC_MESSAGE_REGEX: Final = re.compile(
    r"\d+\.\d+\s+(\d+\s+(\w+\s+(Tx|Rx)|ErrorFrame)|CANFD)",
    re.ASCII | re.IGNORECASE,
)
ASC_EVENT_REGEX: Final = re.compile(r"(?P<timestamp>\d+\.\d+)\s", re.ASCII)


logger = logging.getLogger("can.io.asc")


class ASCReader(TextIOMessageReader):
    """
    Iterator of CAN messages from a ASC logging file. Meta data (comments,
    bus statistics, J1939 Transport Protocol messages) is ignored.
    Malformed CAN frame records are skipped with a warning containing the record.
    """

    def __init__(
        self,
        file: StringPathLike | TextIO,
        base: str = "hex",
        relative_timestamp: bool = True,
        tz: tzinfo | None = None,
        **kwargs: Any,
    ) -> None:
        """
        :param file:
            a path-like object or a file-like object to read from.
            If this is a file-like object, it must be opened in text
            read mode, not binary read mode.
        :param base:
            Select the base ('hex' or 'dec') for CAN IDs and data bytes.
            If the header of the ASC file contains base information,
            this value will be overwritten. Default is "hex".
        :param relative_timestamp:
            Select whether the timestamps are
            `relative` (starting at 0.0) or `absolute` (starting at
            the system time). Default is `True` (relative).
        :param tz:
            Timezone for absolute timestamps. Defaults to ``None``, which
            means local time, including daylight saving time.
        """
        super().__init__(file, mode="r")

        if not self.file:
            raise ValueError("The given file cannot be None")
        self.base = base
        self._timezone = tz
        self._converted_base = self._check_base(base)
        self.relative_timestamp = relative_timestamp
        self.date: str | None = None
        self.start_time = 0.0
        self._last_timestamp = 0.0
        self.timestamps_format: str | None = None
        self.internal_events_logged = False

    def _extract_header(self) -> str | None:
        for _line in self.file:
            line = _line.strip()

            datetime_match = re.match(
                r"date\s+\w+\s+(?P<datetime_string>.+)", line, re.IGNORECASE
            )
            base_match = re.match(
                r"base\s+(?P<base>hex|dec)(?:\s+timestamps\s+"
                r"(?P<timestamp_format>absolute|relative))?",
                line,
                re.IGNORECASE,
            )
            comment_match = re.match(r"//.*", line)
            events_match = re.match(
                r"(?P<no_events>no)?\s*internal\s+events\s+logged", line, re.IGNORECASE
            )

            if datetime_match:
                self.date = datetime_match.group("datetime_string")
                self.start_time = (
                    0.0
                    if self.relative_timestamp
                    else self._datetime_to_timestamp(self.date, self._timezone)
                )
                continue

            if base_match:
                base = base_match.group("base")
                timestamp_format = base_match.group("timestamp_format")
                self.base = base
                self._converted_base = self._check_base(self.base)
                self.timestamps_format = timestamp_format or "absolute"
                continue

            if comment_match:
                continue

            if events_match:
                self.internal_events_logged = events_match.group("no_events") is None
                return None

            return _line
        return None

    @staticmethod
    def _datetime_to_timestamp(datetime_string: str, tz: tzinfo | None) -> float:
        month_map = {
            "jan": 1,
            "feb": 2,
            "mar": 3,
            "apr": 4,
            "may": 5,
            "jun": 6,
            "jul": 7,
            "aug": 8,
            "sep": 9,
            "oct": 10,
            "nov": 11,
            "dec": 12,
            "mär": 3,
            "mai": 5,
            "okt": 10,
            "dez": 12,
        }

        datetime_formats = (
            "%m %d %I:%M:%S.%f %p %Y",
            "%m %d %I:%M:%S %p %Y",
            "%m %d %H:%M:%S.%f %Y",
            "%m %d %H:%M:%S %Y",
            "%m %d %H:%M:%S.%f %p %Y",
            "%m %d %H:%M:%S %p %Y",
        )

        datetime_string_parts = datetime_string.split(" ", 1)
        month = datetime_string_parts[0].strip().lower()

        try:
            datetime_string_parts[0] = f"{month_map[month]:02d}"
        except KeyError:
            raise ValueError(f"Unsupported month abbreviation: {month}") from None
        datetime_string = " ".join(datetime_string_parts)

        for format_str in datetime_formats:
            try:
                dt = datetime.strptime(datetime_string, format_str)
            except ValueError:
                continue
            if tz is not None:
                return dt.replace(tzinfo=tz).timestamp()
            # The UTC offset of dt depends on the instant being computed (DST),
            # and naive dt.timestamp() raises OSError on Windows near the epoch.
            # So start from a guess before the result, then twice look up the
            # offset at the guess and convert dt with it: the second pass corrects
            # for a DST change after the guess. Starting early also resolves an
            # ambiguous time to its earlier occurrence. Windows needs the clamp.
            ts = dt.replace(tzinfo=UTC).timestamp() - 86400
            for _ in range(2):
                local = datetime.fromtimestamp(max(ts, 0.0), UTC).astimezone()
                ts = dt.replace(tzinfo=local.tzinfo).timestamp()
            return ts

        raise ValueError(f"Unsupported datetime format: '{datetime_string}'")

    def _extract_can_id(self, str_can_id: str, msg_kwargs: dict[str, Any]) -> None:
        if str_can_id[-1:].lower() == "x":
            msg_kwargs["is_extended_id"] = True
            can_id = int(str_can_id[0:-1], self._converted_base)
        else:
            msg_kwargs["is_extended_id"] = False
            can_id = int(str_can_id, self._converted_base)
        msg_kwargs["arbitration_id"] = can_id

    @staticmethod
    def _check_base(base: str) -> int:
        if base not in ["hex", "dec"]:
            raise ValueError('base should be either "hex" or "dec"')
        return BASE_DEC if base == "dec" else BASE_HEX

    def _parse_data(self, fields: list[str], data_length: int) -> bytearray:
        if len(fields) < data_length:
            raise ValueError(
                f"Expected {data_length} data bytes, but only found {len(fields)}"
            )
        return bytearray(
            int(byte, self._converted_base) for byte in fields[:data_length]
        )

    def _process_classic_can_frame(
        self, line: str, msg_kwargs: dict[str, Any]
    ) -> Message:
        # CAN error frame
        if line.strip()[0:10].lower() == "errorframe":
            # Error Frame
            msg_kwargs["is_error_frame"] = True
        else:
            abr_id_str, direction, rest_of_message = line.split(None, 2)
            msg_kwargs["is_rx"] = direction == "Rx"
            self._extract_can_id(abr_id_str, msg_kwargs)

            if rest_of_message[0].lower() == "r":
                # CAN Remote Frame
                msg_kwargs["is_remote_frame"] = True
                remote_data = rest_of_message.split()
                if len(remote_data) > 1:
                    try:
                        dlc = int(remote_data[1], self._converted_base)
                    except ValueError:
                        pass  # no DLC, the line goes on with "Length = ..."
                    else:
                        # a raw DLC of 9 to 15 still requests 8 bytes
                        msg_kwargs["dlc"] = min(8, dlc)
            else:
                # Classic CAN Message
                try:
                    # There is data after DLC
                    _, dlc_str, data = rest_of_message.split(None, 2)
                except ValueError:
                    # No data after DLC
                    _, dlc_str = rest_of_message.split(None, 1)
                    data = ""

                # a Classical CAN frame with a raw DLC of 9 to 15 still carries 8 bytes
                dlc = min(8, int(dlc_str, self._converted_base))
                msg_kwargs["dlc"] = dlc
                msg_kwargs["data"] = self._parse_data(data.split(), dlc)

        return Message(**msg_kwargs)

    def _process_fd_can_frame(self, line: str, msg_kwargs: dict[str, Any]) -> Message:
        fields = line.split()
        if len(fields) >= 4 and fields[1] not in ("Rx", "Tx", "TxRq"):
            # CANoe 7.x uses <channel> <id> <direction> instead of
            # <channel> <direction> <id>.
            channel, can_id_str, direction = fields[:3]
            msg_kwargs["channel"] = int(channel) - 1
            msg_kwargs["is_rx"] = direction == "Rx"
            self._extract_can_id(can_id_str, msg_kwargs)

            rest = fields[3:]
            if len(rest) < 3:
                raise ValueError(f"Malformed CAN FD message: {line}")

            brs, esi = rest[0], rest[1]
            marker = rest[2].lower()
            if marker not in ("d", "r"):
                raise ValueError(f"Malformed CAN FD message: {line}")

            if marker == "r":
                if len(rest) < 4:
                    raise ValueError(f"Malformed CAN FD remote frame: {line}")
                dlc_code = int(rest[3], 16)
                msg_kwargs["is_fd"] = False
                msg_kwargs["is_remote_frame"] = True
                msg_kwargs["dlc"] = min(8, dlc_code)
                return Message(**msg_kwargs)

            if len(rest) < 5:
                raise ValueError(f"Malformed CAN FD data frame: {line}")
            data_length = int(rest[4])
            msg_kwargs["is_fd"] = True
            msg_kwargs["bitrate_switch"] = brs == "1"
            msg_kwargs["error_state_indicator"] = esi == "1"
            msg_kwargs["dlc"] = data_length
            msg_kwargs["data"] = self._parse_data(rest[5:], data_length)
            return Message(**msg_kwargs)

        channel, direction, rest_of_message = line.split(None, 2)
        # See ASCWriter
        msg_kwargs["channel"] = int(channel) - 1
        msg_kwargs["is_rx"] = direction == "Rx"

        # CAN FD error frame
        if rest_of_message.strip()[:10].lower() == "errorframe":
            # Error Frame
            # TODO: maybe use regex to parse BRS, ESI, etc?
            msg_kwargs["is_error_frame"] = True
        else:
            can_id_str, frame_name_or_brs, rest_of_message = rest_of_message.split(
                None, 2
            )

            if frame_name_or_brs.isdigit():
                brs = frame_name_or_brs
                esi, dlc_str, data_length_str, data = rest_of_message.split(None, 3)
            else:
                brs, esi, dlc_str, data_length_str, data = rest_of_message.split(
                    None, 4
                )

            self._extract_can_id(can_id_str, msg_kwargs)
            dlc = int(dlc_str, self._converted_base)
            data_length = int(data_length_str)
            fields = data.split()
            # The CANFD record layout also carries classic CAN data and remote frames.
            # The flags follow the payload, message duration and message length.
            try:
                flags = int(fields[data_length + 2], BASE_HEX)
            except (IndexError, ValueError):
                # Preserve the existing interpretation of records without a flags field.
                is_fd = True
                is_remote = data_length == 0
            else:
                # Some older logs omit the FD bit even for payloads over eight bytes.
                is_fd = bool(flags & ASC_FLAG_FD_FRAME) or data_length > 8
                is_remote = not is_fd and bool(flags & ASC_FLAG_REMOTE_FRAME)
            msg_kwargs["is_fd"] = is_fd
            msg_kwargs["bitrate_switch"] = is_fd and brs == "1"
            msg_kwargs["error_state_indicator"] = is_fd and esi == "1"
            if is_remote:
                msg_kwargs["is_remote_frame"] = True
                msg_kwargs["dlc"] = dlc
            else:
                if dlc2len(dlc) != data_length:
                    logger.warning(
                        "DLC vs Data Length mismatch %d[%d] != %d",
                        dlc,
                        dlc2len(dlc),
                        data_length,
                    )
                msg_kwargs["dlc"] = data_length

            msg_kwargs["data"] = self._parse_data(fields, data_length)

        return Message(**msg_kwargs)

    def __iter__(self) -> Generator[Message, None, None]:
        first_line = self._extract_header()
        lines = (
            self.file
            if first_line is None
            else itertools.chain([first_line], self.file)
        )

        for _line in lines:
            line = _line.strip()

            if trigger_match := ASC_TRIGGER_REGEX.match(line):
                datetime_str = trigger_match.group("datetime_string")
                self.start_time = (
                    0.0
                    if self.relative_timestamp
                    else self._datetime_to_timestamp(datetime_str, self._timezone)
                )
                self._last_timestamp = self.start_time
                continue

            # Handle the "Start of measurement" line
            if re.match(r"^\d+\.\d+\s+Start of measurement", line):
                # Skip this line as it's just an indicator
                continue

            if not ASC_MESSAGE_REGEX.match(line):
                # line might be a comment, chip status,
                # J1939 message or some other unsupported event
                if event_match := ASC_EVENT_REGEX.match(line):
                    # relative timestamps count from the preceding event of any type
                    self._last_timestamp += float(event_match.group("timestamp"))
                continue

            msg_kwargs: dict[str, float | bool | int] = {}
            try:
                _timestamp, channel, rest_of_message = line.split(None, 2)
                if self.timestamps_format == "relative" and not self.relative_timestamp:
                    self._last_timestamp += float(_timestamp)
                    timestamp = self._last_timestamp
                else:
                    timestamp = float(_timestamp) + self.start_time
                msg_kwargs["timestamp"] = timestamp
                if channel == "CANFD":
                    msg_kwargs["is_fd"] = True
                elif channel.isdigit():
                    # See ASCWriter
                    msg_kwargs["channel"] = int(channel) - 1
                else:
                    # Not a CAN message. Possible values include "statistic", J1939TP
                    continue
            except ValueError:
                # Some other unprocessed or unknown format
                continue

            try:
                if "is_fd" not in msg_kwargs:
                    msg = self._process_classic_can_frame(rest_of_message, msg_kwargs)
                else:
                    msg = self._process_fd_can_frame(rest_of_message, msg_kwargs)
            except ValueError as exc:
                logger.warning("Skipping malformed ASC frame: %s (%s)", line, exc)
                continue
            if msg is not None:
                yield msg

        self.stop()


class ASCWriter(TextIOMessageWriter):
    """Logs CAN data to an ASCII log file (.asc).

    The measurement starts with the timestamp of the first registered message.
    If a message has a timestamp smaller than the previous one or None,
    it gets assigned the timestamp that was written for the last message.
    It the first message does not have a timestamp, it is set to zero.
    """

    FORMAT_MESSAGE = "{channel}  {id:<15} {dir:<4} {dtype} {data}"
    FORMAT_MESSAGE_FD = (
        "CANFD "
        "{channel:>3} "
        "{dir:<4} "
        "{id:>8}  "
        "{symbolic_name:>32} "
        "{brs} "
        "{esi} "
        "{dlc:x} "
        "{data_length:>2} "
        "{data} "
        "{message_duration:>8} "
        "{message_length:>4} "
        "{flags:>8X} "
        "{crc:>8} "
        "{bit_timing_conf_arb:>8} "
        "{bit_timing_conf_data:>8} "
        "{bit_timing_conf_ext_arb:>8} "
        "{bit_timing_conf_ext_data:>8}"
    )
    FORMAT_DATE = "%a %b %d %H:%M:%S.{} %Y"
    FORMAT_EVENT = "{timestamp: 9.6f} {message}\n"

    def __init__(
        self,
        file: StringPathLike | TextIO,
        channel: int = 1,
        tz: tzinfo | None = None,
        timestamps_format: Literal["absolute", "relative"] = "absolute",
        **kwargs: Any,
    ) -> None:
        """
        :param file:
            a path-like object or a file-like object to write to.
            If this is a file-like object, it must be opened in text
            write mode, not binary write mode.
        :param channel:
            a default channel to use when the message does not
            have a channel set. Default is 1.
        :param tz:
            Timezone for timestamps in the log file. Defaults to ``None``,
            which means local time, including daylight saving time.
        :param timestamps_format:
            the format of timestamps in the header.
            Use ``"absolute"`` (default) so that readers can recover
            the original wall-clock timestamps by combining the
            per-message offset with the trigger-block start time.
            Use ``"relative"`` when only the elapsed time from the
            start of the recording matters and no absolute time
            recovery is needed.
        :raises ValueError: if *timestamps_format* is not ``"absolute"`` or
                            ``"relative"``
        """
        if timestamps_format not in ("absolute", "relative"):
            raise ValueError(
                f"timestamps_format must be 'absolute' or 'relative', "
                f"got {timestamps_format!r}"
            )
        if kwargs.get("append", False):
            raise ValueError(
                f"{self.__class__.__name__} is currently not equipped to "
                f"append messages to an existing file."
            )
        super().__init__(file, mode="w")

        self._timezone = tz
        self.channel = channel
        self.timestamps_format = timestamps_format

        # write start of file header
        start_time = self._format_header_datetime(datetime.now(tz=self._timezone))
        self.file.write(f"date {start_time}\n")
        self.file.write(f"base hex  timestamps {self.timestamps_format}\n")
        self.file.write("internal events logged\n")

        # the last part is written with the timestamp of the first message
        self.header_written = False
        self.last_timestamp = 0.0
        self.started = 0.0

    def _format_header_datetime(self, dt: datetime) -> str:
        # Note: CANoe requires that the microsecond field only have 3 digits
        # Since Python strftime only supports microsecond formatters, we must
        # manually include the millisecond portion before passing the format
        # to strftime
        msec = dt.microsecond // 1000 % 1000
        format_w_msec = self.FORMAT_DATE.format(f"{msec:03d}")
        return dt.strftime(format_w_msec)

    def stop(self) -> None:
        # This is guaranteed to not be None since we raise ValueError in __init__
        if not self.file.closed:
            self.file.write("End TriggerBlock\n")
        super().stop()

    def log_event(self, message: str, timestamp: float | None = None) -> None:
        """Add a message to the log file.

        :param message: an arbitrary message
        :param timestamp: the absolute timestamp of the event
        """

        if not message:  # if empty or None
            logger.debug("ASCWriter: ignoring empty message")
            return

        # this is the case for the very first message:
        if not self.header_written:
            self.started = self.last_timestamp = timestamp or 0.0

            # an aware start_time keeps .timestamp() below Windows-safe near the epoch
            start_time = datetime.fromtimestamp(self.last_timestamp, UTC).astimezone(
                self._timezone
            )
            formatted_date = self._format_header_datetime(start_time)
            # the header only holds milliseconds, so measure the offsets from that
            self.started = self.last_timestamp = start_time.replace(
                microsecond=start_time.microsecond // 1000 * 1000
            ).timestamp()

            self.file.write(f"Begin Triggerblock {formatted_date}\n")
            self.header_written = True
            self.log_event("Start of measurement")  # caution: this is a recursive call!
        # Use last known timestamp if unknown
        if timestamp is None:
            timestamp = self.last_timestamp
        timestamp = max(timestamp, self.last_timestamp)
        # Compute written timestamp based on configured format
        if self.timestamps_format == "absolute":
            # offsets from the start of measurement
            written_timestamp = timestamp - self.started
        else:
            # deltas from the preceding event
            written_timestamp = timestamp - self.last_timestamp
        # Track last timestamp so the next event can compute its delta
        self.last_timestamp = timestamp
        line = self.FORMAT_EVENT.format(timestamp=written_timestamp, message=message)
        self.file.write(line)

    def on_message_received(self, msg: Message) -> None:
        channel = channel2int(msg.channel)
        if channel is None:
            channel = self.channel
        else:
            # Many interfaces start channel numbering at 0 which is invalid
            channel += 1

        if msg.is_error_frame:
            self.log_event(f"{channel}  ErrorFrame", msg.timestamp)
            return
        if msg.is_remote_frame:
            dtype = f"r {msg.dlc:x}"  # New after v8.5
            data: str = ""
        else:
            dtype = f"d {msg.dlc:x}"
            data = msg.data.hex(" ").upper()
        arb_id = f"{msg.arbitration_id:X}"
        if msg.is_extended_id:
            arb_id += "x"
        if msg.is_fd:
            flags = ASC_FLAG_FD_FRAME
            if msg.bitrate_switch:
                flags |= 1 << 13
            if msg.error_state_indicator:
                flags |= 1 << 14
            serialized = self.FORMAT_MESSAGE_FD.format(
                channel=channel,
                id=arb_id,
                dir="Rx" if msg.is_rx else "Tx",
                symbolic_name="",
                brs=1 if msg.bitrate_switch else 0,
                esi=1 if msg.error_state_indicator else 0,
                dlc=len2dlc(msg.dlc),
                data_length=len(msg.data),
                data=data,
                message_duration=0,
                message_length=0,
                flags=flags,
                crc=0,
                bit_timing_conf_arb=0,
                bit_timing_conf_data=0,
                bit_timing_conf_ext_arb=0,
                bit_timing_conf_ext_data=0,
            )
        else:
            serialized = self.FORMAT_MESSAGE.format(
                channel=channel,
                id=arb_id,
                dir="Rx" if msg.is_rx else "Tx",
                dtype=dtype,
                data=data,
            )
        self.log_event(serialized, msg.timestamp)
