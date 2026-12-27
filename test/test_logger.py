#!/usr/bin/env python

"""
This module tests the functions inside of logger.py
"""

import gzip
import os
import runpy
import signal
import sys
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest import mock
from unittest.mock import Mock

import pytest

import can
import can.cli
import can.logger


@pytest.mark.parametrize(
    ("factory", "options"),
    [(can.Logger, {"timestamps_format": "invalid"}), (can.LogReader, {"base": "invalid"})],
)
def test_close_gzip_on_constructor_error(factory, options):
    with mock.patch("gzip.open", return_value=StringIO()) as opener:
        with pytest.raises(ValueError):
            factory("example.asc.gz", **options)
        assert opener.return_value.closed


def test_gzip_stream_ownership(tmp_path):
    path = tmp_path / "roundtrip.log.gz"
    with can.Logger(path) as writer:
        writer(can.Message(arbitration_id=0x123, is_extended_id=False, data=[42]))
    with can.LogReader(path) as reader:
        [message] = reader
    assert message.arbitration_id == 0x123
    assert message.data == b"\x2a"


class TestLoggerScriptModule(unittest.TestCase):
    def setUp(self) -> None:
        # Patch VirtualBus object
        patcher_virtual_bus = mock.patch("can.interfaces.virtual.VirtualBus", spec=True)
        self.MockVirtualBus = patcher_virtual_bus.start()
        self.addCleanup(patcher_virtual_bus.stop)
        self.mock_virtual_bus = self.MockVirtualBus.return_value
        self.mock_virtual_bus.shutdown = Mock()

        # Patch Logger object
        patcher_logger = mock.patch("can.logger.Logger", spec=True)
        self.MockLogger = patcher_logger.start()
        self.addCleanup(patcher_logger.stop)
        self.mock_logger = self.MockLogger.return_value
        self.mock_logger.stop = Mock()

        self.MockLoggerUse = self.MockLogger
        self.loggerToUse = self.mock_logger

        # Patch SizedRotatingLogger object
        patcher_logger_sized = mock.patch("can.logger.SizedRotatingLogger", spec=True)
        self.MockLoggerSized = patcher_logger_sized.start()
        self.addCleanup(patcher_logger_sized.stop)
        self.mock_logger_sized = self.MockLoggerSized.return_value
        self.mock_logger_sized.stop = Mock()

        self.testmsg = can.Message(
            arbitration_id=0xC0FFEE, data=[0, 25, 0, 1, 3, 1, 4, 1], is_extended_id=True
        )

        self.baseargs = [sys.argv[0], "-i", "virtual"]

    def assertSuccessfullCleanup(self):
        self.MockVirtualBus.assert_called_once()
        self.mock_virtual_bus.shutdown.assert_called_once()

        self.MockLoggerUse.assert_called_once()
        self.loggerToUse.stop.assert_called_once()

    def test_log_virtual(self):
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])

        sys.argv = self.baseargs
        can.logger.main()
        self.assertSuccessfullCleanup()
        self.mock_logger.assert_called_once()

    def test_log_virtual_active(self):
        """
        Test Scope:
            The deprecated --active argument of the logger script.
        Preconditions:
            A mocked can.Bus returning a mocked bus, and a mocked logger.
        Events:
            Run the logger with --active.
        Evaluate:
            A DeprecationWarning is emitted, can.Bus is called with
            listen_only=False, and the bus and the logger are stopped.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])

        sys.argv = self.baseargs + ["--active"]
        with (
            mock.patch("can.Bus", return_value=self.mock_virtual_bus) as bus_factory,
            self.assertWarns(DeprecationWarning),
        ):
            can.logger.main()
        self.assertIs(bus_factory.call_args.kwargs["listen_only"], False)
        self.mock_virtual_bus.shutdown.assert_called_once()
        self.loggerToUse.stop.assert_called_once()

    def test_log_virtual_passive(self):
        """
        Test Scope:
            The deprecated --passive argument of the logger script.
        Preconditions:
            A mocked virtual bus and logger.
        Events:
            Run the logger with --passive.
        Evaluate:
            A DeprecationWarning is emitted and the bus is created in
            listen-only mode.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])

        sys.argv = self.baseargs + ["--passive"]
        with self.assertWarns(DeprecationWarning):
            can.logger.main()
        self.assertSuccessfullCleanup()
        self.mock_logger.assert_called_once()
        self.assertIs(self.MockVirtualBus.call_args.kwargs["listen_only"], True)

    def test_passive_deprecation_points_at_script(self):
        """
        Test Scope:
            Source location of the DeprecationWarning for --passive when the
            logger script runs as __main__.
        Preconditions:
            A mocked virtual bus whose recv raises KeyboardInterrupt, and a
            mocked logger.
        Events:
            Run the can.logger module as __main__ with --passive.
        Evaluate:
            The DeprecationWarning is attributed to can/logger.py.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=KeyboardInterrupt)

        sys.argv = [*self.baseargs, "--passive"]
        with (
            mock.patch("can.Logger", self.MockLogger),
            warnings.catch_warnings(),
            self.assertWarns(DeprecationWarning) as warning,
        ):
            # runpy warns that can.logger is already imported
            warnings.simplefilter("ignore", RuntimeWarning)
            runpy.run_module("can.logger", run_name="__main__", alter_sys=True)
        self.assertEqual(warning.filename, can.logger.__file__)

    def test_state_not_allowed_with_contradicting_listen_only(self):
        """
        Test Scope:
            Combining the deprecated --active and --passive arguments with a
            contradicting --listen-only or --no-listen-only.
        Preconditions:
            A mocked virtual bus whose recv raises KeyboardInterrupt.
        Events:
            Run the logger with --active and --listen-only, then with
            --passive and --no-listen-only.
        Evaluate:
            The logger exits with a usage error and no bus is created.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=KeyboardInterrupt)
        for args in (["--active", "--listen-only"], ["--passive", "--no-listen-only"]):
            with self.subTest(args=args):
                sys.argv = self.baseargs + args
                with (
                    self.assertRaises(SystemExit) as exit_info,
                    mock.patch("sys.stderr"),
                ):
                    can.logger.main()
                self.assertEqual(exit_info.exception.code, 2)
                self.MockVirtualBus.assert_not_called()

    def test_log_virtual_with_config(self):
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])

        sys.argv = self.baseargs + [
            "--bitrate",
            "250000",
            "--fd",
            "--data-bitrate",
            "2000000",
        ]
        can.logger.main()
        self.assertSuccessfullCleanup()
        self.mock_logger.assert_called_once()

    def test_log_virtual_sizedlogger(self):
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])
        self.MockLoggerUse = self.MockLoggerSized
        self.loggerToUse = self.mock_logger_sized

        sys.argv = self.baseargs + ["--file_size", "1000000"]
        can.logger.main()
        self.assertSuccessfullCleanup()
        self.mock_logger_sized.assert_called_once()

    def test_sigterm_stops_logger(self):
        """
        Test Scope:
            Stopping the logger script with SIGTERM, as systemd does.
        Preconditions:
            The default SIGTERM disposition, a mocked virtual bus whose recv
            returns a message and then raises SIGTERM in the process, and a
            mocked logger.
        Events:
            Run the logger script.
        Evaluate:
            main() returns, the bus is shut down, the logger is stopped, and
            the default SIGTERM disposition is restored.
        """

        def recv(timeout):
            if self.mock_logger.call_count:
                # raising SIGTERM with the default disposition would kill pytest
                self.assertIsNot(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
                signal.raise_signal(signal.SIGTERM)
            return self.testmsg

        self.mock_virtual_bus.recv = Mock(side_effect=recv)
        self.addCleanup(
            signal.signal,
            signal.SIGTERM,
            signal.signal(signal.SIGTERM, signal.SIG_DFL),
        )

        sys.argv = self.baseargs
        can.logger.main()
        self.assertSuccessfullCleanup()
        self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_sigterm_keeps_installed_handler(self):
        """
        Test Scope:
            Running the logger script while a SIGTERM handler is installed.
        Preconditions:
            A SIGTERM handler that records its calls, a mocked virtual bus
            whose recv raises SIGTERM in the process on the first call and
            KeyboardInterrupt on the second, and a mocked logger.
        Events:
            Run the logger script.
        Evaluate:
            The installed handler is called once, the bus is shut down, the
            logger is stopped, and the installed handler is still set.
        """
        handled = []

        def handler(signum, frame):
            handled.append(signum)

        def recv(timeout):
            if self.mock_virtual_bus.recv.call_count > 1:
                raise KeyboardInterrupt
            signal.raise_signal(signal.SIGTERM)

        self.mock_virtual_bus.recv = Mock(side_effect=recv)
        self.addCleanup(
            signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, handler)
        )

        sys.argv = self.baseargs
        can.logger.main()
        self.assertEqual(handled, [signal.SIGTERM])
        self.assertSuccessfullCleanup()
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)

    def test_log_virtual_in_thread(self):
        """
        Test Scope:
            Running the logger script in a thread other than the main thread.
        Preconditions:
            A mocked virtual bus whose recv returns a message and then raises
            KeyboardInterrupt, and a mocked logger.
        Events:
            Run the logger script in a new thread.
        Evaluate:
            main() raises no exception, the bus is shut down, and the logger
            is stopped.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])

        sys.argv = self.baseargs
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(can.logger.main).result()
        self.assertSuccessfullCleanup()

    def test_parse_logger_args(self):
        args = self.baseargs + [
            "--bitrate",
            "250000",
            "--fd",
            "--data-bitrate",
            "2000000",
            "--receive-own-messages=True",
        ]
        results, additional_config = can.logger._parse_logger_args(args[1:])
        assert results.interface == "virtual"
        assert results.bitrate == 250_000
        assert results.fd is True
        assert results.data_bitrate == 2_000_000
        assert additional_config["receive_own_messages"] is True

    def test_parse_can_filters(self):
        expected_can_filters = [{"can_id": 0x100, "can_mask": 0x7FC}]
        results, additional_config = can.logger._parse_logger_args(
            ["--filter", "100:7FC", "--bitrate", "250000"]
        )
        assert results.can_filters == expected_can_filters

    def test_parse_can_filters_list(self):
        expected_can_filters = [
            {"can_id": 0x100, "can_mask": 0x7FC},
            {"can_id": 0x200, "can_mask": 0x7F0},
        ]
        results, additional_config = can.logger._parse_logger_args(
            ["--filter", "100:7FC", "200:7F0", "--bitrate", "250000"]
        )
        assert results.can_filters == expected_can_filters

    def test_parse_timing(self) -> None:
        can20_args = self.baseargs + [
            "--timing",
            "f_clock=8_000_000",
            "tseg1=5",
            "tseg2=2",
            "sjw=2",
            "brp=2",
            "nof_samples=1",
            "--app-name=CANalyzer",
        ]
        results, additional_config = can.logger._parse_logger_args(can20_args[1:])
        assert results.timing == can.BitTiming(
            f_clock=8_000_000, brp=2, tseg1=5, tseg2=2, sjw=2, nof_samples=1
        )
        assert additional_config["app_name"] == "CANalyzer"

        canfd_args = self.baseargs + [
            "--timing",
            "f_clock=80_000_000",
            "nom_tseg1=119",
            "nom_tseg2=40",
            "nom_sjw=40",
            "nom_brp=1",
            "data_tseg1=29",
            "data_tseg2=10",
            "data_sjw=10",
            "data_brp=1",
            "--app-name=CANalyzer",
        ]
        results, additional_config = can.logger._parse_logger_args(canfd_args[1:])
        assert results.timing == can.BitTimingFd(
            f_clock=80_000_000,
            nom_brp=1,
            nom_tseg1=119,
            nom_tseg2=40,
            nom_sjw=40,
            data_brp=1,
            data_tseg1=29,
            data_tseg2=10,
            data_sjw=10,
        )
        assert additional_config["app_name"] == "CANalyzer"

        # remove f_clock parameter, parsing should fail
        incomplete_args = self.baseargs + [
            "--timing",
            "tseg1=5",
            "tseg2=2",
            "sjw=2",
            "brp=2",
            "nof_samples=1",
            "--app-name=CANalyzer",
        ]
        with self.assertRaises(SystemExit):
            can.logger._parse_logger_args(incomplete_args[1:])

    def test_parse_additional_config(self):
        unknown_args = [
            "--app-name=CANalyzer",
            "--serial=5555",
            "--receive-own-messages=True",
            "--false-boolean=False",
            "--offset=1.5",
            "--tseg1-abr=127",
        ]
        parsed_args = can.cli._parse_additional_config(unknown_args)

        assert "app_name" in parsed_args
        assert parsed_args["app_name"] == "CANalyzer"

        assert "serial" in parsed_args
        assert parsed_args["serial"] == 5555

        assert "receive_own_messages" in parsed_args
        assert (
            isinstance(parsed_args["receive_own_messages"], bool)
            and parsed_args["receive_own_messages"] is True
        )

        assert "false_boolean" in parsed_args
        assert (
            isinstance(parsed_args["false_boolean"], bool)
            and parsed_args["false_boolean"] is False
        )

        assert "offset" in parsed_args
        assert parsed_args["offset"] == 1.5

        assert "tseg1_abr" in parsed_args
        assert parsed_args["tseg1_abr"] == 127

        with pytest.raises(ValueError):
            can.cli._parse_additional_config(["--wrong-format"])

        with pytest.raises(ValueError):
            can.cli._parse_additional_config(["-wrongformat=value"])

        with pytest.raises(ValueError):
            can.cli._parse_additional_config(["--wrongformat=value1 value2"])

        with pytest.raises(ValueError):
            can.cli._parse_additional_config(["wrongformat="])


class TestLoggerCompressedFile(unittest.TestCase):
    def setUp(self) -> None:
        # Patch VirtualBus object
        self.patcher_virtual_bus = mock.patch(
            "can.interfaces.virtual.VirtualBus", spec=True
        )
        self.MockVirtualBus = self.patcher_virtual_bus.start()
        self.mock_virtual_bus = self.MockVirtualBus.return_value

        self.testmsg = can.Message(
            arbitration_id=0xC0FFEE, data=[0, 25, 0, 1, 3, 1, 4, 1], is_extended_id=True
        )
        self.baseargs = [sys.argv[0], "-i", "virtual"]

        self.testfile = open("coffee.log.gz", "w+")

    def test_compressed_logfile(self):
        """
        Basic test to verify Logger is able to write gzip files.
        """
        self.mock_virtual_bus.recv = Mock(side_effect=[self.testmsg, KeyboardInterrupt])
        sys.argv = self.baseargs + ["--file_name", self.testfile.name]
        can.logger.main()
        with gzip.open(self.testfile.name, "rt") as testlog:
            last_line = testlog.readlines()[-1]

        self.assertEqual(last_line, "(0.000000) vcan0 00C0FFEE#0019000103010401 R\n")

    def tearDown(self) -> None:
        self.testfile.close()
        os.remove(self.testfile.name)
        self.patcher_virtual_bus.stop()


if __name__ == "__main__":
    unittest.main()
