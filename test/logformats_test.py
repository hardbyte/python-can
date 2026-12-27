#!/usr/bin/env python

"""
This test module test the separate reader/writer combinations of the can.io.*
modules by writing some messages to a temporary file and reading it again.
Then it checks if the messages that were read are same ones as the
ones that were written. It also checks that the order of the messages
is correct. The types of messages that are tested differs between the
different writer/reader pairs - e.g., some don't handle error frames and
comments.

TODO: correctly set preserves_channel and adds_default_channel
"""

import locale
import logging
import os
import subprocess
import sys
import textwrap
import tempfile
import time
import unittest
from abc import ABCMeta, abstractmethod
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from io import BytesIO, StringIO
from itertools import product, zip_longest
from pathlib import Path
from unittest.mock import patch

from parameterized import parameterized

import can.io
from can.io import blf, mf4

from .data.example_data import (
    TEST_COMMENTS,
    TEST_MESSAGES_BASE,
    TEST_MESSAGES_CAN_FD,
    TEST_MESSAGES_ERROR_FRAMES,
    TEST_MESSAGES_REMOTE_FRAMES,
    sort_messages,
)
from .message_helper import ComparingMessagesTestCase

logging.basicConfig(level=logging.DEBUG)

try:
    import asammdf
except ModuleNotFoundError:
    asammdf = None


@contextmanager
def override_locale(category: int, locale_str: str) -> None:
    prev_locale = locale.getlocale(category)
    locale.setlocale(category, locale_str)
    yield
    locale.setlocale(category, prev_locale)


class ReaderWriterExtensionTest(unittest.TestCase):
    def _get_suffix_case_variants(self, suffix):
        return [
            suffix.upper(),
            suffix.lower(),
            f"can.msg.ext{suffix}",
            "".join([c.upper() if i % 2 else c for i, c in enumerate(suffix)]),
        ]

    def _test_extension(self, suffix):
        WriterType = can.io.MESSAGE_WRITERS.get(suffix)
        ReaderType = can.io.MESSAGE_READERS.get(suffix)
        for suffix_variant in self._get_suffix_case_variants(suffix):
            tmp_file = tempfile.NamedTemporaryFile(suffix=suffix_variant, delete=False)
            tmp_file.close()
            try:
                if WriterType:
                    with can.Logger(tmp_file.name) as logger:
                        assert type(logger) == WriterType
                if ReaderType:
                    with can.LogReader(tmp_file.name) as player:
                        assert type(player) == ReaderType
            finally:
                os.remove(tmp_file.name)

    @parameterized.expand([(can.Logger,), (can.LogReader,)])
    def test_repeated_handlers_do_not_rescan_plugins(self, factory):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "record.asc"
            filename.touch()
            with factory(filename):
                pass
            with patch("can._entry_points.entry_points") as discover:
                for _ in range(3):
                    with factory(filename):
                        pass
                discover.assert_not_called()

    def test_extension_matching_asc(self):
        self._test_extension(".asc")

    def test_extension_matching_blf(self):
        self._test_extension(".blf")

    def test_extension_matching_csv(self):
        self._test_extension(".csv")

    def test_extension_matching_db(self):
        self._test_extension(".db")

    def test_extension_matching_log(self):
        self._test_extension(".log")

    def test_extension_matching_txt(self):
        self._test_extension(".txt")

    def test_extension_matching_mf4(self):
        try:
            self._test_extension(".mf4")
        except NotImplementedError:
            if asammdf is not None:
                raise

    def test_gzip_multi_dot_filename(self):
        msg = can.Message(timestamp=1_700_000_000.5, arbitration_id=0x123, data=b"\x01")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "2026.12.10.drive.asc.gz"
            with can.Logger(path) as writer:
                writer.on_message_received(msg)
            with can.LogReader(path) as reader:
                (actual,) = list(reader)
            self.assertEqual(actual.data, msg.data)
            with self.assertRaisesRegex(ValueError, r'"\.db\.gz"'):
                can.LogReader(Path(directory) / "2026.12.10.capture.db.gz")

    def test_logreader_gzip_forwards_kwargs(self):
        msg = can.Message(timestamp=1_700_000_000.5, arbitration_id=0x123, data=b"\x01")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.asc.gz"
            with can.Logger(path) as writer:
                writer.on_message_received(msg)
            with can.LogReader(path, relative_timestamp=False) as reader:
                (actual,) = list(reader)
            self.assertAlmostEqual(actual.timestamp, msg.timestamp, delta=0.001)


