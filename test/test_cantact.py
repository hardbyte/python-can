#!/usr/bin/env python

"""
Tests for CANtact interfaces
"""

import unittest
from unittest.mock import patch

import can
from can.interfaces import cantact


class CantactTest(unittest.TestCase):
    def test_bus_creation(self):
        """
        Test Scope:
            Creation of a CANtact bus with default arguments.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a bus without listen_only.
        Evaluate:
            The bus uses classic CAN, the bitrate is set, the channel is
            enabled and started, and the monitor mode is left unchanged.
        """
        cantact.MockInterface.set_monitor.reset_mock()
        bus = can.Bus(channel=0, interface="cantact", _testing=True)
        self.assertIsInstance(bus, cantact.CantactBus)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_20)

        cantact.MockInterface.set_bitrate.assert_called()
        cantact.MockInterface.set_bit_timing.assert_not_called()
        cantact.MockInterface.set_enabled.assert_called()
        cantact.MockInterface.set_monitor.assert_not_called()
        cantact.MockInterface.start.assert_called()

    def test_bus_creation_bittiming(self):
        """
        Test Scope:
            Creation of a CANtact bus with a custom bit timing.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a bus with a BitTiming instance.
        Evaluate:
            The bus uses classic CAN, the bit timing is set instead of the
            bitrate, and the channel is enabled and started.
        """
        cantact.MockInterface.set_bitrate.reset_mock()

        bt = can.BitTiming(f_clock=24_000_000, brp=3, tseg1=13, tseg2=2, sjw=1)
        bus = can.Bus(channel=0, interface="cantact", timing=bt, _testing=True)

        self.assertIsInstance(bus, cantact.CantactBus)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_20)

        cantact.MockInterface.set_bitrate.assert_not_called()
        cantact.MockInterface.set_bit_timing.assert_called()
        cantact.MockInterface.set_enabled.assert_called()
        cantact.MockInterface.start.assert_called()

    def test_transmit(self):
        bus = can.Bus(channel=0, interface="cantact", _testing=True)
        msg = can.Message(
            arbitration_id=0xC0FFEF, data=[1, 2, 3, 4, 5, 6, 7, 8], is_extended_id=True
        )
        bus.send(msg)
        cantact.MockInterface.send.assert_called()

    def test_recv(self):
        bus = can.Bus(channel=0, interface="cantact", _testing=True)
        frame = bus.recv(timeout=0.5)
        cantact.MockInterface.recv.assert_called()
        self.assertIsInstance(frame, can.Message)

    def test_recv_timeout(self):
        bus = can.Bus(channel=0, interface="cantact", _testing=True)
        frame = bus.recv(timeout=0.0)
        cantact.MockInterface.recv.assert_called()
        self.assertIsNone(frame)

    def test_recv_timeout_none(self):
        """
        Test Scope:
            recv() keeps waiting for timeout=None and float("inf").
        Preconditions:
            A mocked CANtact device whose recv() rejects timeouts outside the
            u64 range like the cantact driver, returns no frame on the first
            call and a frame on the second.
        Events:
            Call recv() with timeout=None and with timeout=float("inf").
        Evaluate:
            The message from the driver is returned.
        """
        bus = can.Bus(channel=0, interface="cantact", _testing=True)

        def u64_recv(timeout_ms: int):
            if not 0 <= timeout_ms < 2**64:
                raise OverflowError("can't convert to u64")
            return next(frames)

        for timeout in (None, float("inf")):
            with self.subTest(timeout=timeout):
                frames = iter([None, cantact.mock_recv(1)])
                with patch.object(bus.interface, "recv", side_effect=u64_recv):
                    msg = bus.recv(timeout=timeout)
                self.assertEqual(msg.arbitration_id, 0x123)
        bus.shutdown()

    def test_listen_only(self):
        """
        Test Scope:
            Listen-only mode of the CANtact interface.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a listen-only bus and try to send a message.
        Evaluate:
            Monitor mode is switched on, send raises CanOperationError and no
            frame is passed to the device.
        """
        cantact.MockInterface.send.reset_mock()
        cantact.MockInterface.set_monitor.reset_mock()
        bus = can.Bus(channel=0, interface="cantact", listen_only=True, _testing=True)

        cantact.MockInterface.set_monitor.assert_called_with(0, True)
        with self.assertRaises(can.CanOperationError):
            bus.send(can.Message(arbitration_id=0x123))
        cantact.MockInterface.send.assert_not_called()

    def test_monitor_deprecated(self):
        """
        Test Scope:
            The deprecated monitor argument of the CANtact interface.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a bus with monitor set to True as positional argument.
        Evaluate:
            A DeprecationWarning is emitted and monitor mode is switched on.
        """
        cantact.MockInterface.set_monitor.reset_mock()
        with self.assertWarns(DeprecationWarning):
            cantact.CantactBus(0, 500_000, 0.01, True, _testing=True)

        cantact.MockInterface.set_monitor.assert_called_with(0, True)

    def test_monitor_deprecation_points_at_caller(self):
        """
        Test Scope:
            Source location of the DeprecationWarning for the deprecated
            monitor argument.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a bus through can.Bus with monitor=True.
        Evaluate:
            The DeprecationWarning is attributed to this test file.
        """
        with self.assertWarns(DeprecationWarning) as warning:
            can.Bus(channel=0, interface="cantact", monitor=True, _testing=True)

        self.assertEqual(warning.filename, __file__)

    def test_listen_only_contradicts_monitor(self):
        """
        Test Scope:
            An explicit listen_only that contradicts the deprecated monitor
            argument of the CANtact interface.
        Preconditions:
            A mocked CANtact device.
        Events:
            Create a bus through can.Bus with listen_only=False and monitor=True.
        Evaluate:
            A DeprecationWarning is emitted and ValueError is raised.
        """
        with self.assertWarns(DeprecationWarning), self.assertRaises(ValueError):
            can.Bus(
                channel=0,
                interface="cantact",
                listen_only=False,
                monitor=True,
                _testing=True,
            )

    def test_shutdown(self):
        bus = can.Bus(channel=0, interface="cantact", _testing=True)
        bus.shutdown()
        cantact.MockInterface.stop.assert_called()

    def test_detected_configs_can_open_a_bus(self):
        """
        Test Scope:
            The configurations returned by detect_available_configs().
        Preconditions:
            A mocked cantact module that reports two channels.
        Events:
            Detect the available configs and create a bus from each of them.
        Evaluate:
            Every detected config opens a bus.
        """
        with patch.object(cantact, "cantact") as module:
            module.Interface.return_value.channel_count.return_value = 2
            configs = can.detect_available_configs(interfaces="cantact")
        self.assertEqual(len(configs), 2)
        for config in configs:
            bus = can.Bus(**config, _testing=True)
            self.assertIsInstance(bus, cantact.CantactBus)
            bus.shutdown()
