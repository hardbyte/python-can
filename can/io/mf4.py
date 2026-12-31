"""
Contains handling of MF4 logging files.

MF4 files represent Measurement Data Format (MDF) version 4 as specified by
the ASAM MDF standard (see https://www.asam.net/standards/detail/mdf/)
"""

import abc
import copy
import heapq
import logging
from collections.abc import Callable, Generator, Iterator
from datetime import UTC, datetime, timedelta
from functools import cache
from hashlib import md5
from importlib import import_module
from io import BufferedIOBase, BytesIO
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from ..message import Message
from ..typechecking import StringPathLike
from ..util import channel2int, len2dlc
from .generic import BinaryIOMessageReader, BinaryIOMessageWriter

logger = logging.getLogger("can.io.mf4")

if TYPE_CHECKING:
    from asammdf import Signal, Source
    from asammdf.blocks.mdf_v4 import MDF4
    from asammdf.blocks.v4_blocks import ChannelGroup
    from numpy.typing import NDArray

try:
    import numpy as np

    STD_DTYPE = np.dtype(
        [
            ("CAN_DataFrame.BusChannel", "<u1"),
            ("CAN_DataFrame.ID", "<u4"),
            ("CAN_DataFrame.DLC", "<u1"),
            ("CAN_DataFrame.DataLength", "<u1"),
            ("CAN_DataFrame.DataBytes", "(64,)u1"),
            ("CAN_DataFrame.Dir", "<u1"),
            ("CAN_DataFrame.EDL", "<u1"),
            ("CAN_DataFrame.BRS", "<u1"),
            ("CAN_DataFrame.ESI", "<u1"),
            ("CAN_DataFrame.OriginalTime", "<f8"),
        ]
    )

    ERR_DTYPE = np.dtype(
        [
            ("CAN_ErrorFrame.BusChannel", "<u1"),
            ("CAN_ErrorFrame.ID", "<u4"),
            ("CAN_ErrorFrame.DLC", "<u1"),
            ("CAN_ErrorFrame.DataLength", "<u1"),
            ("CAN_ErrorFrame.DataBytes", "(64,)u1"),
            ("CAN_ErrorFrame.Dir", "<u1"),
            ("CAN_ErrorFrame.EDL", "<u1"),
            ("CAN_ErrorFrame.BRS", "<u1"),
            ("CAN_ErrorFrame.ESI", "<u1"),
            ("CAN_ErrorFrame.OriginalTime", "<f8"),
        ]
    )

    RTR_DTYPE = np.dtype(
        [
            ("CAN_RemoteFrame.BusChannel", "<u1"),
            ("CAN_RemoteFrame.ID", "<u4"),
            ("CAN_RemoteFrame.DLC", "<u1"),
            ("CAN_RemoteFrame.DataLength", "<u1"),
            ("CAN_RemoteFrame.Dir", "<u1"),
            ("CAN_RemoteFrame.OriginalTime", "<f8"),
        ]
    )
except ImportError:
    pass


def _import_asammdf(class_name: str) -> ModuleType:
    # Import when a reader/writer is created: importing can while asammdf is
    # initializing must not permanently disable MF4 support.
    try:
        return import_module("asammdf")
    except ModuleNotFoundError as exc:
        if exc.name != "asammdf":
            raise
        raise NotImplementedError(
            "The asammdf package was not found. Install python-can with "
            f"the optional dependency [mf4] to use the {class_name}."
        ) from exc


CAN_MSG_EXT = 0x80000000
CAN_ID_MASK = 0x1FFFFFFF


