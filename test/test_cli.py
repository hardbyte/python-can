import argparse
import unittest
from unittest.mock import patch

import can
from can.cli import add_bus_arguments, create_bus_from_namespace


class TestCliUtils(unittest.TestCase):
    def test_add_bus_arguments(self):
        parser = argparse.ArgumentParser()
        add_bus_arguments(parser, filter_arg=True, prefix="test")

        parsed_args = parser.parse_args(
            [
                "--test-channel",
                "0",
                "--test-interface",
                "vector",
                "--test-timing",
                "f_clock=8000000",
                "brp=4",
                "tseg1=11",
                "tseg2=4",
                "sjw=2",
                "nof_samples=3",
                "--test-filter",
                "100:7FF",
                "200~7F0",
                "--test-bus-kwargs",
                "app_name=MyApp",
                "serial=1234",
            ]
        )

        self.assertNotIn("channel", parsed_args)
        self.assertNotIn("test_bitrate", parsed_args)
        self.assertNotIn("test_data_bitrate", parsed_args)
        self.assertNotIn("test_fd", parsed_args)

        self.assertEqual(parsed_args.test_channel, "0")
        self.assertEqual(parsed_args.test_interface, "vector")
        self.assertEqual(parsed_args.test_timing.f_clock, 8000000)
        self.assertEqual(parsed_args.test_timing.brp, 4)
        self.assertEqual(parsed_args.test_timing.tseg1, 11)
        self.assertEqual(parsed_args.test_timing.tseg2, 4)
        self.assertEqual(parsed_args.test_timing.sjw, 2)
        self.assertEqual(parsed_args.test_timing.nof_samples, 3)
        self.assertEqual(len(parsed_args.test_can_filters), 2)
        self.assertEqual(parsed_args.test_can_filters[0]["can_id"], 0x100)
        self.assertEqual(parsed_args.test_can_filters[0]["can_mask"], 0x7FF)
        self.assertEqual(parsed_args.test_can_filters[1]["can_id"], 0x200 | 0x20000000)
        self.assertEqual(parsed_args.test_can_filters[1]["can_mask"], 0x7F0)
        self.assertEqual(parsed_args.test_bus_kwargs["app_name"], "MyApp")
        self.assertEqual(parsed_args.test_bus_kwargs["serial"], 1234)

    def test_add_bus_arguments_no_prefix(self):
        parser = argparse.ArgumentParser()
        add_bus_arguments(parser, filter_arg=True)

        parsed_args = parser.parse_args(
            [
                "--channel",
                "0",
                "--interface",
                "vector",
                "--timing",
                "f_clock=8000000",
                "brp=4",
                "tseg1=11",
                "tseg2=4",
                "sjw=2",
                "nof_samples=3",
                "--filter",
                "100:7FF",
                "200~7F0",
                "--bus-kwargs",
                "app_name=MyApp",
                "serial=1234",
            ]
        )

        self.assertEqual(parsed_args.channel, "0")
        self.assertEqual(parsed_args.interface, "vector")
        self.assertEqual(parsed_args.timing.f_clock, 8000000)
        self.assertEqual(parsed_args.timing.brp, 4)
        self.assertEqual(parsed_args.timing.tseg1, 11)
        self.assertEqual(parsed_args.timing.tseg2, 4)
        self.assertEqual(parsed_args.timing.sjw, 2)
        self.assertEqual(parsed_args.timing.nof_samples, 3)
        self.assertEqual(len(parsed_args.can_filters), 2)
        self.assertEqual(parsed_args.can_filters[0]["can_id"], 0x100)
        self.assertEqual(parsed_args.can_filters[0]["can_mask"], 0x7FF)
        self.assertEqual(parsed_args.can_filters[1]["can_id"], 0x200 | 0x20000000)
        self.assertEqual(parsed_args.can_filters[1]["can_mask"], 0x7F0)
        self.assertEqual(parsed_args.bus_kwargs["app_name"], "MyApp")
        self.assertEqual(parsed_args.bus_kwargs["serial"], 1234)

    @patch("can.Bus")
    def test_listen_only_argument(self, mock_bus):
        """
        Test Scope:
            The --listen-only and --no-listen-only arguments, with and without
            prefix.
        Preconditions:
            A mocked can.Bus and a parser with listen_only_arg=True.
        Events:
            Parse --listen-only, --test-listen-only, --no-listen-only and
            --no-test-listen-only and create a bus from each namespace.
        Evaluate:
            The buses are created with listen_only=True for the positive and
            listen_only=False for the negative flags.
        """
        for prefix, flag, expected in (
            (None, "--listen-only", True),
            ("test", "--test-listen-only", True),
            (None, "--no-listen-only", False),
            ("test", "--no-test-listen-only", False),
        ):
            mock_bus.reset_mock()
            parser = argparse.ArgumentParser()
            add_bus_arguments(parser, listen_only_arg=True, prefix=prefix)

            namespace = parser.parse_args([flag])
            create_bus_from_namespace(namespace, prefix=prefix)

            self.assertIs(mock_bus.call_args.kwargs["listen_only"], expected)

    @patch("can.Bus")
    def test_create_bus_from_namespace(self, mock_bus):
        namespace = argparse.Namespace(
            test_channel="vcan0",
            test_interface="virtual",
            test_bitrate=500000,
            test_data_bitrate=2000000,
            test_fd=True,
            test_can_filters=[{"can_id": 0x100, "can_mask": 0x7FF}],
            test_bus_kwargs={"app_name": "MyApp", "serial": 1234},
        )

        create_bus_from_namespace(namespace, prefix="test")

        mock_bus.assert_called_once_with(
            channel="vcan0",
            interface="virtual",
            bitrate=500000,
            data_bitrate=2000000,
            fd=True,
            can_filters=[{"can_id": 0x100, "can_mask": 0x7FF}],
            app_name="MyApp",
            serial=1234,
            single_handle=True,
        )

    @patch("can.Bus")
    def test_create_bus_from_namespace_no_prefix(self, mock_bus):
        namespace = argparse.Namespace(
            channel="vcan0",
            interface="virtual",
            bitrate=500000,
            data_bitrate=2000000,
            fd=True,
            can_filters=[{"can_id": 0x100, "can_mask": 0x7FF}],
            bus_kwargs={"app_name": "MyApp", "serial": 1234},
        )

        create_bus_from_namespace(namespace)

        mock_bus.assert_called_once_with(
            channel="vcan0",
            interface="virtual",
            bitrate=500000,
            data_bitrate=2000000,
            fd=True,
            can_filters=[{"can_id": 0x100, "can_mask": 0x7FF}],
            app_name="MyApp",
            serial=1234,
            single_handle=True,
        )