class ReaderWriterTest(unittest.TestCase, ComparingMessagesTestCase, metaclass=ABCMeta):
    """Tests a pair of writer and reader by writing all data first and
    then reading all data and checking if they could be reconstructed
    correctly. Optionally writes some comments as well.

    .. note::
        This class is prevented from being executed as a test
        case itself by a *del* statement in at the end of the file.
        (Source: `*Wojciech B.* on StackOverlfow <https://stackoverflow.com/a/22836015/3753684>`_)
    """

    def __init__(self, *args, **kwargs):
        unittest.TestCase.__init__(self, *args, **kwargs)
        self._setup_instance()

    @abstractmethod
    def _setup_instance(self):
        """Hook for subclasses."""
        raise NotImplementedError()

    def _setup_instance_helper(
        self,
        writer_constructor,
        reader_constructor,
        binary_file=False,
        check_remote_frames=True,
        check_error_frames=True,
        check_fd=True,
        check_comments=False,
        test_append=False,
        allowed_timestamp_delta=0.0,
        preserves_channel=True,
        adds_default_channel=None,
        assert_file_closed=True,
    ):
        """
        :param Callable writer_constructor: the constructor of the writer class
        :param Callable reader_constructor: the constructor of the reader class
        :param bool binary_file: if True, opens files in binary and not in text mode

        :param bool check_remote_frames: if True, also tests remote frames
        :param bool check_error_frames: if True, also tests error frames
        :param bool check_fd: if True, also tests CAN FD frames
        :param bool check_comments: if True, also inserts comments at some
                                    locations and checks if they are contained anywhere literally
                                    in the resulting file. The locations as selected randomly
                                    but deterministically, which makes the test reproducible.
        :param bool test_append: tests the writer in append mode as well

        :param float or int or None allowed_timestamp_delta: directly passed to :meth:`can.Message.equals`
        :param bool preserves_channel: if True, checks that the channel attribute is preserved
        :param any adds_default_channel: sets this as the channel when not other channel was given
                                         ignored, if *preserves_channel* is True
        """
        # get all test messages
        self.original_messages = list(TEST_MESSAGES_BASE)
        if check_remote_frames:
            self.original_messages += TEST_MESSAGES_REMOTE_FRAMES
        if check_error_frames:
            self.original_messages += TEST_MESSAGES_ERROR_FRAMES
        if check_fd:
            self.original_messages += TEST_MESSAGES_CAN_FD

        # sort them so that for example ASCWriter does not "fix" any messages with timestamp 0.0
        self.original_messages = sort_messages(self.original_messages)

        if check_comments:
            # we check this because of the lack of a common base class
            # we filter for not starts with '__' so we do not get all the builtin
            # methods when logging to the console
            attrs = [
                attr for attr in dir(writer_constructor) if not attr.startswith("__")
            ]
            assert (
                "log_event" in attrs
            ), f"cannot check comments with this writer: {writer_constructor}"

        # get all test comments
        self.original_comments = TEST_COMMENTS if check_comments else ()

        self.writer_constructor = writer_constructor
        self.reader_constructor = reader_constructor
        self.binary_file = binary_file
        self.test_append_enabled = test_append
        self.assert_file_closed = assert_file_closed

        ComparingMessagesTestCase.__init__(
            self,
            allowed_timestamp_delta=allowed_timestamp_delta,
            preserves_channel=preserves_channel,
        )
        # adds_default_channel=adds_default_channel # TODO inlcude in tests

    def setUp(self):
        with tempfile.NamedTemporaryFile("w+", delete=False) as test_file:
            self.test_file_name = test_file.name

    def tearDown(self):
        os.remove(self.test_file_name)
        del self.test_file_name

    def test_path_like_explicit_stop(self):
        """testing with path-like and explicit stop() call"""

        # create writer
        print("writing all messages/comments")
        writer = self.writer_constructor(self.test_file_name)
        self._write_all(writer)
        self._ensure_fsync(writer)
        writer.stop()
        if self.assert_file_closed:
            self.assertTrue(writer.file.closed)

        print("reading all messages")
        reader = self.reader_constructor(self.test_file_name)
        read_messages = list(reader)
        # redundant, but this checks if stop() can be called multiple times
        reader.stop()
        if self.assert_file_closed:
            self.assertTrue(writer.file.closed)

        # check if at least the number of messages matches
        # could use assertCountEqual in later versions of Python and in the other methods
        self.assertEqual(
            len(read_messages),
            len(self.original_messages),
            "the number of written messages does not match the number of read messages",
        )

        self.assertMessagesEqual(self.original_messages, read_messages)
        self.assertIncludesComments(self.test_file_name)

    def test_path_like_context_manager(self):
        """testing with path-like object and context manager"""

        # create writer
        print("writing all messages/comments")
        with self.writer_constructor(self.test_file_name) as writer:
            self._write_all(writer)
            self._ensure_fsync(writer)
            w = writer
        if self.assert_file_closed:
            self.assertTrue(w.file.closed)

        # read all written messages
        print("reading all messages")
        with self.reader_constructor(self.test_file_name) as reader:
            read_messages = list(reader)
            r = reader
        if self.assert_file_closed:
            self.assertTrue(r.file.closed)

        # check if at least the number of messages matches;
        self.assertEqual(
            len(read_messages),
            len(self.original_messages),
            "the number of written messages does not match the number of read messages",
        )

        self.assertMessagesEqual(self.original_messages, read_messages)
        self.assertIncludesComments(self.test_file_name)

    def test_file_like_explicit_stop(self):
        """testing with file-like object and explicit stop() call"""

        # create writer
        print("writing all messages/comments")
        my_file = open(self.test_file_name, "wb" if self.binary_file else "w")
        writer = self.writer_constructor(my_file)
        self._write_all(writer)
        self._ensure_fsync(writer)
        writer.stop()
        if self.assert_file_closed:
            self.assertTrue(my_file.closed)

        print("reading all messages")
        my_file = open(self.test_file_name, "rb" if self.binary_file else "r")
        reader = self.reader_constructor(my_file)
        read_messages = list(reader)
        # redundant, but this checks if stop() can be called multiple times
        reader.stop()
        if self.assert_file_closed:
            self.assertTrue(my_file.closed)

        # check if at least the number of messages matches
        # could use assertCountEqual in later versions of Python and in the other methods
        self.assertEqual(
            len(read_messages),
            len(self.original_messages),
            "the number of written messages does not match the number of read messages",
        )

        self.assertMessagesEqual(self.original_messages, read_messages)
        self.assertIncludesComments(self.test_file_name)

    def test_file_like_context_manager(self):
        """testing with file-like object and context manager"""

        # create writer
        print("writing all messages/comments")
        my_file = open(self.test_file_name, "wb" if self.binary_file else "w")
        with self.writer_constructor(my_file) as writer:
            self._write_all(writer)
            self._ensure_fsync(writer)
            w = writer
        if self.assert_file_closed:
            self.assertTrue(my_file.closed)

        # read all written messages
        print("reading all messages")
        my_file = open(self.test_file_name, "rb" if self.binary_file else "r")
        with self.reader_constructor(my_file) as reader:
            read_messages = list(reader)
            r = reader
        if self.assert_file_closed:
            self.assertTrue(my_file.closed)

        # check if at least the number of messages matches;
        self.assertEqual(
            len(read_messages),
            len(self.original_messages),
            "the number of written messages does not match the number of read messages",
        )

        self.assertMessagesEqual(self.original_messages, read_messages)
        self.assertIncludesComments(self.test_file_name)

    def test_append_mode(self):
        """
        testing append mode with context manager and path-like object
        """
        if not self.test_append_enabled:
            raise unittest.SkipTest("do not test append mode")

        count = len(self.original_messages)
        first_part = self.original_messages[: count // 2]
        second_part = self.original_messages[count // 2 :]

        # write first half
        with self.writer_constructor(self.test_file_name) as writer:
            for message in first_part:
                writer(message)
            self._ensure_fsync(writer)

        # use append mode for second half
        try:
            writer = self.writer_constructor(self.test_file_name, append=True)
        except ValueError as e:
            # maybe "append" is not a formal parameter (this is the case for SqliteWriter)
            try:
                writer = self.writer_constructor(self.test_file_name)
            except TypeError:
                # if it is still a problem, raise the initial error
                raise e
        with writer:
            for message in second_part:
                writer(message)
            self._ensure_fsync(writer)
        with self.reader_constructor(self.test_file_name) as reader:
            read_messages = list(reader)

        self.assertMessagesEqual(self.original_messages, read_messages)

    def _write_all(self, writer):
        """Writes messages and insert comments here and there."""
        # Note: we make no assumptions about the length of original_messages and original_comments
        for msg, comment in zip_longest(
            self.original_messages, self.original_comments, fillvalue=None
        ):
            # msg and comment might be None
            if comment is not None:
                print("writing comment: ", comment)
                writer.log_event(comment)  # we already know that this method exists
            if msg is not None:
                print("writing message: ", msg)
                writer(msg)

    def _ensure_fsync(self, io_handler):
        if hasattr(io_handler, "file") and hasattr(io_handler.file, "fileno"):
            io_handler.file.flush()
            os.fsync(io_handler.file.fileno())

    def assertIncludesComments(self, filename):
        """
        Ensures that all comments are literally contained in the given file.

        :param filename: the path-like object to use
        """
        if self.original_comments:
            # read the entire outout file
            with open(filename, "rb" if self.binary_file else "r") as file:
                output_contents = file.read()
            # check each, if they can be found in there literally
            for comment in self.original_comments:
                self.assertIn(comment, output_contents)


class TestAscFileFormat(ReaderWriterTest):
    """Tests can.ASCWriter and can.ASCReader"""

    FORMAT_START_OF_FILE_DATE = "%a %b %d %I:%M:%S.%f %p %Y"

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.ASCWriter,
            can.ASCReader,
            check_fd=True,
            check_comments=True,
            preserves_channel=False,
            adds_default_channel=0,
        )

    def _get_logfile_location(self, filename: str) -> Path:
        my_dir = Path(__file__).parent
        return my_dir / "data" / filename

    def _read_log_file(self, filename, **kwargs):
        logfile = self._get_logfile_location(filename)
        with can.ASCReader(logfile, **kwargs) as reader:
            return list(reader)

    def test_read_absolute_time(self):
        time_from_file = "Sat Sep 30 10:06:13.191 PM 2017"
        start_time = datetime.strptime(
            time_from_file, self.FORMAT_START_OF_FILE_DATE
        ).timestamp()

        expected_messages = [
            can.Message(
                timestamp=2.5010 + start_time,
                arbitration_id=0xC8,
                is_extended_id=False,
                is_rx=False,
                channel=1,
                dlc=8,
                data=[9, 8, 7, 6, 5, 4, 3, 2],
            ),
            can.Message(
                timestamp=17.876708 + start_time,
                arbitration_id=0x6F9,
                is_extended_id=False,
                channel=0,
                dlc=0x8,
                data=[5, 0xC, 0, 0, 0, 0, 0, 0],
            ),
        ]
        actual = self._read_log_file("test_CanMessage.asc", relative_timestamp=False)
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_can_message(self):
        expected_messages = [
            can.Message(
                timestamp=2.5010,
                arbitration_id=0xC8,
                is_extended_id=False,
                is_rx=False,
                channel=1,
                dlc=8,
                data=[9, 8, 7, 6, 5, 4, 3, 2],
            ),
            can.Message(
                timestamp=17.876708,
                arbitration_id=0x6F9,
                is_extended_id=False,
                channel=0,
                dlc=0x8,
                data=[5, 0xC, 0, 0, 0, 0, 0, 0],
            ),
        ]
        actual = self._read_log_file("test_CanMessage.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_can_remote_message(self):
        expected_messages = [
            can.Message(
                timestamp=2.510001,
                arbitration_id=0x100,
                is_extended_id=False,
                channel=1,
                is_remote_frame=True,
            ),
            can.Message(
                timestamp=2.520002,
                arbitration_id=0x200,
                is_extended_id=False,
                is_rx=False,
                channel=2,
                is_remote_frame=True,
            ),
            can.Message(
                timestamp=2.584921,
                arbitration_id=0x300,
                is_extended_id=False,
                channel=3,
                dlc=8,
                is_remote_frame=True,
            ),
        ]
        actual = self._read_log_file("test_CanRemoteMessage.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_classic_remote_message_in_canfd_record(self):
        expected_messages = [
            can.Message(
                timestamp=30.300981,
                arbitration_id=0x50005,
                channel=2,
                dlc=5,
                is_rx=False,
                is_remote_frame=True,
            )
        ]
        actual = self._read_log_file("test_CanFdRemoteMessage.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_roundtrip_empty_can_fd_data(self):
        msg = can.Message(is_fd=True, bitrate_switch=True, channel=0, check=True)
        with can.ASCWriter(self.test_file_name) as writer:
            writer.on_message_received(msg)
        with can.ASCReader(self.test_file_name) as reader:
            (actual,) = reader
        self.assertTrue(msg.equals(actual, timestamp_delta=None))

    def test_read_canoe_7_can_fd_layout(self):
        stream = StringIO(
            "date Mon Oct 12 06:42:09 PM 2026\n"
            "base hex timestamps absolute\n"
            "// version 7.0.0\n"
            "0.000000 CANFD 1 1d3 Rx 1 0 d 8 8 "
            "78 88 00 00 00 00 0c e6\n"
            "0.001000 CANFD 1 1e3 Rx 1 0 d 13 32 " + " ".join(["00"] * 32) + "\n"
            "0.002000 CANFD 1 100 Tx 1 0 r f Length = 1704000\n"
            "0.003000 CANFD 1 TxRq 1 0 0 1 1 01\n"
        )
        with can.ASCReader(stream) as reader:
            data, large, remote, txrq = reader

        self.assertTrue(data.is_fd)
        self.assertEqual(data.arbitration_id, 0x1D3)
        self.assertEqual(data.channel, 0)
        self.assertTrue(data.is_rx)
        self.assertTrue(data.bitrate_switch)
        self.assertEqual(data.dlc, 8)
        self.assertEqual(data.data, b"\x78\x88\x00\x00\x00\x00\x0c\xe6")

        self.assertTrue(large.is_fd)
        self.assertEqual(large.arbitration_id, 0x1E3)
        self.assertEqual(large.dlc, 32)
        self.assertEqual(len(large.data), 32)

        self.assertFalse(remote.is_fd)
        self.assertFalse(remote.bitrate_switch)
        self.assertTrue(remote.is_remote_frame)
        self.assertEqual(remote.arbitration_id, 0x100)
        self.assertFalse(remote.is_rx)
        self.assertEqual(remote.dlc, 8)
        self.assertEqual(remote.data, b"")

        self.assertEqual(txrq.arbitration_id, 0x1)
        self.assertFalse(txrq.is_rx)

    @parameterized.expand(
        [
            ("classic_partial", "0.100000 1 1d3 Rx d 8 01 02", 0.3),
            ("classic_missing", "0.100000 1 1d3 Rx d 8", 0.3),
            ("fd_missing", "0.100000 CANFD 1 Rx 1d3 1 0 8 8", 0.3),
            ("fd_partial", "0.100000 CANFD 1 Rx 1d3 1 0 8 8 01 02", 0.3),
            ("fd_named", "0.100000 CANFD 1 Rx 1d3 FrameName 1 0 8 8 01 02", 0.3),
            ("canoe_7_short", "0.000000 CANFD 1 1e3 Rx 1 0 d", 0.2),
        ]
    )
    def test_truncated_frame_is_reported_and_following_frame_survives(
        self, _, broken, final_timestamp
    ):
        good = "0.100000 1 123 Rx d 2 01 02"
        stream = StringIO(
            "base hex timestamps relative\ninternal events logged\n"
            f"{good}\n{broken}\n{good}\n"
        )
        with self.assertLogs("can.io.asc", "WARNING") as logs:
            with can.ASCReader(stream, relative_timestamp=False) as reader:
                messages = list(reader)
        self.assertEqual(len(messages), 2)
        self.assertEqual([bytes(msg.data) for msg in messages], [b"\x01\x02"] * 2)
        self.assertAlmostEqual(messages[-1].timestamp, final_timestamp)
        self.assertEqual(len(logs.records), 1)
        self.assertIn(broken, logs.records[0].getMessage())

    def test_canfd_remote_record_uses_data_length(self):
        stream = StringIO(
            "base hex timestamps relative\ninternal events logged\n"
            "0.100000 CANFD 1 Rx 123 0 0 8 0 0 0 10\n"
        )
        with can.ASCReader(stream) as reader:
            (message,) = reader
        self.assertEqual(message.dlc, 8)
        self.assertTrue(message.is_remote_frame)
        self.assertEqual(message.data, b"")

    @parameterized.expand(
        [
            ("empty_data", "0 0 0 0 0", False, 0, b""),
            ("empty_remote", "0 0 0 0 10", True, 0, b""),
            ("data", "1 1 AB 0 0 0", False, 1, b"\xab"),
        ]
    )
    def test_classic_frame_in_canfd_record(self, _, fields, remote, dlc, data):
        stream = StringIO(
            "base hex timestamps absolute\ninternal events logged\n"
            f"0.100000 CANFD 1 Rx 123 0 0 {fields}\n"
        )
        with can.ASCReader(stream) as reader:
            (actual,) = reader
        self.assertFalse(actual.is_fd)
        self.assertEqual(actual.is_remote_frame, remote)
        self.assertEqual(actual.dlc, dlc)
        self.assertEqual(actual.data, data)

    def test_read_can_fd_message(self):
        expected_messages = [
            can.Message(
                timestamp=30.005021,
                arbitration_id=0x300,
                is_extended_id=False,
                channel=0,
                dlc=8,
                data=[0x11, 0xC2, 3, 4, 5, 6, 7, 8],
                is_fd=True,
                bitrate_switch=True,
            ),
            can.Message(
                timestamp=30.005041,
                arbitration_id=0x1C4D80A7,
                channel=1,
                dlc=8,
                is_rx=False,
                data=[0x12, 0xC2, 3, 4, 5, 6, 7, 8],
                is_fd=True,
                error_state_indicator=True,
            ),
            can.Message(
                timestamp=30.005071,
                arbitration_id=0x30A,
                is_extended_id=False,
                channel=2,
                dlc=8,
                data=[1, 2, 3, 4, 5, 6, 7, 8],
                is_fd=True,
                bitrate_switch=True,
                error_state_indicator=True,
            ),
        ]
        actual = self._read_log_file("test_CanFdMessage.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_can_fd_message_64(self):
        expected_messages = [
            can.Message(
                timestamp=30.506898,
                arbitration_id=0x4EE,
                is_extended_id=False,
                channel=3,
                dlc=64,
                data=[0xA1, 2, 3, 4] + 59 * [0] + [0x64],
                is_fd=True,
                error_state_indicator=True,
            ),
            can.Message(
                timestamp=31.506898,
                arbitration_id=0x1C4D80A7,
                channel=3,
                dlc=64,
                data=[0xB1, 2, 3, 4] + 59 * [0] + [0x64],
                is_fd=True,
                bitrate_switch=True,
            ),
        ]
        actual = self._read_log_file("test_CanFdMessage64.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_can_and_canfd_error_frames(self):
        expected_messages = [
            can.Message(timestamp=2.501000, channel=0, is_error_frame=True),
            can.Message(timestamp=3.501000, channel=0, is_error_frame=True),
            can.Message(timestamp=4.501000, channel=1, is_error_frame=True),
            can.Message(
                timestamp=30.806898,
                channel=4,
                is_rx=False,
                is_error_frame=True,
                is_fd=True,
            ),
        ]
        actual = self._read_log_file("test_CanErrorFrames.asc")
        self.assertMessagesEqual(actual, expected_messages)

    def test_read_ignore_comments(self):
        _msg_list = self._read_log_file("logfile.asc")

    def test_first_message_after_header_comment_is_not_dropped(self):
        content = (
            "date Mon Oct 12 06:42:09 PM 2026\n"
            "base hex timestamps absolute\n"
            "// version 7.0.0\n"
            "0.000000 1 123 Rx d 8 01 02 03 04 05 06 07 08\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".asc", delete=False) as logfile:
            logfile.write(content)
            logfile_name = logfile.name
        try:
            with can.ASCReader(logfile_name) as reader:
                messages = list(reader)
        finally:
            os.unlink(logfile_name)

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].arbitration_id, 0x123)
        self.assertEqual(messages[0].data, b"\x01\x02\x03\x04\x05\x06\x07\x08")

    def test_first_message_after_header_comment_is_not_dropped_from_string_io(self):
        content = (
            "date Mon Oct 12 06:42:09 PM 2026\n"
            "base hex timestamps absolute\n"
            "// version 7.0.0\n"
            "0.000000 1 123 Rx d 8 01 02 03 04 05 06 07 08\n"
        )
        with can.ASCReader(StringIO(content)) as reader:
            messages = list(reader)

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].arbitration_id, 0x123)
        self.assertEqual(messages[0].data, b"\x01\x02\x03\x04\x05\x06\x07\x08")

    def test_read_no_triggerblock(self):
        _msg_list = self._read_log_file("issue_1256.asc")

    def test_read_can_dlc_greater_than_8(self):
        msg_list = self._read_log_file("issue_1299.asc")
        # A Classical CAN frame with a raw DLC of 9 to 15 carries 8 bytes
        msg = msg_list[2]
        self.assertEqual(msg.arbitration_id, 0x3FF)
        self.assertEqual(msg.dlc, 8)
        self.assertEqual(msg.data, bytearray([0x55, 0xAA, 1, 2, 3, 4, 5, 6]))

    def test_read_error_frame_channel(self):
        # gh-issue 1578
        err_frame = can.Message(is_error_frame=True, channel=4)

        temp_file = tempfile.NamedTemporaryFile("w", delete=False)
        temp_file.close()

        try:
            with can.ASCWriter(temp_file.name) as writer:
                writer.on_message_received(err_frame)

            with can.ASCReader(temp_file.name) as reader:
                msg_list = list(reader)
                assert len(msg_list) == 1
                assert err_frame.equals(
                    msg_list[0], check_channel=True
                ), f"{err_frame!r}!={msg_list[0]!r}"
        finally:
            os.unlink(temp_file.name)

    def test_write_millisecond_handling(self):
        now = datetime(
            year=2017,
            month=9,
            day=30,
            hour=15,
            minute=6,
            second=13,
            microsecond=191456,
        )

        with patch("can.io.asc.datetime") as mock_datetime:
            mock_datetime.now.return_value = now
            writer = can.ASCWriter(self.test_file_name)

        msg = can.Message(timestamp=now.timestamp(), arbitration_id=0x123, data=b"h")
        writer.on_message_received(msg)
        writer.stop()

        actual_file = Path(self.test_file_name)
        expected_file = self._get_logfile_location("single_frame_us_locale.asc")

        self.assertEqual(expected_file.read_text(), actual_file.read_text())

    def test_write_millisecond_leading_zeros(self):
        # 5 ms must be written as ".005", the reader takes ".5" as 500 ms
        msg = can.Message(timestamp=1_700_000_000.005, arbitration_id=0x123, data=b"h")
        with can.ASCWriter(self.test_file_name) as writer:
            writer.on_message_received(msg)

        with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
            (read_msg,) = list(reader)
        self.assertAlmostEqual(read_msg.timestamp, msg.timestamp, delta=0.001)

    def test_write_sub_millisecond_start(self):
        # the header only holds milliseconds, so the offsets must keep the rest
        msg = can.Message(timestamp=1_700_000_000.1239, arbitration_id=0x123, data=b"h")
        with can.ASCWriter(self.test_file_name) as writer:
            writer.on_message_received(msg)

        with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
            (read_msg,) = list(reader)
        self.assertAlmostEqual(read_msg.timestamp, msg.timestamp, delta=1e-6)

    @parameterized.expand(
        [
            ("winter", datetime(2026, 1, 15, 11, tzinfo=UTC), "Thu Jan 15"),
            ("summer", datetime(2026, 7, 15, 10, tzinfo=UTC), "Wed Jul 15"),
            ("dst_start_day", datetime(2026, 3, 29, 10, tzinfo=UTC), "Sun Mar 29"),
        ]
    )
    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset()")
    def test_default_tz_follows_dst(self, _name, utc_time, local_day):
        """
        Test Scope:
            ASCWriter and ASCReader with the default ``tz`` use local time,
            including daylight saving time.
        Preconditions:
            The local timezone is Central European Time (UTC+1, UTC+2 in summer).
        Events:
            Write one message at 12:00 local time in winter, in summer, or on
            the day daylight saving time starts, then read the file with
            ``relative_timestamp=False``.
        Evaluate:
            The trigger block header holds 12:00, and the reader returns the
            timestamp of the written message.
        """
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "CET-1CEST,M3.5.0,M10.5.0/3"}):
            time.tzset()
            msg = can.Message(timestamp=utc_time.timestamp(), arbitration_id=0x123)
            with can.ASCWriter(self.test_file_name) as writer:
                writer.on_message_received(msg)

            with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
                (read_msg,) = list(reader)

        self.assertIn(
            f"Begin Triggerblock {local_day} 12:00:00.000 2026",
            Path(self.test_file_name).read_text(),
        )
        self.assertAlmostEqual(read_msg.timestamp, msg.timestamp, delta=1e-6)

    def test_write(self):
        """
        Test Scope:
            ASCWriter writes a message to a file, with the trigger block in the
            timezone given as ``tz``.
        Preconditions:
            The current time is patched to 2017-09-30 15:06:13.191456 at UTC+5.
            An ASCWriter is created with ``tz`` set to UTC+5.
        Events:
            Write one message at the patched time with 64 data bytes.
        Evaluate:
            The file equals ``single_frame.asc``, whose header date and trigger
            block hold 15:06:13.191 and whose message offset is 0.000456.
        """
        tz = timezone(timedelta(hours=5))
        with patch("can.io.asc.datetime") as mock_datetime:
            now = datetime(
                year=2017,
                month=9,
                day=30,
                hour=15,
                minute=6,
                second=13,
                microsecond=191456,
                tzinfo=tz,
            )
            mock_datetime.now.return_value = now
            writer = can.ASCWriter(self.test_file_name, tz=tz)

        msg = can.Message(
            timestamp=now.timestamp(),
            arbitration_id=0x123,
            data=range(64),
        )

        with writer:
            writer.on_message_received(msg)

        actual_file = Path(self.test_file_name)
        expected_file = self._get_logfile_location("single_frame.asc")

        self.assertEqual(expected_file.read_text(), actual_file.read_text())

    def test_write_timestamps_format_default_is_absolute(self):
        """ASCWriter should write 'timestamps absolute' in the header by default."""
        with can.ASCWriter(self.test_file_name) as writer:
            pass

        content = Path(self.test_file_name).read_text()
        self.assertIn("timestamps absolute", content)

    def test_write_timestamps_format_relative(self):
        """ASCWriter should write 'timestamps relative' when requested."""
        with can.ASCWriter(self.test_file_name, timestamps_format="relative") as writer:
            pass

        content = Path(self.test_file_name).read_text()
        self.assertIn("timestamps relative", content)
        self.assertNotIn("timestamps absolute", content)

    def test_write_timestamps_format_invalid(self):
        """ASCWriter should raise ValueError for an unsupported timestamps_format."""
        with self.assertRaises(ValueError):
            can.ASCWriter(self.test_file_name, timestamps_format="unix")

    def test_write_relative_timestamp_roundtrip(self):
        """Messages written with relative format round-trip to their original timestamps."""
        msgs = [
            can.Message(timestamp=100.0, arbitration_id=0x1, data=b"\x01"),
            can.Message(timestamp=100.3, arbitration_id=0x2, data=b"\x02"),
            can.Message(timestamp=101.0, arbitration_id=0x3, data=b"\x03"),
        ]

        with can.ASCWriter(self.test_file_name, timestamps_format="relative") as writer:
            for m in msgs:
                writer.on_message_received(m)

        with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
            result = list(reader)

        self.assertEqual(len(result), len(msgs))
        self.assertAlmostEqual(result[0].timestamp, 100.0, places=3)
        self.assertAlmostEqual(result[1].timestamp, 100.3, places=3)
        self.assertAlmostEqual(result[2].timestamp, 101.0, places=3)

    def test_write_relative_timestamp_roundtrip_with_event(self):
        """An event between two messages does not shift the second message."""
        with can.ASCWriter(self.test_file_name, timestamps_format="relative") as writer:
            writer.on_message_received(can.Message(timestamp=100.0))
            writer.log_event("door opened", timestamp=105.0)
            writer.on_message_received(can.Message(timestamp=106.0))

        with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
            timestamps = [msg.timestamp for msg in reader]

        self.assertEqual(timestamps, [100.0, 106.0])

    @parameterized.expand(
        [
            ("relative", "5.0 1  Statistic: D 1 R 0 XD 0 XR 0 E 0 O 0 B 0.02%", 13.0),
            ("relative", "5.0 CAN 1 Status:chip status error active", 13.0),
            ("relative", "2.25 log trigger event\n2.75 SV: 2 0 1 ::Speed = 1", 13.0),
            ("relative", "// 5.0 in a comment", 8.0),
            ("relative", "5 is not a timestamp", 8.0),
            ("relative", "22.12.2026 is not a timestamp", 8.0),
            ("absolute", "5.0 1  Statistic: D 1 R 0 XD 0 XR 0 E 0 O 0 B 0.02%", 7.0),
        ]
    )
    def test_read_timestamp_after_skipped_line(self, timestamps, skipped, expected):
        content = (
            f"base hex timestamps {timestamps}\n"
            "1.0 1  123  Rx   d 1 01\n"
            f"{skipped}\n"
            "7.0 1  123  Rx   d 1 02\n"
        )
        with can.ASCReader(StringIO(content), relative_timestamp=False) as reader:
            _, msg = reader
        self.assertEqual(msg.timestamp, expected)

    def test_write_relative_timestamps_are_per_event_deltas(self):
        """With timestamps_format='relative', each written timestamp is a delta from the
        preceding event (not an offset from measurement start)."""
        msgs = [
            can.Message(timestamp=100.0, arbitration_id=0x1, data=b"\x01"),
            can.Message(timestamp=100.3, arbitration_id=0x2, data=b"\x02"),
            can.Message(timestamp=101.0, arbitration_id=0x3, data=b"\x03"),
        ]

        with can.ASCWriter(self.test_file_name, timestamps_format="relative") as writer:
            for m in msgs:
                writer.on_message_received(m)

        with can.ASCReader(self.test_file_name, relative_timestamp=True) as reader:
            result = list(reader)

        self.assertEqual(len(result), len(msgs))
        # msg1: 0.0  (delta from "Start of measurement" at same time)
        # msg2: 0.3  (delta from msg1)
        # msg3: 0.7  (delta from msg2 — NOT 1.0, which would be absolute offset)
        self.assertAlmostEqual(result[0].timestamp, 0.0, places=5)
        self.assertAlmostEqual(result[1].timestamp, 0.3, places=5)
        self.assertAlmostEqual(result[2].timestamp, 0.7, places=5)

    def test_write_absolute_timestamps_are_offsets_from_start(self):
        """With timestamps_format='absolute' (default), messages round-trip to their
        original timestamps when read back with relative_timestamp=False."""
        msgs = [
            can.Message(timestamp=100.0, arbitration_id=0x1, data=b"\x01"),
            can.Message(timestamp=100.3, arbitration_id=0x2, data=b"\x02"),
            can.Message(timestamp=101.0, arbitration_id=0x3, data=b"\x03"),
        ]

        with can.ASCWriter(self.test_file_name, timestamps_format="absolute") as writer:
            for m in msgs:
                writer.on_message_received(m)

        with can.ASCReader(self.test_file_name, relative_timestamp=False) as reader:
            result = list(reader)

        self.assertEqual(len(result), len(msgs))
        # Timestamps are recovered from the triggerblock start time + file offset:
        self.assertAlmostEqual(result[0].timestamp, 100.0, places=3)
        self.assertAlmostEqual(result[1].timestamp, 100.3, places=3)
        self.assertAlmostEqual(result[2].timestamp, 101.0, places=3)

    @parameterized.expand(
        [
            (
                "May 27 04:09:35.000 pm 2014",
                datetime(
                    2014, 5, 27, 16, 9, 35, 0, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
            (
                "Mai 27 04:09:35.000 pm 2014",
                datetime(
                    2014, 5, 27, 16, 9, 35, 0, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
            (
                "Apr 28 10:44:52.480 2022",
                datetime(
                    2022, 4, 28, 10, 44, 52, 480000, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
            (
                "Sep 30 15:06:13.191 2017",
                datetime(
                    2017, 9, 30, 15, 6, 13, 191000, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
            (
                "Sep 30 15:06:13.191 pm 2017",
                datetime(
                    2017, 9, 30, 15, 6, 13, 191000, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
            (
                "Sep 30 15:06:13.191 am 2017",
                datetime(
                    2017, 9, 30, 15, 6, 13, 191000, tzinfo=timezone(timedelta(hours=5))
                ).timestamp(),
            ),
        ]
    )
    def test_datetime_to_timestamp(
        self, datetime_string: str, expected_timestamp: float
    ):
        timestamp = can.ASCReader._datetime_to_timestamp(
            datetime_string, tz=timezone(timedelta(hours=5))
        )
        self.assertAlmostEqual(timestamp, expected_timestamp)


class TestBlfFileFormat(ReaderWriterTest):
    """Tests can.BLFWriter and can.BLFReader.

    Uses log files created by Toby Lorenz:
    https://bitbucket.org/tobylorenz/vector_blf/src/master/src/Vector/BLF/tests/unittests/events_from_binlog/
    """

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.BLFWriter,
            can.BLFReader,
            binary_file=True,
            check_fd=True,
            check_comments=False,
            test_append=True,
            preserves_channel=False,
            adds_default_channel=0,
        )

    def _read_log_file(self, filename):
        logfile = os.path.join(os.path.dirname(__file__), "data", filename)
        with can.BLFReader(logfile) as reader:
            return list(reader)

    @parameterized.expand([0, 1, blf.OBJ_HEADER_BASE_STRUCT.size - 1])
    def test_invalid_object_size(self, obj_size):
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            writer(can.Message(arbitration_id=0x123, data=[1, 2, 3]))

        data = bytearray(Path(self.test_file_name).read_bytes())
        # The uncompressed container starts immediately after its two headers.
        offset = (
            blf.FILE_HEADER_SIZE
            + blf.OBJ_HEADER_BASE_STRUCT.size
            + blf.LOG_CONTAINER_STRUCT.size
        )
        header = list(blf.OBJ_HEADER_BASE_STRUCT.unpack_from(data, offset))
        header[3] = obj_size
        blf.OBJ_HEADER_BASE_STRUCT.pack_into(data, offset, *header)

        with can.BLFReader(BytesIO(data)) as reader:
            with self.assertRaisesRegex(
                blf.BLFParseError, f"Invalid object size {obj_size}"
            ):
                next(iter(reader))

    def test_object_split_between_containers(self):
        messages = [
            can.Message(timestamp=1700000000, arbitration_id=0x123, data=[1, 2, 3]),
            can.Message(timestamp=1700000001, arbitration_id=0x456, data=[4, 5, 6]),
        ]
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            writer.max_container_size = 32
            for message in messages:
                writer(message)

        with can.BLFReader(self.test_file_name) as reader:
            self.assertMessagesEqual(messages, list(reader))

    @parameterized.expand([(0,), (-1,)])
    def test_flush_multiple_containers_small_max_container_size(
        self, compression_level
    ):
        messages = [
            can.Message(
                timestamp=1700000000.0 + i,
                arbitration_id=0x100 + i,
                data=[i, i + 1, i + 2],
            )
            for i in range(4)
        ]
        with can.BLFWriter(
            self.test_file_name,
            compression_level=compression_level,
            max_container_size=32,
        ) as writer:
            for message in messages:
                writer(message)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(messages))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(messages, read_messages)

        # Verify every written container respects max_container_size.
        with open(self.test_file_name, "rb") as file:
            file.seek(blf.FILE_HEADER_SIZE)
            container_count = 0
            while True:
                base_data = file.read(blf.OBJ_HEADER_BASE_STRUCT.size)
                if not base_data:
                    break
                sig, _, _, obj_size, obj_type = blf.OBJ_HEADER_BASE_STRUCT.unpack(
                    base_data
                )
                self.assertEqual(sig, b"LOBJ")
                self.assertEqual(obj_type, blf.LOG_CONTAINER)
                obj_data = file.read(obj_size - blf.OBJ_HEADER_BASE_STRUCT.size)
                file.read(obj_size % 4)
                _, uncompressed_size = blf.LOG_CONTAINER_STRUCT.unpack_from(obj_data)
                self.assertGreater(uncompressed_size, 0)
                self.assertLessEqual(uncompressed_size, 32)
                container_count += 1
        self.assertEqual(container_count, 6)

    @parameterized.expand([(0,), (-1,)])
    def test_flush_oversized_log_event(self, compression_level):
        first = can.Message(timestamp=1700000000.0, arbitration_id=0x100, data=[1, 2])
        last = can.Message(timestamp=1700000001.0, arbitration_id=0x101, data=[3, 4])
        payload = "x" * 400_000

        with can.BLFWriter(
            self.test_file_name, compression_level=compression_level
        ) as writer:
            writer(first)
            writer.log_event(payload, timestamp=1700000000.5)
            writer(last)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, 3)
            self.assertGreater(reader.uncompressed_size, len(payload))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual([first, last], read_messages)

    @parameterized.expand([(0,), (-1,)])
    def test_flush_oversized_log_event_at_end(self, compression_level):
        first = can.Message(timestamp=1700000000.0, arbitration_id=0x100, data=[1, 2])
        payload = "x" * 300_000

        with can.BLFWriter(
            self.test_file_name, compression_level=compression_level
        ) as writer:
            writer(first)
            writer.log_event(payload, timestamp=1700000000.5)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, 2)
            self.assertGreater(reader.uncompressed_size, len(payload))
            self.assertLess(len(reader._tail), 4)
        self.assertMessagesEqual([first], read_messages)

    def test_stop_flushes_multiple_containers_after_reducing_max_container_size(self):
        messages = [
            can.Message(
                timestamp=1700000000.0 + i,
                arbitration_id=0x200 + i,
                data=[i],
            )
            for i in range(4)
        ]
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            for message in messages:
                writer(message)
            # All 4 messages are still buffered under the default 128 KiB limit.
            writer.max_container_size = 32

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(messages))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(messages, read_messages)

    def test_append_with_small_max_container_size(self):
        first_part = [
            can.Message(
                timestamp=1700000000.0 + i,
                arbitration_id=0x300 + i,
                data=[i, i + 1],
            )
            for i in range(3)
        ]
        second_part = [
            can.Message(
                timestamp=1700000003.0 + i,
                arbitration_id=0x303 + i,
                data=[i + 3, i + 4],
            )
            for i in range(3)
        ]
        with can.BLFWriter(
            self.test_file_name, compression_level=0, max_container_size=32
        ) as writer:
            for message in first_part:
                writer(message)

        with can.BLFWriter(
            self.test_file_name,
            append=True,
            compression_level=0,
            max_container_size=32,
        ) as writer:
            for message in second_part:
                writer(message)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(first_part) + len(second_part))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(first_part + second_part, read_messages)

    @parameterized.expand([(0,), (-1,)])
    def test_non_positive_max_container_size_terminates(self, max_container_size):
        messages = [
            can.Message(timestamp=1700000000.0, arbitration_id=0x123, data=[1, 2, 3]),
            can.Message(timestamp=1700000001.0, arbitration_id=0x456, data=[4, 5, 6]),
        ]
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            writer.max_container_size = max_container_size
            for message in messages:
                writer(message)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(messages))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(messages, read_messages)

    def test_stop_called_twice(self):
        msg = can.Message(timestamp=1700000000.0, arbitration_id=0x123, data=[1, 2, 3])
        writer = can.BLFWriter(self.test_file_name)
        writer(msg)
        writer.stop()
        writer.stop()

        with can.BLFReader(self.test_file_name) as reader:
            self.assertMessagesEqual([msg], list(reader))

    def test_direct_flush_drains_all_containers(self):
        messages = [
            can.Message(
                timestamp=1700000000.0 + i,
                arbitration_id=0x400 + i,
                data=[i],
            )
            for i in range(4)
        ]
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            for message in messages:
                writer(message)
            writer.max_container_size = 32
            writer._flush()
            self.assertEqual(writer._buffer_size, 0)

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(messages))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(messages, read_messages)

    def test_flush_preserves_unwritten_chunk_on_compression_error(self):
        messages = [
            can.Message(timestamp=1700000000.0, arbitration_id=0x123, data=[1, 2, 3]),
            can.Message(timestamp=1700000001.0, arbitration_id=0x456, data=[4, 5, 6]),
        ]
        writer = can.BLFWriter(self.test_file_name, compression_level=99)
        try:
            for message in messages:
                writer(message)
            buffered_before = writer._buffer_size
            writer.max_container_size = 32
            with self.assertRaises(blf.zlib.error):
                writer._flush()
            self.assertEqual(writer._buffer_size, buffered_before)
            writer.compression_level = 0
        finally:
            writer.stop()

        with can.BLFReader(self.test_file_name) as reader:
            read_messages = list(reader)
            self.assertEqual(reader.object_count, len(messages))
            self.assertEqual(reader._tail, b"")
        self.assertMessagesEqual(messages, read_messages)

    def _prepend_blf_object(self, header_version, obj_type, obj_size):
        with can.BLFWriter(self.test_file_name, compression_level=0) as writer:
            writer(can.Message(arbitration_id=0x456, data=range(8)))

        data = bytearray(Path(self.test_file_name).read_bytes())
        container_offset = blf.FILE_HEADER_SIZE + blf.OBJ_HEADER_BASE_STRUCT.size
        offset = container_offset + blf.LOG_CONTAINER_STRUCT.size
        header_size = blf.OBJ_HEADER_BASE_STRUCT.size + (
            blf.OBJ_HEADER_V2_STRUCT.size
            if header_version == 2
            else blf.OBJ_HEADER_V1_STRUCT.size
        )
        obj = blf.OBJ_HEADER_BASE_STRUCT.pack(
            b"LOBJ", header_size, header_version, obj_size, obj_type
        ) + bytes(obj_size - blf.OBJ_HEADER_BASE_STRUCT.size)
        padding = bytes(obj_size % 4)
        data[offset:offset] = obj + padding
        added_size = len(obj) + len(padding)
        container = list(
            blf.OBJ_HEADER_BASE_STRUCT.unpack_from(data, blf.FILE_HEADER_SIZE)
        )
        container[3] += added_size
        blf.OBJ_HEADER_BASE_STRUCT.pack_into(data, blf.FILE_HEADER_SIZE, *container)
        method, size = blf.LOG_CONTAINER_STRUCT.unpack_from(data, container_offset)
        blf.LOG_CONTAINER_STRUCT.pack_into(
            data, container_offset, method, size + added_size
        )
        file_header = list(blf.FILE_HEADER_STRUCT.unpack_from(data))
        file_header[10] += added_size
        file_header[11] += added_size
        file_header[12] += 1
        blf.FILE_HEADER_STRUCT.pack_into(data, 0, *file_header)
        return BytesIO(data)

    @parameterized.expand(
        (version, obj_type, payload.size)
        for version in (1, 2)
        for obj_type, payload in (
            (blf.CAN_MESSAGE, blf.CAN_MSG_STRUCT),
            (blf.CAN_MESSAGE2, blf.CAN_MSG_STRUCT),
            (blf.CAN_ERROR_EXT, blf.CAN_ERROR_EXT_STRUCT),
            (blf.CAN_FD_MESSAGE, blf.CAN_FD_MSG_STRUCT),
            (blf.CAN_FD_MESSAGE_64, blf.CAN_FD_MSG_64_STRUCT),
            (blf.CAN_FD_ERROR_64, blf.CAN_FD_ERROR_64_STRUCT),
        )
    )
    def test_truncated_object_payload(self, version, obj_type, payload_size):
        header_size = blf.OBJ_HEADER_BASE_STRUCT.size + (
            blf.OBJ_HEADER_V1_STRUCT.size
            if version == 1
            else blf.OBJ_HEADER_V2_STRUCT.size
        )
        # The next object's bytes must not complete this object's payload.
        obj_size = header_size + payload_size - 4
        with can.BLFReader(
            self._prepend_blf_object(version, obj_type, obj_size)
        ) as reader:
            with self.assertRaisesRegex(blf.BLFParseError, "Invalid object size"):
                next(iter(reader))

    @parameterized.expand([(0x0000, False, 8), (0x0007, True, 12)])
    def test_can_fd_error_frame_64_flags(self, ext_flags, is_fd, dlc):
        header_size = blf.OBJ_HEADER_BASE_STRUCT.size + blf.OBJ_HEADER_V1_STRUCT.size
        payload_size = blf.CAN_FD_ERROR_64_STRUCT.size + 8
        file = self._prepend_blf_object(
            1, blf.CAN_FD_ERROR_64, header_size + payload_size
        )
        offset = (
            blf.FILE_HEADER_SIZE
            + blf.OBJ_HEADER_BASE_STRUCT.size
            + blf.LOG_CONTAINER_STRUCT.size
            + header_size
        )
        with file.getbuffer() as buffer:
            blf.CAN_FD_ERROR_64_STRUCT.pack_into(
                buffer, offset, 1, 9, 8, 0, 0, 0, ext_flags, *[0] * 9
            )
        with can.BLFReader(file) as reader:
            msg = next(iter(reader))
        self.assertEqual(msg.is_fd, is_fd)
        self.assertEqual(msg.bitrate_switch, is_fd)
        self.assertEqual(msg.error_state_indicator, is_fd)
        self.assertEqual(msg.dlc, dlc)

    @parameterized.expand(
        [
            (blf.CAN_FD_MESSAGE, 0, 13, 8, False, 8),
            (blf.CAN_FD_MESSAGE, 0, 13, 32, True, 32),
            (blf.CAN_FD_MESSAGE_64, 0, 13, 8, False, 8),
            (blf.CAN_FD_MESSAGE_64, 0, 13, 32, True, 32),
            (blf.CAN_FD_MESSAGE, 0, 5, 5, False, 5),
            (blf.CAN_FD_MESSAGE_64, 0, 5, 5, False, 5),
            (blf.CAN_FD_MESSAGE_64, 0x1000, 5, 5, True, 5),
        ]
    )
    def test_can_fd_message_raw_dlc(
        self, obj_type, fd_flags, raw_dlc, valid_bytes, is_fd, dlc
    ):
        # without EDL, up to 8 bytes is classic (dlc at most 8), more than 8 is FD
        header_size = blf.OBJ_HEADER_BASE_STRUCT.size + blf.OBJ_HEADER_V1_STRUCT.size
        data = bytes(range(valid_bytes))
        if obj_type == blf.CAN_FD_MESSAGE:
            payload_size = blf.CAN_FD_MSG_STRUCT.size
        else:
            payload_size = blf.CAN_FD_MSG_64_STRUCT.size + valid_bytes
        file = self._prepend_blf_object(1, obj_type, header_size + payload_size)
        offset = (
            blf.FILE_HEADER_SIZE
            + blf.OBJ_HEADER_BASE_STRUCT.size
            + blf.LOG_CONTAINER_STRUCT.size
            + header_size
        )
        with file.getbuffer() as buffer:
            if obj_type == blf.CAN_FD_MESSAGE:
                blf.CAN_FD_MSG_STRUCT.pack_into(
                    buffer,
                    offset,
                    1,
                    0,
                    raw_dlc,
                    0x3FF,
                    0,
                    0,
                    fd_flags,
                    valid_bytes,
                    data,
                )
            else:
                blf.CAN_FD_MSG_64_STRUCT.pack_into(
                    buffer,
                    offset,
                    1,
                    raw_dlc,
                    valid_bytes,
                    0,
                    0x3FF,
                    0,
                    fd_flags,
                    *[0] * 8,
                )
                data_offset = offset + blf.CAN_FD_MSG_64_STRUCT.size
                buffer[data_offset : data_offset + valid_bytes] = data
        with can.BLFReader(file) as reader:
            msg = next(iter(reader))
        self.assertEqual(msg.is_fd, is_fd)
        self.assertEqual(msg.dlc, dlc)
        self.assertEqual(msg.data, bytearray(data))

    @parameterized.expand(
        (version, obj_type, payload.size)
        for version in (1, 2)
        for obj_type, payload in (
            (blf.CAN_MESSAGE, blf.CAN_MSG_STRUCT),
            (blf.CAN_MESSAGE2, blf.CAN_MSG_STRUCT),
            (blf.CAN_ERROR_EXT, blf.CAN_ERROR_EXT_STRUCT),
            (blf.CAN_FD_MESSAGE, blf.CAN_FD_MSG_STRUCT),
            (blf.CAN_FD_MESSAGE_64, blf.CAN_FD_MSG_64_STRUCT),
            (blf.CAN_FD_ERROR_64, blf.CAN_FD_ERROR_64_STRUCT),
        )
    )
    def test_minimum_object_payload(self, version, obj_type, payload_size):
        header_size = blf.OBJ_HEADER_BASE_STRUCT.size + (
            blf.OBJ_HEADER_V1_STRUCT.size
            if version == 1
            else blf.OBJ_HEADER_V2_STRUCT.size
        )
        with can.BLFReader(
            self._prepend_blf_object(version, obj_type, header_size + payload_size)
        ) as reader:
            messages = list(reader)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].data, bytearray())
        self.assertEqual(messages[1].arbitration_id, 0x456)
        self.assertEqual(messages[1].data, bytearray(range(8)))

    @parameterized.expand([(1, 28), (2, 36)])
    def test_truncated_object_header(self, version, obj_size):
        with can.BLFReader(
            self._prepend_blf_object(version, blf.CAN_MESSAGE, obj_size)
        ) as reader:
            with self.assertRaisesRegex(blf.BLFParseError, "Invalid object size"):
                next(iter(reader))

    @parameterized.expand([(3, blf.CAN_MESSAGE, 32), (1, 0xFFFF, 32)])
    def test_skip_unknown_object(self, version, obj_type, obj_size):
        with can.BLFReader(
            self._prepend_blf_object(version, obj_type, obj_size)
        ) as reader:
            messages = list(reader)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].arbitration_id, 0x456)
        self.assertEqual(messages[0].data, bytearray(range(8)))

    def test_can_message(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            arbitration_id=0x4444444,
            is_extended_id=False,
            channel=0x1110,
            dlc=0x33,
            data=[0x55, 0x66, 0x77, 0x88, 0x99, 0xAA, 0xBB, 0xCC],
        )
        actual = self._read_log_file("test_CanMessage.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_can_message_2(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            arbitration_id=0x4444444,
            is_extended_id=False,
            channel=0x1110,
            dlc=0x33,
            data=[0x55, 0x66, 0x77, 0x88, 0x99, 0xAA, 0xBB, 0xCC],
        )
        actual = self._read_log_file("test_CanMessage2.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_can_fd_message(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            arbitration_id=0x4444444,
            is_extended_id=False,
            channel=0x1110,
            dlc=64,
            is_fd=True,
            bitrate_switch=True,
            error_state_indicator=True,
            data=range(64),
        )
        actual = self._read_log_file("test_CanFdMessage.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_can_fd_message_64(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            arbitration_id=0x15555555,
            is_extended_id=False,
            is_remote_frame=True,
            channel=0x10,
            dlc=64,
            is_fd=True,
            is_rx=False,
            bitrate_switch=True,
            error_state_indicator=True,
        )
        actual = self._read_log_file("test_CanFdMessage64.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_can_error_frame_ext(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            is_error_frame=True,
            arbitration_id=0x19999999,
            is_extended_id=True,
            channel=0x1110,
            dlc=0x66,
            data=[0xCC, 0xDD, 0xEE, 0xFF, 0x11, 0x22, 0x33, 0x44],
        )
        actual = self._read_log_file("test_CanErrorFrameExt.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_can_fd_error_frame_64(self):
        expected = can.Message(
            timestamp=2459565876.494607,
            is_error_frame=True,
            arbitration_id=0xAAAAAAA,
            is_extended_id=True,
            channel=0x10,
            dlc=64,
            is_fd=True,
            bitrate_switch=True,
            error_state_indicator=True,
            data=range(64),
        )
        actual = self._read_log_file("test_CanFdErrorFrame64.blf")
        self.assertMessagesEqual(actual, [expected] * 2)
        self.assertEqual(actual[0].channel, expected.channel)

    def test_timestamp_to_systemtime(self):
        self.assertAlmostEqual(
            1636485425.999,
            blf.systemtime_to_timestamp(blf.timestamp_to_systemtime(1636485425.998908)),
            places=3,
        )
        self.assertAlmostEqual(
            1636485426.0,
            blf.systemtime_to_timestamp(blf.timestamp_to_systemtime(1636485425.999908)),
            places=3,
        )

    def test_issue_1905(self):
        expected = can.Message(
            timestamp=1735654183.491113,
            channel=6,
            arbitration_id=0x6A9,
            is_extended_id=False,
            is_fd=True,
            bitrate_switch=True,
            error_state_indicator=False,
            dlc=64,
            data=bytearray(
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\xff\xff\xff\xff\xff\xff\xff\xff"
                b"\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00"
            ),
        )
        msgs = self._read_log_file("issue_1905.blf")
        self.assertMessageEqual(expected, msgs[0])


class TestCanutilsFileFormat(ReaderWriterTest):
    """Tests can.CanutilsLogWriter and can.CanutilsLogReader"""

    @parameterized.expand([(0, "123#R"), (5, "123#R5"), (8, "123#R8")])
    def test_remote_frame_dlc(self, dlc, expected_frame):
        with can.CanutilsLogWriter(self.test_file_name) as writer:
            writer(
                can.Message(
                    arbitration_id=0x123,
                    is_extended_id=False,
                    is_remote_frame=True,
                    dlc=dlc,
                    check=True,
                )
            )

        self.assertEqual(
            Path(self.test_file_name).read_text().split()[2], expected_frame
        )
        with can.CanutilsLogReader(self.test_file_name) as reader:
            (message,) = reader
        self.assertTrue(message.is_remote_frame)
        self.assertEqual(message.dlc, dlc)

    @parameterized.expand(
        [
            ((0.0, 10.0, 20.0, 15.0, 0.0, 5.0), [0.0, 10.0, 20.0, 15.0, 15.0, 5.0]),
            (
                (10.0, 20.0, 15.0, 5.0, 0.0, None, 25.0),
                [10.0, 20.0, 15.0, 5.0, 5.0, 5.0, 25.0],
            ),
            ((None, 10.0, None), [0.0, 10.0, 10.0]),
        ]
    )
    def test_timestamps_written_unchanged(self, timestamps, expected):
        with can.CanutilsLogWriter(self.test_file_name) as writer:
            for timestamp in timestamps:
                writer(can.Message(timestamp=timestamp, arbitration_id=0x123))

        with can.CanutilsLogReader(self.test_file_name) as reader:
            self.assertEqual([msg.timestamp for msg in reader], expected)

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.CanutilsLogWriter,
            can.CanutilsLogReader,
            # error frames without class bits are written as bus errors,
            # see test_write_error_frame_without_class
            check_error_frames=False,
            check_fd=True,
            test_append=True,
            check_comments=False,
            preserves_channel=False,
            adds_default_channel="vcan0",
        )

    def test_read_error_frames(self):
        # error frames as candump -L writes them: CAN_ERR_FLAG plus the error
        # class in the identifier, followed by the eight error data bytes
        with open(self.test_file_name, "w", encoding="ascii") as file:
            file.write("(1.000000) can0 20000004#0004000000000000\n")
            file.write("(2.000000) can1 20000080#0000000000000000\n")

        with can.CanutilsLogReader(self.test_file_name) as reader:
            messages = list(reader)

        expected = [
            can.Message(
                timestamp=1.0,
                arbitration_id=0x004,
                is_error_frame=True,
                data=bytes.fromhex("0004000000000000"),
                channel="can0",
            ),
            can.Message(
                timestamp=2.0,
                arbitration_id=0x080,
                is_error_frame=True,
                data=bytes(8),
                channel="can1",
            ),
        ]
        self.assertEqual(len(messages), len(expected))
        for actual, wanted in zip(messages, expected):
            self.assertTrue(wanted.equals(actual), f"{actual!r} != {wanted!r}")

    def test_write_error_frame_class(self):
        message = can.Message(
            timestamp=1.0,
            arbitration_id=0x204,
            is_error_frame=True,
            data=bytes.fromhex("0004000000000102"),
            channel="can1",
        )
        with can.CanutilsLogWriter(self.test_file_name) as writer:
            writer(message)

        with open(self.test_file_name, encoding="ascii") as file:
            self.assertEqual(file.read(), "(1.000000) can1 20000204#0004000000000102\n")
        with can.CanutilsLogReader(self.test_file_name) as reader:
            (read_back,) = reader
        self.assertTrue(message.equals(read_back), f"{read_back!r}")

    def test_write_error_frame_without_class(self):
        message = can.Message(timestamp=1.0, is_error_frame=True, channel="can0")
        with can.CanutilsLogWriter(self.test_file_name) as writer:
            writer(message)

        with open(self.test_file_name, encoding="ascii") as file:
            self.assertEqual(file.read(), "(1.000000) can0 20000080#\n")
        with can.CanutilsLogReader(self.test_file_name) as reader:
            (read_back,) = reader
        self.assertMessageEqual(
            can.Message(timestamp=1.0, arbitration_id=0x080, is_error_frame=True),
            read_back,
        )

    def test_read_raw_dlc(self):
        # candump -L writes a Classical CAN DLC of 9 to 15 after an 8-byte
        # payload as "_<dlc>"; the frame still carries 8 bytes, so dlc is 8
        with open(self.test_file_name, "w", encoding="ascii") as file:
            file.write("(1.000000) can0 123#1122334455667788_C R\n")
            file.write("(2.000000) can0 123#R8_F R\n")
            # can-utils reads a one-digit remote length of 0 to 8 before the delimiter
            file.write("(3.000000) can0 123#R08_C R\n")
            file.write("(4.000000) can0 123#R9_C R\n")

        with can.CanutilsLogReader(self.test_file_name) as reader:
            messages = list(reader)

        expected = [
            can.Message(
                timestamp=1.0,
                arbitration_id=0x123,
                is_extended_id=False,
                dlc=8,
                data=bytes.fromhex("1122334455667788"),
                channel="can0",
            ),
            can.Message(
                timestamp=2.0,
                arbitration_id=0x123,
                is_extended_id=False,
                is_remote_frame=True,
                dlc=8,
                channel="can0",
            ),
            can.Message(
                timestamp=3.0,
                arbitration_id=0x123,
                is_extended_id=False,
                is_remote_frame=True,
                dlc=0,
                channel="can0",
            ),
            can.Message(
                timestamp=4.0,
                arbitration_id=0x123,
                is_extended_id=False,
                is_remote_frame=True,
                dlc=0,
                channel="can0",
            ),
        ]
        self.assertEqual(len(messages), len(expected))
        for actual, wanted in zip(messages, expected):
            self.assertTrue(wanted.equals(actual), f"{actual!r} != {wanted!r}")

    @parameterized.expand(
        [("123#1122_C",), ("123##0R8_C",), ("123##01122334455667788_C",)]
    )
    def test_read_raw_dlc_invalid(self, frame):
        # can-utils accepts the suffix only after 8 bytes of a Classical CAN frame
        with open(self.test_file_name, "w", encoding="ascii") as file:
            file.write(f"(1.000000) can0 {frame} R\n")

        with can.CanutilsLogReader(self.test_file_name) as reader:
            with self.assertRaises(ValueError):
                list(reader)