class MF4Writer(BinaryIOMessageWriter):
    """Logs CAN data to an ASAM Measurement Data File v4 (.mf4).

    MF4Writer does not support append mode.

    The start time of the file is the timestamp of the first message, so
    messages that were received before the writer was created do not get
    negative timestamps.

    The time stamps of each channel group (data, error and remote frames)
    must not decrease. If a message has a timestamp smaller than the one
    written for the previous message of its group, it gets assigned that
    timestamp. If the first message of a group is older than the start time
    of the file, it gets assigned the start time. The timestamp of every
    message is also stored unchanged in the ``OriginalTime`` member of the
    bus event, which :class:`MF4Reader` reads back. If a message has no
    timestamp, it gets assigned the timestamp that was written for the last
    message.
    It the first message does not have a timestamp, it is set to zero and
    the start time of the file is the time the writer was created.
    """

    def __init__(
        self,
        file: StringPathLike | BinaryIO,
        database: StringPathLike | None = None,
        compression_level: int = 2,
        channel: int = 1,
        **kwargs: Any,
    ) -> None:
        """
        :param file:
            A path-like object or as file-like object to write to.
            If this is a file-like object, is has to be opened in
            binary write mode, not text write mode.
        :param database:
            optional path to a DBC or ARXML file that contains message description.
        :param compression_level:
            compression option as integer (default 2)
            * 0 - no compression
            * 1 - deflate (slower, but produces smaller files)
            * 2 - transposition + deflate (slowest, but produces the smallest files)
        :param channel:
            default 1-based bus channel to log as when a message has no channel set
            (default 1)
        """
        asammdf = _import_asammdf("MF4Writer")
        source_information = import_module("asammdf.blocks.v4_blocks").SourceInformation

        if kwargs.get("append", False):
            raise ValueError(
                f"{self.__class__.__name__} is currently not equipped to "
                f"append messages to an existing file."
            )

        super().__init__(file, mode="w+b")
        self.channel = channel
        now = datetime.now(tz=UTC)
        self._mdf = cast("MDF4", asammdf.MDF(version="4.10"))
        self._mdf.header.start_time = now
        self.last_timestamp = self._start_time = now.timestamp()
        # Latest time stamp written to each channel group
        self._group_timestamps = [self._start_time] * 3
        self._first_message = True

        self._compression_level = compression_level

        if database:
            database = Path(database).resolve()
            if database.exists():
                data = database.read_bytes()
                attachment = data, database.name, md5(data).digest()
            else:
                attachment = None
        else:
            attachment = None

        acquisition_source = source_information(
            source_type=asammdf.Source.SOURCE_BUS, bus_type=asammdf.Source.BUS_TYPE_CAN
        )

        # standard frames group
        self._mdf.append(
            asammdf.Signal(
                name="CAN_DataFrame",
                samples=np.array([], dtype=STD_DTYPE),
                timestamps=np.array([], dtype="<f8"),
                attachment=attachment,
                source=acquisition_source,
            )
        )

        # error frames group
        self._mdf.append(
            asammdf.Signal(
                name="CAN_ErrorFrame",
                samples=np.array([], dtype=ERR_DTYPE),
                timestamps=np.array([], dtype="<f8"),
                attachment=attachment,
                source=acquisition_source,
            )
        )

        # remote frames group
        self._mdf.append(
            asammdf.Signal(
                name="CAN_RemoteFrame",
                samples=np.array([], dtype=RTR_DTYPE),
                timestamps=np.array([], dtype="<f8"),
                attachment=attachment,
                source=acquisition_source,
            )
        )

        # Set the unit on the channels, since asammdf before 8.8.0 ignores
        # units in dtype metadata. asammdf 9 keeps the members of a structure
        # in the composition of the structure channel.
        for group in self._mdf.groups:
            for ch in group.channels:
                for member in [ch, *(getattr(ch, "composition", None) or ())]:
                    if member.name.endswith(".OriginalTime"):
                        member.unit = "s"

        # Store IDE as a 1-bit channel on bit 31 of the little-endian 32-bit
        # ID (byte offset + 3, bit 7), so that IDE and ID cannot contradict
        # each other. asammdf cannot build overlapping channels from a dtype,
        # so add the channel to each group; the writer only extends and saves
        # the groups, so asammdf's lookup caches need no update.
        for group_index, group in enumerate(self._mdf.groups):
            # The frame structure is channel 1. asammdf 9 keeps its members in
            # its composition, earlier versions in the channels of the group.
            members = getattr(group.channels[1], "composition", None)
            ide = copy.deepcopy(
                next(
                    ch
                    for ch in (group.channels if members is None else members)
                    if ch.name.endswith(".ID")
                )
            )
            ide.name += "E"
            # asammdf 9 lists the name of the ID member as a display name
            ide.display_names = {}
            ide.byte_offset += 3
            ide.bit_offset = 7
            ide.bit_count = 1
            # Add IDE as the last member of the frame structure
            if members is not None:
                group.channels[1].composition = [*members, ide]
                continue
            group.channels.append(ide)
            group.signal_data.append(None)
            group.channel_dependencies[1].append((group_index, len(group.channels) - 1))
            group.channel_dependencies.append(None)

        self._std_buffer = np.zeros(1, dtype=STD_DTYPE)
        self._err_buffer = np.zeros(1, dtype=ERR_DTYPE)
        self._rtr_buffer = np.zeros(1, dtype=RTR_DTYPE)

    def file_size(self) -> int:
        """Return an estimate of the current file size in bytes."""
        # TODO: find solution without accessing private attributes of asammdf
        return cast(
            "int",
            self._mdf._tempfile.tell(),  # pylint: disable=protected-access,no-member
        )

    def stop(self) -> None:
        self._mdf.save(self.file, compression=self._compression_level)
        self._mdf.close()
        super().stop()

    def on_message_received(self, msg: Message) -> None:
        channel = channel2int(msg.channel)
        if channel is None:
            channel = self.channel
        else:
            # Many interfaces start channel numbering at 0 which is invalid
            channel += 1

        timestamp = msg.timestamp
        if self._first_message:
            self._first_message = False
            if timestamp is not None:
                # Start the file at the first message instead of the time the
                # writer was created
                start = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=timestamp)
                # The header holds whole microseconds. Round down, so the start
                # time is never later than the first message
                if start.timestamp() > timestamp:
                    start -= timedelta(microseconds=1)
                self._mdf.header.start_time = start
                self._start_time = start.timestamp()
                self._group_timestamps = [self._start_time] * 3

        if timestamp is None:
            timestamp = self.last_timestamp
        original_time = timestamp - self._start_time
        # The time stamps of a channel group must not decrease
        group = 2 if msg.is_remote_frame else 1 if msg.is_error_frame else 0
        self.last_timestamp = max(self._group_timestamps[group], timestamp)
        self._group_timestamps[group] = self.last_timestamp
        timestamp = self.last_timestamp - self._start_time

        # Bit 31 of the ID marks an extended ID
        can_id = msg.arbitration_id
        if msg.is_extended_id:
            can_id |= CAN_MSG_EXT

        if msg.is_remote_frame:
            self._rtr_buffer["CAN_RemoteFrame.BusChannel"] = channel

            self._rtr_buffer["CAN_RemoteFrame.ID"] = can_id
            self._rtr_buffer["CAN_RemoteFrame.Dir"] = 0 if msg.is_rx else 1
            self._rtr_buffer["CAN_RemoteFrame.DLC"] = msg.dlc
            self._rtr_buffer["CAN_RemoteFrame.OriginalTime"] = original_time

            sigs = [(np.array([timestamp]), None), (self._rtr_buffer, None)]
            self._mdf.extend(2, sigs)

        elif msg.is_error_frame:
            self._err_buffer["CAN_ErrorFrame.BusChannel"] = channel

            self._err_buffer["CAN_ErrorFrame.ID"] = can_id
            self._err_buffer["CAN_ErrorFrame.Dir"] = 0 if msg.is_rx else 1
            self._err_buffer["CAN_ErrorFrame.OriginalTime"] = original_time
            data = msg.data
            size = len(data)
            self._err_buffer["CAN_ErrorFrame.DataLength"] = size
            self._err_buffer["CAN_ErrorFrame.DataBytes"][0, :size] = data
            if msg.is_fd:
                self._err_buffer["CAN_ErrorFrame.DLC"] = len2dlc(msg.dlc)
                self._err_buffer["CAN_ErrorFrame.ESI"] = int(msg.error_state_indicator)
                self._err_buffer["CAN_ErrorFrame.BRS"] = int(msg.bitrate_switch)
                self._err_buffer["CAN_ErrorFrame.EDL"] = 1
            else:
                self._err_buffer["CAN_ErrorFrame.DLC"] = msg.dlc
                self._err_buffer["CAN_ErrorFrame.ESI"] = 0
                self._err_buffer["CAN_ErrorFrame.BRS"] = 0
                self._err_buffer["CAN_ErrorFrame.EDL"] = 0

            sigs = [(np.array([timestamp]), None), (self._err_buffer, None)]
            self._mdf.extend(1, sigs)

        else:
            self._std_buffer["CAN_DataFrame.BusChannel"] = channel

            self._std_buffer["CAN_DataFrame.ID"] = can_id
            self._std_buffer["CAN_DataFrame.Dir"] = 0 if msg.is_rx else 1
            self._std_buffer["CAN_DataFrame.OriginalTime"] = original_time
            data = msg.data
            size = len(data)
            self._std_buffer["CAN_DataFrame.DataLength"] = size
            self._std_buffer["CAN_DataFrame.DataBytes"][0, :size] = data
            if msg.is_fd:
                self._std_buffer["CAN_DataFrame.DLC"] = len2dlc(msg.dlc)
                self._std_buffer["CAN_DataFrame.ESI"] = int(msg.error_state_indicator)
                self._std_buffer["CAN_DataFrame.BRS"] = int(msg.bitrate_switch)
                self._std_buffer["CAN_DataFrame.EDL"] = 1
            else:
                self._std_buffer["CAN_DataFrame.DLC"] = msg.dlc
                self._std_buffer["CAN_DataFrame.ESI"] = 0
                self._std_buffer["CAN_DataFrame.BRS"] = 0
                self._std_buffer["CAN_DataFrame.EDL"] = 0

            sigs = [(np.array([timestamp]), None), (self._std_buffer, None)]
            self._mdf.extend(0, sigs)

        # reset buffer structure
        self._std_buffer = np.zeros(1, dtype=STD_DTYPE)
        self._err_buffer = np.zeros(1, dtype=ERR_DTYPE)
        self._rtr_buffer = np.zeros(1, dtype=RTR_DTYPE)


