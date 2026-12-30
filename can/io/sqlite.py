"""
Implements an SQL database writer and reader for storing CAN messages.

.. note:: The database schema is given in the documentation of the loggers.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Generator, Iterator
from typing import Any, TypeAlias

from can.listener import BufferedReader
from can.message import Message

from ..typechecking import StringPathLike
from .generic import MessageReader, MessageWriter

log = logging.getLogger("can.io.sqlite")

_MessageTuple: TypeAlias = (
    "tuple[float, int, bool, bool, bool, int, memoryview[int], "
    "bool, bool, bool, bool, int | str | None]"
)

# Columns that follow the original seven. They are missing in tables that
# were created before python-can stored these fields.
_ADDED_COLUMNS = (
    "fd INTEGER",
    "bitrate_switch INTEGER",
    "error_state INTEGER",
    "rx INTEGER",
    "channel",  # no type, so that numbers and names are kept as they are
)


class SqliteReader(MessageReader):
    """
    Reads recorded CAN messages from a simple SQL database.

    This class can be iterated over or used to fetch all messages in the
    database with :meth:`~SqliteReader.read_all`.

    Calling :func:`len` on this object might not run in constant time.

    :attr str table_name: the name of the database table used for storing the messages

    .. note:: The database schema is given in the documentation of the loggers.
    """

    def __init__(
        self,
        file: StringPathLike,
        table_name: str = "messages",
        **kwargs: Any,
    ) -> None:
        """
        :param file: a `str`  path like object that points
                     to the database file to use
        :param str table_name: the name of the table to look for the messages

        .. warning:: In contrary to all other readers/writers the Sqlite handlers
                     do not accept file-like objects as the `file` parameter.
                     It also runs in ``append=True`` mode all the time.
        """
        self._conn = sqlite3.connect(file)
        self._cursor = self._conn.cursor()
        self.table_name = table_name

    def __iter__(self) -> Generator[Message, None, None]:
        for frame_data in self._cursor.execute(f"SELECT * FROM {self.table_name}"):
            yield SqliteReader._assemble_message(frame_data)

    @staticmethod
    def _assemble_message(frame_data: tuple[Any, ...]) -> Message:
        timestamp, can_id, is_extended, is_remote, is_error, dlc, data = frame_data[:7]
        # rows written before these columns existed have no values for them
        added = (*frame_data[7:], *(None for _ in _ADDED_COLUMNS))
        is_fd, bitrate_switch, error_state_indicator, is_rx, channel = added[:5]
        if is_fd is None:
            # only a CAN FD frame can hold more than 8 bytes
            is_fd = data is not None and len(data) > 8
        return Message(
            timestamp=timestamp,
            is_remote_frame=bool(is_remote),
            is_extended_id=bool(is_extended),
            is_error_frame=bool(is_error),
            arbitration_id=can_id,
            dlc=dlc,
            data=data,
            is_fd=bool(is_fd),
            bitrate_switch=bool(bitrate_switch),
            error_state_indicator=bool(error_state_indicator),
            is_rx=is_rx is None or bool(is_rx),
            channel=channel,
        )

    def __len__(self) -> int:
        # this might not run in constant time
        result = self._cursor.execute(f"SELECT COUNT(*) FROM {self.table_name}")
        return int(result.fetchone()[0])

    def read_all(self) -> Iterator[Message]:
        """Fetches all messages in the database.

        :rtype: Generator[can.Message]
        """
        result = self._cursor.execute(f"SELECT * FROM {self.table_name}").fetchall()
        return (SqliteReader._assemble_message(frame) for frame in result)

    def stop(self) -> None:
        """Closes the connection to the database."""
        self._conn.close()


class SqliteWriter(MessageWriter, BufferedReader):
    """Logs received CAN data to a simple SQL database.

    The sqlite database may already exist, otherwise it will
    be created when the first message arrives.

    Messages are internally buffered and written to the SQL file in a background
    thread. Ensures that all messages that are added before calling :meth:`~can.SqliteWriter.stop()`
    are actually written to the database after that call returns. Thus, calling
    :meth:`~can.SqliteWriter.stop()` may take a while.

    :attr str table_name: the name of the database table used for storing the messages
    :attr int num_frames: the number of frames actually written to the database, this
                          excludes messages that are still buffered
    :attr float last_write: the last time a message war actually written to the database,
                            as given by ``time.time()``

    .. note::

        When the listener's :meth:`~SqliteWriter.stop` method is called the
        thread writing to the database will continue to receive and internally
        buffer messages if they continue to arrive before the
        :attr:`~SqliteWriter.GET_MESSAGE_TIMEOUT`.

        If the :attr:`~SqliteWriter.GET_MESSAGE_TIMEOUT` expires before a message
        is received, the internal buffer is written out to the database file.

        However if the bus is still saturated with messages, the Listener
        will continue receiving until the :attr:`~can.SqliteWriter.MAX_TIME_BETWEEN_WRITES`
        timeout is reached or more than
        :attr:`~can.SqliteWriter.MAX_BUFFER_SIZE_BEFORE_WRITES` messages are buffered.

    .. note:: The database schema is given in the documentation of the loggers.

    """

    GET_MESSAGE_TIMEOUT = 0.25
    """Number of seconds to wait for messages from internal queue"""

    MAX_TIME_BETWEEN_WRITES = 5.0
    """Maximum number of seconds to wait between writes to the database"""

    MAX_BUFFER_SIZE_BEFORE_WRITES = 500
    """Maximum number of messages to buffer before writing to the database"""

    def __init__(
        self,
        file: StringPathLike,
        table_name: str = "messages",
        **kwargs: Any,
    ) -> None:
        """
        :param file: a `str` or path like object that points
                     to the database file to use
        :param str table_name: the name of the table to store messages in

        .. warning:: In contrary to all other readers/writers the Sqlite handlers
                     do not accept file-like objects as the `file` parameter.
        """
        if kwargs.get("append", False):
            raise ValueError(
                f"The append argument should not be used in "
                f"conjunction with the {self.__class__.__name__}."
            )
        BufferedReader.__init__(self)
        self.table_name = table_name
        self._db_filename = file
        self._stop_running_event = threading.Event()
        self._writer_thread = threading.Thread(target=self._db_writer_thread)
        self._writer_thread.start()
        self.num_frames = 0
        self.last_write = time.time()
        placeholders = ", ".join("?" * (7 + len(_ADDED_COLUMNS)))
        self._insert_template = f"INSERT INTO {self.table_name} VALUES ({placeholders})"

    @staticmethod
    def _create_db(file: StringPathLike, table_name: str) -> sqlite3.Connection:
        """Creates a new databae or opens a connection to an existing one.

        .. note::
            You can't share sqlite3 connections between threads (by default)
            hence we setup the db here. It has the upside of running async.
        """
        log.debug("Creating sqlite database")
        conn = sqlite3.connect(file)

        # create table structure
        conn.cursor().execute(f"""CREATE TABLE IF NOT EXISTS {table_name}
            (
              ts REAL,
              arbitration_id INTEGER,
              extended INTEGER,
              remote INTEGER,
              error INTEGER,
              dlc INTEGER,
              data BLOB,
              {", ".join(_ADDED_COLUMNS)}
            )""")
        conn.commit()

        # extend a table that was created by an older version
        if SqliteWriter._missing_columns(conn, table_name):
            # look again once no other writer can change the table
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                for column in SqliteWriter._missing_columns(conn, table_name):
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column}")

        return conn

    @staticmethod
    def _channel_value(channel: Any) -> int | str | None:
        """Return the channel, as text if SQLite can't store its type."""
        if channel is None or isinstance(channel, str):
            return channel
        # SQLite integers have 64 bits
        if isinstance(channel, int) and channel.bit_length() < 64:
            return channel
        return str(channel)

    @staticmethod
    def _missing_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
        """Return the definitions of the columns that the table still lacks."""
        cursor = conn.execute(f"SELECT * FROM {table_name} LIMIT 0")
        existing = {column[0] for column in cursor.description}
        return [
            column for column in _ADDED_COLUMNS if column.split()[0] not in existing
        ]

    def _db_writer_thread(self) -> None:
        conn = SqliteWriter._create_db(self._db_filename, self.table_name)

        try:
            while True:
                messages: list[_MessageTuple] = []  # reset buffer

                msg = self.get_message(self.GET_MESSAGE_TIMEOUT)
                while msg is not None:
                    # log.debug("SqliteWriter: buffering message")

                    messages.append(
                        (
                            msg.timestamp,
                            msg.arbitration_id,
                            msg.is_extended_id,
                            msg.is_remote_frame,
                            msg.is_error_frame,
                            msg.dlc,
                            memoryview(msg.data),
                            msg.is_fd,
                            msg.bitrate_switch,
                            msg.error_state_indicator,
                            msg.is_rx,
                            SqliteWriter._channel_value(msg.channel),
                        )
                    )

                    if (
                        time.time() - self.last_write > self.MAX_TIME_BETWEEN_WRITES
                        or len(messages) > self.MAX_BUFFER_SIZE_BEFORE_WRITES
                    ):
                        break

                    # just go on
                    msg = self.get_message(self.GET_MESSAGE_TIMEOUT)

                count = len(messages)
                if count > 0:
                    with conn:
                        # log.debug("Writing %d frames to db", count)
                        conn.executemany(self._insert_template, messages)
                        conn.commit()  # make the changes visible to the entire database
                    self.num_frames += count
                    self.last_write = time.time()

                # check if we are still supposed to run and go back up if yes,
                # the queue may still hold messages if the buffer was full
                if self._stop_running_event.is_set() and self.buffer.empty():
                    break

        finally:
            conn.close()
            log.info("Stopped sqlite writer after writing %d messages", self.num_frames)

    def stop(self) -> None:
        """Stops the reader an writes all remaining messages to the database. Thus, this
        might take a while and block.
        """
        BufferedReader.stop(self)
        self._stop_running_event.set()
        self._writer_thread.join()