class TestCsvFileFormat(ReaderWriterTest):
    """Tests can.CSVWriter and can.CSVReader"""

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.CSVWriter,
            can.CSVReader,
            check_fd=False,
            test_append=True,
            check_comments=False,
            preserves_channel=False,
            adds_default_channel=None,
        )


@unittest.skipIf(asammdf is None, "MF4 is unavailable")
class MF4ImportTest(unittest.TestCase):
    def run_script(self, script, *, circular_import=False):
        script = textwrap.dedent(script)
        if circular_import:
            script = textwrap.dedent("""
                import importlib.abc
                import importlib.machinery
                import sys

                class CircularLoader(importlib.abc.Loader):
                    def __init__(self, loader):
                        self.loader = loader

                    def create_module(self, spec):
                        return None

                    def exec_module(self, module):
                        import can
                        self.loader.exec_module(module)

                class CircularAsammdf(importlib.abc.MetaPathFinder):
                    def find_spec(self, fullname, path=None, target=None):
                        if fullname == "asammdf":
                            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
                            spec.loader = CircularLoader(spec.loader)
                            return spec

                sys.meta_path.insert(0, CircularAsammdf())
            """) + script
        result = subprocess.run(
            [sys.executable, "-c", script],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(asammdf is not None, "MF4 is unavailable")
    def test_circular_import_reader_and_writer(self):
        # One fresh interpreter reproduces the re-entrant import and exercises
        # both directions of MF4 I/O, avoiding redundant plain-import probes.
        self.run_script(
            """
            import asammdf
            import can
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "messages.mf4"
                with can.MF4Writer(path) as writer:
                    writer(can.Message(timestamp=1, arbitration_id=0x123,
                                       is_extended_id=False, data=b'\\x01\\x02'))
                with can.MF4Reader(path) as reader:
                    messages = list(reader)
                assert len(messages) == 1
                assert messages[0].arbitration_id == 0x123
                assert messages[0].data == b'\\x01\\x02'
            """,
            circular_import=True,
        )

    def test_missing_dependency_does_not_open_files(self):
        self.run_script("""
            import importlib.abc
            import sys
            from unittest.mock import patch

            class MissingAsammdf(importlib.abc.MetaPathFinder):
                def find_spec(self, fullname, path=None, target=None):
                    if fullname == "asammdf":
                        raise ModuleNotFoundError("asammdf unavailable", name="asammdf")

            sys.meta_path.insert(0, MissingAsammdf())
            import can
            for cls in (can.MF4Reader, can.MF4Writer):
                with patch("builtins.open") as opened:
                    try:
                        cls("must-not-open.mf4")
                    except NotImplementedError as exc:
                        assert "optional dependency [mf4]" in str(exc)
                        assert cls.__name__ in str(exc)
                    else:
                        raise AssertionError("missing dependency was accepted")
                    opened.assert_not_called()
        """)

    def test_broken_dependency_keeps_original_error(self):
        self.run_script("""
            import importlib.abc
            import sys

            class BrokenAsammdf(importlib.abc.MetaPathFinder):
                def find_spec(self, fullname, path=None, target=None):
                    if fullname == "asammdf":
                        raise ModuleNotFoundError(
                            "missing transitive dependency", name="missing_child"
                        )

            sys.meta_path.insert(0, BrokenAsammdf())
            import can
            for cls in (can.MF4Reader, can.MF4Writer):
                try:
                    cls("must-not-open.mf4")
                except ModuleNotFoundError as exc:
                    assert exc.name == "missing_child"
                else:
                    raise AssertionError("original dependency error was hidden")
        """)


@unittest.skipIf(asammdf is None, "MF4 is unavailable")
class TestMF4FileFormat(ReaderWriterTest):
    """Tests can.MF4Writer and can.MF4Reader"""

    @parameterized.expand(
        [
            (f"{frame}_{name}", frame, *case)
            for frame, (name, *case) in product(
                ("ErrorFrame", "DataFrame"),
                [
                    ("reported_scalar", "<u4", b"\x00\x00\x00\x01", 4, False),
                    ("little_endian", "<u4", b"\x04\x03\x02\x01", 3, False),
                    ("big_endian", ">u4", b"\x01\x02\x03\x04", 3, False),
                    ("empty_scalar", "<u4", b"\x04\x03\x02\x01", 0, False),
                    ("one_byte_scalar", "u1", b"\xab", 1, False),
                    ("byte_array", "(8,)u1", bytes(range(8)), 4, False),
                    ("fd_array_truncated", "(64,)u1", bytes(range(64)), 12, True),
                    ("fd_array_full", "(64,)u1", bytes(range(64)), 64, True),
                ],
            )
        ]
    )
    @unittest.skipIf(asammdf is None, "MF4 is unavailable")
    def test_frame_payload(self, name, frame, storage, payload, length, fd):
        """
        Test Scope:
            MF4Reader with CAN data and error frames whose DataBytes member is
            stored as a packed scalar or as a byte array.
        Preconditions:
            An MF4 file built with asammdf, with one bus event group of the
            given frame type that holds two frames. The payload of the second
            frame is the reversed payload of the first.
        Events:
            Read all messages with MF4Reader.
        Evaluate:
            The data of each message are the first DataLength bytes of its
            payload in stored byte order, and the timestamp, ID, channel,
            direction, frame type and FD flags match the stored values.
        """
        from asammdf.blocks.v4_blocks import SourceInformation
        from asammdf.blocks.v4_constants import FLAG_CG_BUS_EVENT

        template = mf4.ERR_DTYPE if frame == "ErrorFrame" else mf4.STD_DTYPE
        # Build the file with asammdf, since MF4Writer always uses a byte array.
        dtype = mf4.np.dtype(
            [
                (
                    field,
                    (storage if field == f"CAN_{frame}.DataBytes" else template[field]),
                )
                for field in template.names
                if field != f"CAN_{frame}.OriginalTime"
            ]
        )
        samples = mf4.np.zeros(2, dtype=dtype)
        payloads = [payload, payload[::-1]]
        for index, raw in enumerate(payloads):
            samples[f"CAN_{frame}.DataBytes"][index] = mf4.np.frombuffer(
                raw, dtype=mf4.np.dtype(storage)
            )[0]
        samples[f"CAN_{frame}.DataLength"] = length
        samples[f"CAN_{frame}.ID"] = 0x80012345
        samples[f"CAN_{frame}.BusChannel"] = 2
        samples[f"CAN_{frame}.EDL"] = int(fd)
        samples[f"CAN_{frame}.BRS"] = int(fd)
        samples[f"CAN_{frame}.ESI"] = int(fd)
        samples[f"CAN_{frame}.Dir"] = 1

        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with asammdf.MDF(version="4.10") as mdf:
            mdf.header.start_time = start
            mdf.append(
                asammdf.Signal(
                    name=f"CAN_{frame}",
                    samples=samples,
                    timestamps=mf4.np.array([1.5, 2.5]),
                    source=SourceInformation(
                        source_type=asammdf.Source.SOURCE_BUS,
                        bus_type=asammdf.Source.BUS_TYPE_CAN,
                    ),
                )
            )
            mdf.groups[0].channel_group.flags |= FLAG_CG_BUS_EVENT
            mdf.save(path, overwrite=True)

        with can.MF4Reader(path) as reader:
            messages = list(reader)
        self.assertEqual(len(messages), 2)
        for index, msg in enumerate(messages):
            self.assertEqual(msg.data, payloads[index][:length])
            self.assertEqual(msg.dlc, length)
            self.assertEqual(msg.timestamp, start.timestamp() + 1.5 + index)
            self.assertEqual(msg.arbitration_id, 0x12345)
            self.assertEqual(msg.channel, 1)
            self.assertEqual(msg.is_error_frame, frame == "ErrorFrame")
            self.assertTrue(msg.is_extended_id)
            self.assertFalse(msg.is_rx)
            self.assertEqual(msg.is_fd, fd)
            self.assertEqual(msg.bitrate_switch, fd)
            self.assertEqual(msg.error_state_indicator, fd)

    def test_bus_channel_one_based_conversion(self):
        from asammdf.blocks.v4_blocks import SourceInformation
        from asammdf.blocks.v4_constants import FLAG_CG_BUS_EVENT

        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        std_samples = mf4.np.zeros(3, dtype=mf4.STD_DTYPE)
        std_samples["CAN_DataFrame.BusChannel"] = [1, 2, 0]
        std_samples["CAN_DataFrame.ID"] = [0x100, 0x110, 0x120]
        std_samples["CAN_DataFrame.DLC"] = 2
        std_samples["CAN_DataFrame.DataLength"] = 2
        std_samples["CAN_DataFrame.DataBytes"][:, :2] = [0x50, 0x5A]

        rtr_samples = mf4.np.zeros(1, dtype=mf4.RTR_DTYPE)
        rtr_samples["CAN_RemoteFrame.BusChannel"] = [2]
        rtr_samples["CAN_RemoteFrame.ID"] = [0x200]
        rtr_samples["CAN_RemoteFrame.DLC"] = [4]

        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        source = SourceInformation(
            source_type=asammdf.Source.SOURCE_BUS,
            bus_type=asammdf.Source.BUS_TYPE_CAN,
        )
        with asammdf.MDF(version="4.10") as mdf:
            mdf.header.start_time = start
            mdf.append(
                asammdf.Signal(
                    name="CAN_DataFrame",
                    samples=std_samples,
                    timestamps=mf4.np.array([0.0, 0.25, 0.5]),
                    source=source,
                )
            )
            mdf.append(
                asammdf.Signal(
                    name="CAN_RemoteFrame",
                    samples=rtr_samples,
                    timestamps=mf4.np.array([0.75]),
                    source=source,
                )
            )
            for group in mdf.groups:
                group.channel_group.flags |= FLAG_CG_BUS_EVENT
            mdf.save(path, overwrite=True)

        with can.MF4Reader(path) as reader:
            messages = list(reader)

        self.assertEqual([msg.channel for msg in messages], [0, 1, None, 1])

    def test_writer_writes_one_based_bus_channel(self):
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        messages = [
            can.Message(timestamp=1.0, arbitration_id=0x100, data=b"\x01", channel=0),
            can.Message(timestamp=2.0, arbitration_id=0x101, data=b"\x02", channel=1),
            can.Message(
                timestamp=3.0, arbitration_id=0x102, data=b"\x03", channel="can2"
            ),
            can.Message(timestamp=4.0, arbitration_id=0x103, data=b"\x04"),
            can.Message(timestamp=5.0, is_error_frame=True, channel=1),
            can.Message(
                timestamp=6.0, arbitration_id=0x200, is_remote_frame=True, channel=2
            ),
        ]

        with can.MF4Writer(path) as writer:
            for msg in messages:
                writer(msg)

        with asammdf.MDF(path) as mdf:
            self.assertEqual(
                mdf.get("CAN_DataFrame.BusChannel").samples.tolist(), [1, 2, 3, 1]
            )
            self.assertEqual(mdf.get("CAN_ErrorFrame.BusChannel").samples.tolist(), [2])
            self.assertEqual(
                mdf.get("CAN_RemoteFrame.BusChannel").samples.tolist(), [3]
            )

    def test_writer_extended_id_bit_31(self):
        """
        Test Scope:
            The ID and IDE members that MF4Writer writes.
        Preconditions:
            A data frame, an error frame and a remote frame, each once with the
            standard ID 0x123 and once with the extended ID 0x1ABCDE.
        Events:
            Write the messages with MF4Writer and read the file with asammdf.
        Evaluate:
            In each channel group, the ID of the extended frame has bit 31 set
            and the ID of the standard frame has not; IDE is 0 for the standard
            and 1 for the extended frame. IDE is a 1-bit member of the frame
            structure on bit 31 of the little-endian ID.
        """
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        kinds = ({}, {"is_error_frame": True}, {"is_remote_frame": True})
        with can.MF4Writer(path) as writer:
            for kind in kinds:
                for arbitration_id, is_extended_id in (
                    (0x123, False),
                    (0x1ABCDE, True),
                ):
                    writer(
                        can.Message(
                            arbitration_id=arbitration_id,
                            is_extended_id=is_extended_id,
                            **kind,
                        )
                    )

        with asammdf.MDF(path) as mdf:
            for name in ("CAN_DataFrame", "CAN_ErrorFrame", "CAN_RemoteFrame"):
                self.assertEqual(
                    mdf.get(f"{name}.ID").samples.tolist(), [0x123, 0x801ABCDE]
                )
                self.assertEqual(mdf.get(f"{name}.IDE").samples.tolist(), [0, 1])
                ((group, id_index),) = mdf.whereis(f"{name}.ID")
                ((_, ide_index),) = mdf.whereis(f"{name}.IDE")
                id_ch, ide_ch = (
                    mdf.groups[group].channels[i] for i in (id_index, ide_index)
                )
                self.assertEqual(
                    (ide_ch.byte_offset, ide_ch.bit_offset, ide_ch.bit_count),
                    (id_ch.byte_offset + 3, 7, 1),
                )
                self.assertIn(f"{name}.IDE", mdf.get(name).samples.dtype.names)

    @parameterized.expand(
        [
            ("without_ide", False, [0x123, 0x801ABCDE]),
            ("ide_byte", True, [0x123, 0x1ABCDE]),
        ]
    )
    def test_reader_extended_id(self, _name, ide, can_ids):
        """
        Test Scope:
            MF4Reader with bus events that have no IDE member, and with bus
            events that have IDE as a separate byte.
        Preconditions:
            An MF4 file built with asammdf, with a data frame, an error frame
            and a remote frame group. Without IDE member, each group holds the
            ID 0x123 and the ID 0x801ABCDE (0x1ABCDE with bit 31 set). With an
            IDE byte, each group holds the ID 0x123 with IDE 0 and the ID
            0x1ABCDE with IDE 1, both without bit 31.
        Events:
            Read the file with MF4Reader.
        Evaluate:
            In each group, the first message has the standard ID 0x123 and the
            second the extended ID 0x1ABCDE.
        """
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        source = asammdf.blocks.v4_blocks.SourceInformation(
            source_type=asammdf.Source.SOURCE_BUS,
            bus_type=asammdf.Source.BUS_TYPE_CAN,
        )
        with asammdf.MDF(version="4.10") as mdf:
            for index, (name, full_dtype) in enumerate(
                (
                    ("CAN_DataFrame", mf4.STD_DTYPE),
                    ("CAN_ErrorFrame", mf4.ERR_DTYPE),
                    ("CAN_RemoteFrame", mf4.RTR_DTYPE),
                )
            ):
                dtype = mf4.np.dtype(
                    [(field, full_dtype[field]) for field in full_dtype.names]
                    + ([(f"{name}.IDE", "<u1")] if ide else [])
                )
                samples = mf4.np.zeros(2, dtype=dtype)
                samples[f"{name}.ID"] = can_ids
                if ide:
                    samples[f"{name}.IDE"] = [0, 1]
                mdf.append(
                    asammdf.Signal(
                        name=name,
                        samples=samples,
                        timestamps=mf4.np.array([index, index + 0.5]),
                        source=source,
                    )
                )
            for group in mdf.groups:
                group.channel_group.flags |= (
                    asammdf.blocks.v4_constants.FLAG_CG_BUS_EVENT
                )
            mdf.save(path, overwrite=True)

        with can.MF4Reader(path) as reader:
            ids = [(msg.arbitration_id, msg.is_extended_id) for msg in reader]

        self.assertEqual(ids, [(0x123, False), (0x1ABCDE, True)] * 3)

    def test_reader_error_frame_without_id(self):
        """
        Test Scope:
            MF4Reader with error frames that have no ID member.
        Preconditions:
            An MF4 file built with asammdf, with one error frame group without
            ID and IDE members that holds one frame.
        Events:
            Read the file with MF4Reader.
        Evaluate:
            The reader returns one error frame with the arbitration ID 0.
        """
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        dtype = mf4.np.dtype(
            [
                (field, mf4.ERR_DTYPE[field])
                for field in mf4.ERR_DTYPE.names
                if field != "CAN_ErrorFrame.ID"
            ]
        )
        with asammdf.MDF(version="4.10") as mdf:
            mdf.append(
                asammdf.Signal(
                    name="CAN_ErrorFrame",
                    samples=mf4.np.zeros(1, dtype=dtype),
                    timestamps=mf4.np.array([0.0]),
                    source=asammdf.blocks.v4_blocks.SourceInformation(
                        source_type=asammdf.Source.SOURCE_BUS,
                        bus_type=asammdf.Source.BUS_TYPE_CAN,
                    ),
                )
            )
            mdf.groups[
                0
            ].channel_group.flags |= asammdf.blocks.v4_constants.FLAG_CG_BUS_EVENT
            mdf.save(path, overwrite=True)

        with can.MF4Reader(path) as reader:
            frames = [(msg.is_error_frame, msg.arbitration_id) for msg in reader]

        self.assertEqual(frames, [(True, 0)])

    def test_writer_timestamps(self):
        """
        Test Scope:
            Time stamps that MF4Writer writes and MF4Reader reads back.
        Preconditions:
            A data frame timestamp before the writer is created, whose
            sub-microsecond part rounds up.
        Events:
            Write data frames 0 s, 2 s and 1 s after that timestamp, then error
            frames 1.5 s and 1 s and a remote frame -1 s after it. Read the
            file with asammdf and with MF4Reader.
        Evaluate:
            The start time of the file is the first timestamp, and no master
            time stamp is before it. The master time stamps are 0 s, 2 s and
            2 s for the data frames, 1.5 s for both error frames and 0 s for
            the remote frame. The OriginalTime members have the unit s.
            MF4Reader returns the messages in the order of the master time
            stamps, with their written timestamps.
        """
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        start = 1_700_000_000.0000007
        messages = [can.Message(timestamp=start + offset) for offset in (0, 2, 1)]
        for offset in (1.5, 1):
            messages.append(can.Message(timestamp=start + offset, is_error_frame=True))
        messages.append(can.Message(timestamp=start - 1, is_remote_frame=True))
        with can.MF4Writer(path) as writer:
            for msg in messages:
                writer(msg)

        with asammdf.MDF(path) as mdf:
            self.assertAlmostEqual(mdf.header.start_time.timestamp(), start, delta=1e-6)
            for name, expected in (
                ("CAN_DataFrame", (0, 2, 2)),
                ("CAN_ErrorFrame", (1.5, 1.5)),
                ("CAN_RemoteFrame", (0,)),
            ):
                self.assertEqual(mdf.get(f"{name}.OriginalTime").unit, "s")
                offsets = mdf.get(f"{name}.ID").timestamps.tolist()
                self.assertGreaterEqual(min(offsets), 0.0)
                for exp, actual in zip(expected, offsets, strict=True):
                    self.assertAlmostEqual(exp, actual, delta=1e-6)

        with can.MF4Reader(path) as reader:
            timestamps = [msg.timestamp for msg in reader]
        # The remote frame comes first: its master time stamp is the start time,
        # while the first data frame is the sub-microsecond part after it
        for expected, actual in zip((-1, 0, 1.5, 1, 2, 1), timestamps, strict=True):
            self.assertAlmostEqual(start + expected, actual, delta=1e-6)

    def test_reader_original_time(self):
        """
        Test Scope:
            MF4Reader with bus events that have an OriginalTime member.
        Preconditions:
            An MF4 file built with asammdf, whose OriginalTime values are out of
            order with the master time stamps: a data frame group with master
            time stamps 0 s and 1 s and OriginalTime 0 s and 5 s, an error frame
            group with master time stamp 2 s and OriginalTime -1 s, and a remote
            frame group with master time stamp 3 s and OriginalTime -2 s.
        Events:
            Read the file with MF4Reader.
        Evaluate:
            The messages come in the order of the master time stamps, and each
            timestamp is the start time of the file plus OriginalTime.
        """
        path = Path(self.test_file_name).with_suffix(".mf4")
        self.addCleanup(path.unlink, missing_ok=True)

        std_samples = mf4.np.zeros(2, dtype=mf4.STD_DTYPE)
        std_samples["CAN_DataFrame.OriginalTime"] = [0.0, 5.0]
        err_samples = mf4.np.zeros(1, dtype=mf4.ERR_DTYPE)
        err_samples["CAN_ErrorFrame.OriginalTime"] = [-1.0]
        rtr_samples = mf4.np.zeros(1, dtype=mf4.RTR_DTYPE)
        rtr_samples["CAN_RemoteFrame.OriginalTime"] = [-2.0]

        start = datetime(2024, 1, 1, tzinfo=UTC)
        source = asammdf.blocks.v4_blocks.SourceInformation(
            source_type=asammdf.Source.SOURCE_BUS,
            bus_type=asammdf.Source.BUS_TYPE_CAN,
        )
        with asammdf.MDF(version="4.10") as mdf:
            mdf.header.start_time = start
            for name, samples, timestamps in (
                ("CAN_DataFrame", std_samples, [0.0, 1.0]),
                ("CAN_ErrorFrame", err_samples, [2.0]),
                ("CAN_RemoteFrame", rtr_samples, [3.0]),
            ):
                mdf.append(
                    asammdf.Signal(
                        name=name,
                        samples=samples,
                        timestamps=mf4.np.array(timestamps),
                        source=source,
                    )
                )
            for group in mdf.groups:
                group.channel_group.flags |= (
                    asammdf.blocks.v4_constants.FLAG_CG_BUS_EVENT
                )
            mdf.save(path, overwrite=True)

        with can.MF4Reader(path) as reader:
            timestamps = [msg.timestamp - start.timestamp() for msg in reader]

        self.assertEqual(timestamps, [0.0, 5.0, -1.0, -2.0])

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.MF4Writer,
            can.MF4Reader,
            binary_file=True,
            check_comments=False,
            preserves_channel=False,
            allowed_timestamp_delta=1e-4,
            adds_default_channel=0,
        )