class FrameIterator(abc.ABC):
    """
    Iterator helper class for common handling among CAN DataFrames, ErrorFrames and RemoteFrames.
    """

    # Number of records to request for each asammdf call
    _chunk_size = 1000

    def __init__(
        self, mdf: "MDF4", group_index: int, start_timestamp: float, name: str
    ):
        self._mdf = mdf
        self._group_index = group_index
        self._start_timestamp = start_timestamp
        self._name = name

        # Extract names
        channel_group: ChannelGroup = self._mdf.groups[self._group_index]

        self._channel_names = []

        for channel in channel_group.channels:
            if str(channel.name).startswith(f"{self._name}."):
                self._channel_names.append(channel.name)

    def _get_data(self, current_offset: int) -> "Signal":
        # NOTE: asammdf suggests using select instead of get. Select seem to miss converting some
        #       channels which get does convert as expected.
        data_raw = self._mdf.get(
            self._name,
            self._group_index,
            record_offset=current_offset,
            record_count=self._chunk_size,
            raw=False,
        )

        return data_raw

    def _iter_chunks(
        self,
    ) -> Iterator[tuple["Signal", Callable[[str], "NDArray[Any]"]]]:
        for offset in range(
            0,
            self._mdf.groups[self._group_index].channel_group.cycles_nr,
            self._chunk_size,
        ):
            data = self._get_data(offset)
            # asammdf filters invalid records. The next chunk may still have data.
            if len(data):
                # Each field lookup creates a NumPy view. Reuse it for this chunk only.
                yield data, cache(data.__getitem__)

    def _get_times(self, data: "Signal") -> "NDArray[Any]":
        # Prefer the original time stamp from before time synchronization
        name = f"{self._name}.OriginalTime"
        if name in data.samples.dtype.names:
            return data[name]
        return data.timestamps

    @abc.abstractmethod
    def __iter__(self) -> Iterator[tuple[float, Message]]:
        """Yield the time stamp of the master channel and the message."""