if __name__ == "__main__":
    unittest.main()


class TestInvertedFilters(unittest.TestCase):
    """``<can_id>~<can_mask>`` is encoded with ``CAN_INV_FILTER``, which only
    SocketCAN understands."""

    @staticmethod
    def _parse(interface, *filters):
        parser = argparse.ArgumentParser()
        add_bus_arguments(parser, filter_arg=True)
        return parser.parse_args(["-i", interface, "--filter", *filters])

    def test_mask_keeps_all_bits_but_error_flag(self):
        namespace = self._parse("socketcan", "123~7FF", "123~200007FF")

        for can_filter in namespace.can_filters:
            self.assertEqual(can_filter["can_id"], 0x123 | 0x20000000)
            self.assertEqual(can_filter["can_mask"], 0x7FF)

    @patch("can.Bus")
    def test_socketcan_gets_inverted_filter(self, mock_bus):
        namespace = self._parse("socketcan", "100:7FF", "123~7FF")

        create_bus_from_namespace(namespace)

        self.assertEqual(
            mock_bus.call_args.kwargs["can_filters"],
            [
                {"can_id": 0x100, "can_mask": 0x7FF},
                {"can_id": 0x123 | 0x20000000, "can_mask": 0x7FF},
            ],
        )

    @patch("can.Bus")
    def test_other_interface_ignores_inverted_filter(self, mock_bus):
        namespace = self._parse("virtual", "100:7FF", "123~7FF")

        with self.assertLogs("can", level="WARNING") as logs:
            create_bus_from_namespace(namespace)

        self.assertIn("only supported by the socketcan interface", logs.output[0])
        self.assertEqual(
            mock_bus.call_args.kwargs["can_filters"],
            [
                {"can_id": 0x100, "can_mask": 0x7FF},
                {"can_id": 0x123 | 0x20000000, "can_mask": 0},
            ],
        )

    @patch("can.Bus")
    def test_interface_from_config_is_used(self, mock_bus):
        namespace = argparse.Namespace(
            can_filters=[{"can_id": 0x20000123, "can_mask": 0x7FF}]
        )

        with patch.dict("os.environ", {"CAN_INTERFACE": "socketcan"}):
            create_bus_from_namespace(namespace)
        self.assertEqual(mock_bus.call_args.kwargs["can_filters"][0]["can_mask"], 0x7FF)

        with (
            patch.dict("os.environ", {"CAN_INTERFACE": "virtual"}),
            self.assertLogs("can", level="WARNING"),
        ):
            create_bus_from_namespace(namespace)
        self.assertEqual(mock_bus.call_args.kwargs["can_filters"][0]["can_mask"], 0)

    def test_virtual_bus_is_not_narrowed_to_excluded_id(self):
        namespace = self._parse("virtual", "123~7FF")
        namespace.channel = "inverted_filter_test"

        with (
            self.assertLogs("can", level="WARNING"),
            create_bus_from_namespace(namespace) as receiver,
            can.Bus("inverted_filter_test", interface="virtual") as sender,
        ):
            for arbitration_id in (0x123, 0x456):
                sender.send(
                    can.Message(arbitration_id=arbitration_id, is_extended_id=False)
                )

            received = {
                receiver.recv(timeout=1).arbitration_id,
                receiver.recv(timeout=1).arbitration_id,
            }

        self.assertEqual(received, {0x123, 0x456})