class TestSqliteDatabaseFormat(ReaderWriterTest):
    """Tests can.SqliteWriter and can.SqliteReader"""

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.SqliteWriter,
            can.SqliteReader,
            check_fd=False,
            test_append=True,
            check_comments=False,
            preserves_channel=False,
            adds_default_channel=None,
            assert_file_closed=False,
        )

    @unittest.skip("not implemented")
    def test_file_like_explicit_stop(self):
        pass

    @unittest.skip("not implemented")
    def test_file_like_context_manager(self):
        pass

    def test_read_all(self):
        """
        testing :meth:`can.SqliteReader.read_all` with context manager and path-like object
        """
        # create writer
        print("writing all messages/comments")
        with self.writer_constructor(self.test_file_name) as writer:
            self._write_all(writer)

        # read all written messages
        print("reading all messages")
        with self.reader_constructor(self.test_file_name) as reader:
            read_messages = list(reader.read_all())

        # check if at least the number of messages matches;
        self.assertEqual(
            len(read_messages),
            len(self.original_messages),
            "the number of written messages does not match the number of read messages",
        )

        self.assertMessagesEqual(self.original_messages, read_messages)

    def test_stop_writes_all_buffered_messages(self):
        """Messages beyond a full write buffer are written before stop() returns."""
        count = 3 * can.SqliteWriter.MAX_BUFFER_SIZE_BEFORE_WRITES
        with self.writer_constructor(self.test_file_name) as writer:
            for i in range(count):
                writer.on_message_received(can.Message(timestamp=i, arbitration_id=i))

        with self.reader_constructor(self.test_file_name) as reader:
            self.assertEqual([msg.arbitration_id for msg in reader], list(range(count)))