class MF4Reader(BinaryIOMessageReader):
    """
    Iterator of CAN messages from a MF4 logging file.

    The MF4Reader only supports MF4 files with CAN bus logging.

    The reader skips invalid records and merges messages in the order of the
    master channel time stamps. If a bus event has an ``OriginalTime`` member,
    the timestamp of the message is taken from it instead of the master channel.
    """

    # NOTE: Readout based on the bus logging code from asammdf GUI

    class _CANDataFrameIterator(FrameIterator):

        def __init__(self, mdf: "MDF4", group_index: int, start_timestamp: float):
            super().__init__(mdf, group_index, start_timestamp, "CAN_DataFrame")

        def __iter__(self) -> Generator[tuple[float, Message], None, None]:
            for data, field in self._iter_chunks():
                names = data.samples.dtype.names
                times = self._get_times(data)

                for i in range(len(data)):
                    data_length = int(field("CAN_DataFrame.DataLength")[i])

                    kv: dict[str, Any] = {
                        "timestamp": float(times[i]) + self._start_timestamp,
                        "arbitration_id": int(field("CAN_DataFrame.ID")[i])
                        & 0x1FFFFFFF,
                        # A one-record slice also works with asammdf 9, which can
                        # return array members as records with a single field.
                        "data": field("CAN_DataFrame.DataBytes")[i : i + 1].tobytes()[
                            :data_length
                        ],
                    }

                    if "CAN_DataFrame.BusChannel" in names:
                        bus_channel = int(field("CAN_DataFrame.BusChannel")[i])
                        if bus_channel > 0:
                            kv["channel"] = bus_channel - 1
                    if "CAN_DataFrame.Dir" in names:
                        if field("CAN_DataFrame.Dir")[i].dtype.kind == "S":
                            kv["is_rx"] = field("CAN_DataFrame.Dir")[i] == b"Rx"
                        else:
                            kv["is_rx"] = int(field("CAN_DataFrame.Dir")[i]) == 0
                    if "CAN_DataFrame.IDE" in names:
                        kv["is_extended_id"] = bool(field("CAN_DataFrame.IDE")[i])
                    else:
                        kv["is_extended_id"] = bool(
                            int(field("CAN_DataFrame.ID")[i]) & CAN_MSG_EXT
                        )
                    if "CAN_DataFrame.EDL" in names:
                        kv["is_fd"] = bool(field("CAN_DataFrame.EDL")[i])
                    if "CAN_DataFrame.BRS" in names:
                        kv["bitrate_switch"] = bool(field("CAN_DataFrame.BRS")[i])
                    if "CAN_DataFrame.ESI" in names:
                        kv["error_state_indicator"] = bool(
                            field("CAN_DataFrame.ESI")[i]
                        )

                    yield float(data.timestamps[i]), Message(**kv)

    class _CANErrorFrameIterator(FrameIterator):

        def __init__(self, mdf: "MDF4", group_index: int, start_timestamp: float):
            super().__init__(mdf, group_index, start_timestamp, "CAN_ErrorFrame")

        def __iter__(self) -> Generator[tuple[float, Message], None, None]:
            for data, field in self._iter_chunks():
                names = data.samples.dtype.names
                times = self._get_times(data)

                for i in range(len(data)):
                    kv: dict[str, Any] = {
                        "timestamp": float(times[i]) + self._start_timestamp,
                        "is_error_frame": True,
                    }

                    if "CAN_ErrorFrame.BusChannel" in names:
                        bus_channel = int(field("CAN_ErrorFrame.BusChannel")[i])
                        if bus_channel > 0:
                            kv["channel"] = bus_channel - 1
                    if "CAN_ErrorFrame.Dir" in names:
                        if field("CAN_ErrorFrame.Dir")[i].dtype.kind == "S":
                            kv["is_rx"] = field("CAN_ErrorFrame.Dir")[i] == b"Rx"
                        else:
                            kv["is_rx"] = int(field("CAN_ErrorFrame.Dir")[i]) == 0
                    if "CAN_ErrorFrame.ID" in names:
                        kv["arbitration_id"] = (
                            int(field("CAN_ErrorFrame.ID")[i]) & 0x1FFFFFFF
                        )
                    if "CAN_ErrorFrame.IDE" in names:
                        kv["is_extended_id"] = bool(field("CAN_ErrorFrame.IDE")[i])
                    elif "CAN_ErrorFrame.ID" in names:
                        kv["is_extended_id"] = bool(
                            int(field("CAN_ErrorFrame.ID")[i]) & CAN_MSG_EXT
                        )
                    if "CAN_ErrorFrame.EDL" in names:
                        kv["is_fd"] = bool(field("CAN_ErrorFrame.EDL")[i])
                    if "CAN_ErrorFrame.BRS" in names:
                        kv["bitrate_switch"] = bool(field("CAN_ErrorFrame.BRS")[i])
                    if "CAN_ErrorFrame.ESI" in names:
                        kv["error_state_indicator"] = bool(
                            field("CAN_ErrorFrame.ESI")[i]
                        )
                    if "CAN_ErrorFrame.RTR" in names:
                        kv["is_remote_frame"] = bool(field("CAN_ErrorFrame.RTR")[i])
                    if (
                        "CAN_ErrorFrame.DataLength" in names
                        and "CAN_ErrorFrame.DataBytes" in names
                    ):
                        data_length = int(field("CAN_ErrorFrame.DataLength")[i])
                        # A one-record slice preserves packed scalar byte order.
                        kv["data"] = field("CAN_ErrorFrame.DataBytes")[
                            i : i + 1
                        ].tobytes()[:data_length]

                    yield float(data.timestamps[i]), Message(**kv)

    class _CANRemoteFrameIterator(FrameIterator):

        def __init__(self, mdf: "MDF4", group_index: int, start_timestamp: float):
            super().__init__(mdf, group_index, start_timestamp, "CAN_RemoteFrame")

        def __iter__(self) -> Generator[tuple[float, Message], None, None]:
            for data, field in self._iter_chunks():
                names = data.samples.dtype.names
                times = self._get_times(data)

                for i in range(len(data)):
                    kv: dict[str, Any] = {
                        "timestamp": float(times[i]) + self._start_timestamp,
                        "arbitration_id": int(field("CAN_RemoteFrame.ID")[i])
                        & 0x1FFFFFFF,
                        "dlc": int(field("CAN_RemoteFrame.DLC")[i]),
                        "is_remote_frame": True,
                    }

                    if "CAN_RemoteFrame.BusChannel" in names:
                        bus_channel = int(field("CAN_RemoteFrame.BusChannel")[i])
                        if bus_channel > 0:
                            kv["channel"] = bus_channel - 1
                    if "CAN_RemoteFrame.Dir" in names:
                        if field("CAN_RemoteFrame.Dir")[i].dtype.kind == "S":
                            kv["is_rx"] = field("CAN_RemoteFrame.Dir")[i] == b"Rx"
                        else:
                            kv["is_rx"] = int(field("CAN_RemoteFrame.Dir")[i]) == 0
                    if "CAN_RemoteFrame.IDE" in names:
                        kv["is_extended_id"] = bool(field("CAN_RemoteFrame.IDE")[i])
                    else:
                        kv["is_extended_id"] = bool(
                            int(field("CAN_RemoteFrame.ID")[i]) & CAN_MSG_EXT
                        )

                    yield float(data.timestamps[i]), Message(**kv)

    def __init__(
        self,
        file: StringPathLike | BinaryIO,
        **kwargs: Any,
    ) -> None:
        """
        :param file: a path-like object or as file-like object to read from
                        If this is a file-like object, is has to be opened in
                        binary read mode, not text read mode.
        """
        asammdf = _import_asammdf("MF4Reader")

        super().__init__(file, mode="rb")

        self._mdf: MDF4
        if isinstance(file, BufferedIOBase):
            self._mdf = cast("MDF4", asammdf.MDF(BytesIO(file.read())))
        else:
            self._mdf = cast("MDF4", asammdf.MDF(file))

        self._start_timestamp = self._mdf.header.start_time.timestamp()

    def __iter__(self) -> Iterator[Message]:
        # To handle messages split over multiple channel groups, create a single iterator per
        # channel group and merge these iterators into a single iterator using heapq.
        asammdf = _import_asammdf("MF4Reader")
        bus_event = import_module("asammdf.blocks.v4_constants").FLAG_CG_BUS_EVENT
        iterators: list[FrameIterator] = []
        for group_index, group in enumerate(self._mdf.groups):
            channel_group: ChannelGroup = group.channel_group

            if not channel_group.flags & bus_event:
                # Not a bus event, skip
                continue

            if channel_group.cycles_nr == 0:
                # No data, skip
                continue

            acquisition_source: Source | None = channel_group.acq_source

            if acquisition_source is None:
                # No source information, skip
                continue
            if not acquisition_source.source_type & asammdf.Source.SOURCE_BUS:
                # Not a bus type (likely already covered by the channel group flag), skip
                continue

            channel_names = [channel.name for channel in group.channels]

            if acquisition_source.bus_type == asammdf.Source.BUS_TYPE_CAN:
                if "CAN_DataFrame" in channel_names:
                    iterators.append(
                        self._CANDataFrameIterator(
                            self._mdf, group_index, self._start_timestamp
                        )
                    )
                elif "CAN_ErrorFrame" in channel_names:
                    iterators.append(
                        self._CANErrorFrameIterator(
                            self._mdf, group_index, self._start_timestamp
                        )
                    )
                elif "CAN_RemoteFrame" in channel_names:
                    iterators.append(
                        self._CANRemoteFrameIterator(
                            self._mdf, group_index, self._start_timestamp
                        )
                    )
            else:
                # Unknown bus type, skip
                continue

        # Create merged iterator over all the groups, using the time stamps of the
        # master channels as comparison key
        return (msg for _, msg in heapq.merge(*iterators, key=lambda x: x[0]))

    def stop(self) -> None:
        self._mdf.close()
        self._mdf = None
        super().stop()