class TestPrinter(unittest.TestCase):
    """Tests that can.Printer does not crash.

    TODO test append mode
    """

    messages = (
        TEST_MESSAGES_BASE
        + TEST_MESSAGES_REMOTE_FRAMES
        + TEST_MESSAGES_ERROR_FRAMES
        + TEST_MESSAGES_CAN_FD
    )

    def test_not_crashes_with_stdout(self):
        with can.Printer() as printer:
            for message in self.messages:
                printer(message)

    def test_not_crashes_with_file(self):
        with tempfile.NamedTemporaryFile("w") as temp_file:
            with can.Printer(temp_file) as printer:
                for message in self.messages:
                    printer(message)

    def test_uses_current_stdout(self):
        previous_stdout = sys.stdout
        buffer = StringIO()
        with patch.object(sys, "stdout", buffer):
            printer = can.Printer()
            self.assertIs(printer.file, buffer)
            printer(can.Message(arbitration_id=0x123, data=b"\x01"))
            printer.stop()
        self.assertFalse(previous_stdout.closed)
        self.assertFalse(buffer.closed)
        self.assertIn("ID: 00000123", buffer.getvalue())


class TestTrcFileFormatBase(ReaderWriterTest):
    """
    Base class for Tests with can.TRCWriter and can.TRCReader

    .. note::
        This class is prevented from being executed as a test
        case itself by a *del* statement in at the end of the file.
    """

    supports_fd = True

    def _setup_instance(self):
        super()._setup_instance_helper(
            can.TRCWriter,
            can.TRCReader,
            check_remote_frames=True,
            check_error_frames=False,
            check_fd=self.supports_fd,
            check_comments=False,
            preserves_channel=False,
            allowed_timestamp_delta=0.001,
            adds_default_channel=0,
        )

    def _read_log_file(self, filename, **kwargs):
        logfile = os.path.join(os.path.dirname(__file__), "data", filename)
        with can.TRCReader(logfile, **kwargs) as reader:
            return list(reader)


class TestTrcFileFormatGen(TestTrcFileFormatBase):
    """Generic tests for can.TRCWriter and can.TRCReader with different file versions"""

    def test_fd_and_remote_frame_types(self):
        messages = [
            can.Message(is_fd=True, data=bytes(12)),
            can.Message(is_fd=True, bitrate_switch=True, data=bytes(64)),
            can.Message(
                is_fd=True,
                bitrate_switch=True,
                error_state_indicator=True,
                data=bytes(8),
            ),
            can.Message(is_fd=True, error_state_indicator=True, data=bytes(8)),
            can.Message(is_remote_frame=True, dlc=4),
        ]
        with can.TRCWriter(self.test_file_name) as writer:
            for msg in messages:
                writer.on_message_received(msg)

        with open(self.test_file_name, encoding="utf-8") as file:
            rows = [line.split() for line in file if not line.startswith(";")]
        self.assertEqual([row[2] for row in rows], ["FD", "FB", "BI", "FE", "RR"])
        # CAN FD rows hold the data length code, not the number of bytes
        self.assertEqual([row[7] for row in rows], ["9", "15", "8", "8", "4"])
        # a remote frame row has no data column
        self.assertEqual(len(rows[-1]), 8)

    def test_can_message(self):
        start_time = 1506809173.191  # 30.09.2017 22:06:13.191.000 as timestamp
        expected_messages = [
            can.Message(
                timestamp=start_time + 2.5010,
                arbitration_id=0xC8,
                is_extended_id=False,
                is_rx=False,
                channel=1,
                dlc=8,
                data=[9, 8, 7, 6, 5, 4, 3, 2],
            ),
            can.Message(
                timestamp=start_time + 17.876708,
                arbitration_id=0x6F9,
                is_extended_id=False,
                channel=0,
                dlc=0x8,
                data=[5, 0xC, 0, 0, 0, 0, 0, 0],
            ),
        ]
        actual = self._read_log_file("test_CanMessage.trc")
        self.assertMessagesEqual(actual, expected_messages)
        self.assertEqual([msg.channel for msg in actual], [1, 0])

    @parameterized.expand(
        [
            ("V1_0", "test_CanMessage_V1_0_BUS1.trc", False),
            ("V1_1", "test_CanMessage_V1_1.trc", True),
            ("V1_3", "test_CanMessage_V1_3.trc", True),
            ("V2_0", "test_CanMessage_V2_0_BUS1.trc", True),
            ("V2_1", "test_CanMessage_V2_1.trc", True),
        ]
    )
    def test_can_message_versions(self, name, filename, is_rx_support):
        with self.subTest(name):
            if name == "V1_0":
                # Version 1.0 does not support start time
                start_time = 0
            else:
                start_time = (
                    1639837687.062001  # 18.12.2021 14:28:07.062.001 as timestamp
                )

            def msg_std(timestamp):
                msg = can.Message(
                    timestamp=timestamp + start_time,
                    arbitration_id=0x000,
                    is_extended_id=False,
                    channel=0,
                    dlc=8,
                    data=[0, 0, 0, 0, 0, 0, 0, 0],
                )
                if is_rx_support:
                    msg.is_rx = False
                return msg

            def msg_ext(timestamp):
                msg = can.Message(
                    timestamp=timestamp + start_time,
                    arbitration_id=0x100,
                    is_extended_id=True,
                    channel=0,
                    dlc=8,
                    data=[0, 0, 0, 0, 0, 0, 0, 0],
                )
                if is_rx_support:
                    msg.is_rx = False
                return msg

            def msg_rtr(timestamp):
                msg = can.Message(
                    timestamp=timestamp + start_time,
                    arbitration_id=0x704,
                    is_extended_id=False,
                    is_remote_frame=True,
                    channel=0,
                    dlc=1,
                    data=[],
                )
                if is_rx_support:
                    msg.is_rx = True
                return msg

            expected_messages = [
                msg_ext(17.5354),
                msg_ext(17.7003),
                msg_ext(17.8738),
                msg_std(19.2954),
                msg_std(19.5006),
                msg_std(19.7052),
                msg_ext(20.5927),
                msg_ext(20.7986),
                msg_ext(20.9560),
                msg_ext(21.0971),
                msg_rtr(48.9376),
            ]
            actual = self._read_log_file(filename)
            self.assertMessagesEqual(actual, expected_messages)
            self.assertEqual(
                [msg.channel for msg in actual],
                [msg.channel for msg in expected_messages],
            )

    @parameterized.expand(
        [
            ("FD", False, False),
            ("FB", True, False),
            ("FE", False, True),
            ("BI", True, True),
        ]
    )
    def test_v2_fd_flags(self, type_, brs, esi):
        trace = StringIO(
            ";$FILEVERSION=2.1\n"
            ";$STARTTIME=44548.0\n"
            ";$COLUMNS=N,O,T,B,I,d,R,L,D\n"
            f"1 0.000 {type_} 1 0123 Rx - 8 00 01 02 03 04 05 06 07\n"
        )
        with can.TRCReader(trace) as reader:
            (msg,) = list(reader)
        self.assertTrue(msg.is_fd)
        self.assertEqual(msg.bitrate_switch, brs)
        self.assertEqual(msg.error_state_indicator, esi)

    @parameterized.expand(
        [
            ("2.0", "l", "FD 0123 Rx 12", 12),
            ("2.0", "L", "FB 0123 Rx 9", 12),
            ("2.1", "l", "FE 0123 Rx 64", 64),
            ("2.1", "L", "BI 0123 Rx 15", 64),
            ("2.1", "R,l", "DT 18FF0034 Rx FF 80", 80),  # J1939
            ("2.1", "R,L", "DT 18FF0034 Rx FF 80", 80),
        ]
    )
    def test_v2_payload_length(self, version, columns, fields, length):
        payload = bytes(range(length))
        trace = StringIO(
            f";$FILEVERSION={version}\n"
            ";$STARTTIME=44548.0\n"
            f";$COLUMNS=N,O,T,I,d,{columns},D\n"
            f"1 0.000 {fields} {payload.hex(' ')}\n"
        )
        with can.TRCReader(trace) as reader:
            (msg,) = list(reader)

        self.assertEqual(msg.dlc, length)
        self.assertEqual(msg.data, payload)

    @parameterized.expand(
        [
            ("1.3", "1 0.000 0 Rx 0123 - 1 AA", None),
            ("2.1", "1 0.000 DT 0 0123 Rx - 1 AA", None),
        ]
    )
    def test_bus_number_to_channel(self, version, line, channel):
        columns = ";$COLUMNS=N,O,T,B,I,d,R,L,D\n" if version == "2.1" else ""
        trace = StringIO(
            f";$FILEVERSION={version}\n;$STARTTIME=44548.0\n{columns}{line}\n"
        )
        with can.TRCReader(trace) as reader:
            (msg,) = list(reader)

        self.assertEqual(msg.channel, channel)

    def test_not_supported_version(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            with self.assertRaises(NotImplementedError):
                writer = can.TRCWriter(f)
                writer.file_version = can.TRCFileVersion.UNKNOWN
                writer.on_message_received(can.Message())

    def test_write_skipped_first_message(self):
        # $STARTTIME comes from the first written message, so the offsets
        # must too, not from a skipped error frame before it.
        msg = can.Message(timestamp=105.0, arbitration_id=0x123, data=b"h")
        with can.TRCWriter(self.test_file_name) as writer:
            writer.on_message_received(
                can.Message(timestamp=100.0, is_error_frame=True)
            )
            writer.on_message_received(msg)

        with can.TRCReader(self.test_file_name) as reader:
            (read_msg,) = list(reader)
        self.assertAlmostEqual(read_msg.timestamp, msg.timestamp, delta=0.001)


class TestTrcFileFormatV1_0(TestTrcFileFormatBase):
    """Tests can.TRCWriter and can.TRCReader with file version 1.0"""

    supports_fd = False

    @staticmethod
    def Writer(filename):
        writer = can.TRCWriter(filename)
        writer.file_version = can.TRCFileVersion.V1_0
        return writer

    def _setup_instance(self):
        super()._setup_instance()
        self.writer_constructor = TestTrcFileFormatV1_0.Writer

    def test_fd_frames_are_skipped(self):
        with self.Writer(self.test_file_name) as writer:
            writer(can.Message(is_fd=True, data=bytes(12)))
            writer(can.Message(data=[1]))
        with can.TRCReader(self.test_file_name) as reader:
            self.assertEqual([bytes(msg.data) for msg in reader], [b"\x01"])


# this excludes the base class from being executed as a test case itself
del ReaderWriterTest
del TestTrcFileFormatBase


if __name__ == "__main__":
    unittest.main()
