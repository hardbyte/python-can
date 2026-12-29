#!/usr/bin/env python

""" """

import ctypes
import time
import unittest
from unittest.mock import Mock

import pytest

import can
from can.interfaces.kvaser import canlib, constants


def test_detect_fd_support_per_channel(monkeypatch):
    def get_count(count):
        count._obj.value = 4

    def get_data(channel, item, buffer, size):
        if item == 38:  # canCHANNELDATA_CHANNEL_CAP_MASK
            if channel == 1:
                raise canlib.CANLIBInitializationError(
                    get_data, constants.canERR_NOT_SUPPORTED, ()
                )
            assert size == 4
            buffer._obj.value = 0 if channel == 2 else 0x00080000
        elif item == constants.canCHANNELDATA_CHANNEL_CAP:
            assert size == 4
            # Only channel 3 supports ISO CAN FD. Channel 0 is non-ISO only.
            buffer._obj.value = 0x00080000 if channel == 3 else 0x00100000

    monkeypatch.setattr(canlib, "canGetNumberOfChannels", get_count, raising=False)
    monkeypatch.setattr(canlib, "canGetChannelData", get_data, raising=False)
    monkeypatch.setattr(canlib, "canGetErrorText", Mock(), raising=False)

    configs = can.detect_available_configs(interfaces="kvaser")
    assert [config["channel"] for config in configs] == [0, 1, 2, 3]
    assert configs[0]["supports_fd"] is False
    assert "supports_fd" not in configs[1]
    assert "supports_fd" not in configs[2]
    assert configs[3]["supports_fd"] is True


class KvaserTest(unittest.TestCase):
    def setUp(self):
        canlib.canGetNumberOfChannels = KvaserTest.canGetNumberOfChannels
        canlib.canOpenChannel = Mock(return_value=0)
        canlib.canIoCtl = Mock(return_value=0)
        canlib.canIoCtlInit = Mock(return_value=0)
        canlib.kvReadTimer = Mock()
        canlib.canSetBusParamsC200 = Mock()
        canlib.canSetBusParams = Mock()
        canlib.canSetBusParamsFd = Mock()
        canlib.canBusOn = Mock()
        canlib.canBusOff = Mock()
        canlib.canClose = Mock()
        # model a channel with init access: the driver mode reads back as set
        self.driver_type = constants.canDRIVER_NORMAL
        canlib.canSetBusOutputControl = Mock(
            side_effect=lambda hnd, mode: setattr(self, "driver_type", mode)
        )
        canlib.canGetBusOutputControl = Mock(
            side_effect=lambda hnd, ref: setattr(ref._obj, "value", self.driver_type)
        )
        canlib.canGetChannelData = Mock()
        canlib.canSetAcceptanceFilter = Mock()
        canlib.canWriteSync = Mock()
        canlib.canWrite = self.canWrite
        canlib.canReadWait = self.canReadWait
        canlib.canGetBusStatistics = Mock()
        canlib.canRequestBusStatistics = Mock()

        self.msg = {}
        self.msg_in_cue = None
        self.bus = can.Bus(channel=0, interface="kvaser")

    def tearDown(self):
        if self.bus:
            self.bus.shutdown()
            self.bus = None

    def test_bus_creation(self):
        self.assertIsInstance(self.bus, canlib.KvaserBus)
        self.assertEqual(self.bus.protocol, can.CanProtocol.CAN_20)
        self.assertTrue(canlib.canOpenChannel.called)
        self.assertTrue(canlib.canBusOn.called)

    def test_local_transmit_ioctl_buffer_types(self):
        # CANlib defines TXECHO as an unsigned byte, but TXACK as unsigned int.
        for single_handle in (False, True):
            for receive_own_messages in (False, True):
                with self.subTest(
                    single_handle=single_handle,
                    receive_own_messages=receive_own_messages,
                ):
                    canlib.canIoCtlInit.reset_mock()
                    with can.Bus(
                        channel=0,
                        interface="kvaser",
                        single_handle=single_handle,
                        receive_own_messages=receive_own_messages,
                    ):
                        calls = {
                            call.args[1]: call.args
                            for call in canlib.canIoCtlInit.call_args_list
                        }
                        expected = int(single_handle or receive_own_messages)
                        for function, buffer_type in (
                            (constants.canIOCTL_SET_LOCAL_TXECHO, ctypes.c_byte),
                            (constants.canIOCTL_SET_LOCAL_TXACK, ctypes.c_uint),
                        ):
                            _, _, buffer, length = calls[function]
                            self.assertEqual(length, ctypes.sizeof(buffer_type))
                            self.assertIsInstance(buffer._obj, buffer_type)
                            self.assertEqual(buffer._obj.value, expected)

    def test_bus_creation_illegal_channel_name(self):
        # Test if the bus constructor is able to deal with non-ASCII characters
        def canGetChannelDataMock(
            channel: ctypes.c_int,
            param: ctypes.c_int,
            buf: ctypes.c_void_p,
            bufsize: ctypes.c_size_t,
        ):
            if param == constants.canCHANNELDATA_DEVDESCR_ASCII:
                buf_char_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
                for i, char in enumerate(b"hello\x7a\xcb"):
                    buf_char_ptr[i] = char

        canlib.canGetChannelData = canGetChannelDataMock
        bus = can.Bus(channel=0, interface="kvaser")

        self.assertTrue(bus.channel_info.startswith("hello"))

        bus.shutdown()

    def test_bus_shutdown(self):
        self.bus.shutdown()
        self.assertTrue(canlib.canBusOff.called)
        self.assertTrue(canlib.canClose.called)

    def test_filter_setup(self):
        # No filter in constructor
        expected_args = [
            ((0, 0, 0, 0),),  # Disable filtering STD on read handle
            ((0, 0, 0, 1),),  # Disable filtering EXT on read handle
            ((0, 0, 0, 0),),  # Disable filtering STD on write handle
            ((0, 0, 0, 1),),  # Disable filtering EXT on write handle
        ]
        self.assertEqual(canlib.canSetAcceptanceFilter.call_args_list, expected_args)

        # One filter, will be handled by canlib
        canlib.canSetAcceptanceFilter.reset_mock()
        self.bus.set_filters([{"can_id": 0x8, "can_mask": 0xFF, "extended": True}])
        expected_args = [
            ((0, 0x8, 0xFF, 1),),  # Enable filtering EXT on read handle
            ((0, 0, 0, 0),),  # Disable filtering STD on read handle
            ((0, 0x8, 0xFF, 1),),  # Enable filtering EXT on write handle
            ((0, 0, 0, 0),),  # Disable filtering STD on write handle
        ]
        self.assertEqual(canlib.canSetAcceptanceFilter.call_args_list, expected_args)

        # Multiple filters, will be handled in Python
        canlib.canSetAcceptanceFilter.reset_mock()
        multiple_filters = [
            {"can_id": 0x8, "can_mask": 0xFF},
            {"can_id": 0x9, "can_mask": 0xFF},
        ]
        self.bus.set_filters(multiple_filters)
        expected_args = [
            ((0, 0, 0, 0),),  # Disable filtering STD on read handle
            ((0, 0, 0, 1),),  # Disable filtering EXT on read handle
            ((0, 0, 0, 0),),  # Disable filtering STD on write handle
            ((0, 0, 0, 1),),  # Disable filtering EXT on write handle
        ]
        self.assertEqual(canlib.canSetAcceptanceFilter.call_args_list, expected_args)

    def test_single_filter_applies_to_other_identifier_type(self):
        # canlib's 11-bit and 29-bit acceptance filters are independent, so the
        # stub's canReadWait still delivers frames of the other identifier type
        cases = [
            ({"can_id": 0x8, "can_mask": 0xFF, "extended": True}, 0x008, False),
            ({"can_id": 0x8, "can_mask": 0xFF, "extended": False}, 0x1008, True),
            ({"can_id": 0x8, "can_mask": 0xFF}, 0x1234, True),
        ]
        for can_filter, arbitration_id, is_extended_id in cases:
            with self.subTest(can_filter=can_filter, is_extended_id=is_extended_id):
                self.bus.set_filters([can_filter])
                self.msg_in_cue = can.Message(
                    arbitration_id=arbitration_id, is_extended_id=is_extended_id
                )
                self.assertIsNone(self.bus.recv(timeout=0.05))

        self.bus.set_filters([{"can_id": 0x8, "can_mask": 0xFF, "extended": True}])
        self.msg_in_cue = can.Message(arbitration_id=0x1008, is_extended_id=True)
        self.assertEqual(self.bus.recv(timeout=0.05).arbitration_id, 0x1008)

    def test_single_filter_removes_other_identifier_type_filter(self):
        self.bus.set_filters([{"can_id": 0x8, "can_mask": 0xFF, "extended": True}])
        canlib.canSetAcceptanceFilter.reset_mock()
        self.bus.set_filters([{"can_id": 0x123, "can_mask": 0x7FF}])
        self.assertIn(((0, 0, 0, 1),), canlib.canSetAcceptanceFilter.call_args_list)

    def test_send_extended(self):
        msg = can.Message(
            arbitration_id=0xC0FFEE, data=[0, 25, 0, 1, 3, 1, 4], is_extended_id=True
        )

        self.bus.send(msg)

        self.assertEqual(self.msg["arb_id"], 0xC0FFEE)
        self.assertEqual(self.msg["dlc"], 7)
        self.assertEqual(self.msg["flags"], constants.canMSG_EXT)
        self.assertSequenceEqual(self.msg["data"], [0, 25, 0, 1, 3, 1, 4])

    def test_send_standard(self):
        msg = can.Message(arbitration_id=0x321, data=[50, 51], is_extended_id=False)

        self.bus.send(msg)

        self.assertEqual(self.msg["arb_id"], 0x321)
        self.assertEqual(self.msg["dlc"], 2)
        self.assertEqual(self.msg["flags"], constants.canMSG_STD)
        self.assertSequenceEqual(self.msg["data"], [50, 51])

    @pytest.mark.timeout(3.0)
    def test_recv_no_message(self):
        self.assertEqual(self.bus.recv(timeout=0.5), None)

    def test_recv_extended(self):
        self.msg_in_cue = can.Message(
            arbitration_id=0xC0FFEF, data=[1, 2, 3, 4, 5, 6, 7, 8], is_extended_id=True
        )

        now = time.time()
        msg = self.bus.recv()
        self.assertEqual(msg.arbitration_id, 0xC0FFEF)
        self.assertEqual(msg.dlc, 8)
        self.assertEqual(msg.is_extended_id, True)
        self.assertSequenceEqual(msg.data, self.msg_in_cue.data)
        self.assertTrue(now - 1 < msg.timestamp < now + 1)

    def test_recv_standard(self):
        self.msg_in_cue = can.Message(
            arbitration_id=0x123, data=[100, 101], is_extended_id=False
        )

        msg = self.bus.recv()
        self.assertEqual(msg.arbitration_id, 0x123)
        self.assertEqual(msg.dlc, 2)
        self.assertEqual(msg.is_extended_id, False)
        self.assertSequenceEqual(msg.data, [100, 101])

    def test_available_configs(self):
        configs = canlib.KvaserBus._detect_available_configs()
        expected = [
            {
                "interface": "kvaser",
                "channel": 0,
                "dongle_channel": 1,
                "device_name": "",
                "serial": 0,
            },
            {
                "interface": "kvaser",
                "channel": 1,
                "dongle_channel": 1,
                "device_name": "",
                "serial": 0,
            },
        ]
        self.assertListEqual(configs, expected)

    def test_canfd_default_data_bitrate(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        bus = can.Bus(channel=0, interface="kvaser", fd=True)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_FD)
        canlib.canSetBusParams.assert_called_once_with(
            0, constants.canFD_BITRATE_500K_80P, 0, 0, 0, 0, 0
        )
        canlib.canSetBusParamsFd.assert_called_once_with(
            0, constants.canFD_BITRATE_500K_80P, 0, 0, 0
        )

    def test_can_timing(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        timing = can.BitTiming.from_bitrate_and_segments(
            f_clock=16_000_000,
            bitrate=125_000,
            tseg1=13,
            tseg2=2,
            sjw=1,
        )
        can.Bus(channel=0, interface="kvaser", timing=timing)
        canlib.canSetBusParamsC200.assert_called_once_with(0, timing.btr0, timing.btr1)

    def test_canfd_timing(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        canlib.canOpenChannel.reset_mock()
        timing = can.BitTimingFd.from_bitrate_and_segments(
            f_clock=80_000_000,
            nom_bitrate=500_000,
            nom_tseg1=68,
            nom_tseg2=11,
            nom_sjw=10,
            data_bitrate=2_000_000,
            data_tseg1=10,
            data_tseg2=9,
            data_sjw=8,
        )
        can.Bus(channel=0, interface="kvaser", timing=timing)
        canlib.canSetBusParams.assert_called_once_with(0, 500_000, 68, 11, 10, 1, 0)
        canlib.canSetBusParamsFd.assert_called_once_with(0, 2_000_000, 10, 9, 8)
        canlib.canOpenChannel.assert_called_with(
            0, constants.canOPEN_CAN_FD | constants.canOPEN_ACCEPT_VIRTUAL
        )

    def test_canfd_non_iso(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        canlib.canOpenChannel.reset_mock()
        timing = can.BitTimingFd.from_bitrate_and_segments(
            f_clock=80_000_000,
            nom_bitrate=500_000,
            nom_tseg1=68,
            nom_tseg2=11,
            nom_sjw=10,
            data_bitrate=2_000_000,
            data_tseg1=10,
            data_tseg2=9,
            data_sjw=8,
        )
        bus = can.Bus(channel=0, interface="kvaser", timing=timing, fd_non_iso=True)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_FD_NON_ISO)
        canlib.canSetBusParams.assert_called_once_with(0, 500_000, 68, 11, 10, 1, 0)
        canlib.canSetBusParamsFd.assert_called_once_with(0, 2_000_000, 10, 9, 8)
        canlib.canOpenChannel.assert_called_with(
            0, constants.canOPEN_CAN_FD_NONISO | constants.canOPEN_ACCEPT_VIRTUAL
        )

    def test_canfd_nondefault_data_bitrate(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        data_bitrate = 2000000
        bus = can.Bus(channel=0, interface="kvaser", fd=True, data_bitrate=data_bitrate)
        self.assertEqual(bus.protocol, can.CanProtocol.CAN_FD)
        bitrate_constant = canlib.BITRATE_FD[data_bitrate]
        canlib.canSetBusParams.assert_called_once_with(
            0, constants.canFD_BITRATE_500K_80P, 0, 0, 0, 0, 0
        )
        canlib.canSetBusParamsFd.assert_called_once_with(0, bitrate_constant, 0, 0, 0)

    def test_canfd_custom_data_bitrate(self):
        canlib.canSetBusParams.reset_mock()
        canlib.canSetBusParamsFd.reset_mock()
        data_bitrate = 123456
        can.Bus(channel=0, interface="kvaser", fd=True, data_bitrate=data_bitrate)
        canlib.canSetBusParams.assert_called_once_with(
            0, constants.canFD_BITRATE_500K_80P, 0, 0, 0, 0, 0
        )
        canlib.canSetBusParamsFd.assert_called_once_with(0, data_bitrate, 0, 0, 0)

    def test_bus_get_stats(self):
        stats = self.bus.get_stats()
        self.assertTrue(canlib.canRequestBusStatistics.called)
        self.assertTrue(canlib.canGetBusStatistics.called)
        self.assertIsInstance(stats, canlib.structures.BusStatistics)

    def test_bus_no_init_access(self):
        canlib.canOpenChannel.reset_mock()
        bus = can.Bus(interface="kvaser", channel=0, no_init_access=True)

        self.assertGreater(canlib.canOpenChannel.call_count, 0)
        for call in canlib.canOpenChannel.call_args_list:
            self.assertEqual(
                call[0][1] & constants.canOPEN_NO_INIT_ACCESS,
                constants.canOPEN_NO_INIT_ACCESS,
            )

        bus.shutdown()

    def test_listen_only(self):
        """
        Test Scope:
            Listen-only mode of the Kvaser interface.
        Preconditions:
            A mocked CANLIB.
        Events:
            Create a listen-only bus with separate read and write handles and
            try to send a message.
        Evaluate:
            The bus output of the first opened handle, which holds init access,
            is set to silent. send raises CanOperationError and no frame is
            written.
        """
        canlib.canSetBusOutputControl.reset_mock()
        canlib.canOpenChannel = Mock(side_effect=[1, 2])
        bus = can.Bus(interface="kvaser", channel=0, listen_only=True)

        canlib.canSetBusOutputControl.assert_called_once_with(
            1, constants.canDRIVER_SILENT
        )
        with self.assertRaises(can.CanOperationError):
            bus.send(can.Message(arbitration_id=0x321, data=[50, 51]))
        self.assertEqual(self.msg, {})

        bus.shutdown()

    def test_listen_only_without_init_access(self):
        """
        Test Scope:
            listen_only=True and False on a Kvaser channel without init access.
        Preconditions:
            A mocked CANLIB in which setting the driver mode has no effect, as
            on a handle without init access.
        Events:
            Create a bus with listen_only, once with the channel already in the
            requested driver mode and once in the other one.
        Evaluate:
            The bus is created if the channel already is in the requested mode,
            otherwise CanInitializationError is raised.
        """
        canlib.canSetBusOutputControl = Mock()
        modes = (constants.canDRIVER_NORMAL, constants.canDRIVER_SILENT)
        for listen_only in (False, True):
            for self.driver_type in modes:
                with self.subTest(listen_only=listen_only, driver=self.driver_type):
                    if (self.driver_type == constants.canDRIVER_SILENT) == listen_only:
                        bus = can.Bus(
                            interface="kvaser", channel=0, listen_only=listen_only
                        )
                        self.assertEqual(bus.listen_only, listen_only)
                        bus.shutdown()
                    else:
                        with self.assertRaises(can.CanInitializationError):
                            can.Bus(
                                interface="kvaser", channel=0, listen_only=listen_only
                            )

    def test_listen_only_not_requested(self):
        """
        Test Scope:
            A Kvaser bus created without listen_only.
        Preconditions:
            A mocked CANLIB.
        Events:
            Create a bus without listen_only and driver_mode.
        Evaluate:
            The driver mode is not written and listen_only reports False.
        """
        canlib.canSetBusOutputControl.assert_not_called()
        self.assertFalse(self.bus.listen_only)

    def test_listen_only_contradicts_driver_mode(self):
        """
        Test Scope:
            An explicit listen_only that contradicts the deprecated driver_mode
            argument.
        Preconditions:
            A mocked CANLIB.
        Events:
            Create a bus with listen_only=False and driver_mode set to silent.
        Evaluate:
            A DeprecationWarning is emitted and ValueError is raised.
        """
        with self.assertWarns(DeprecationWarning), self.assertRaises(ValueError):
            can.Bus(
                interface="kvaser",
                channel=0,
                listen_only=False,
                driver_mode=canlib.DRIVER_MODE_SILENT,
            )

    def test_driver_mode_silent_deprecated(self):
        """
        Test Scope:
            The deprecated driver_mode argument of the Kvaser interface.
        Preconditions:
            A mocked CANLIB.
        Events:
            Create a bus with driver_mode set to silent.
        Evaluate:
            A DeprecationWarning is emitted and the bus output is set to silent.
        """
        canlib.canSetBusOutputControl.reset_mock()
        with self.assertWarns(DeprecationWarning):
            bus = can.Bus(
                interface="kvaser", channel=0, driver_mode=canlib.DRIVER_MODE_SILENT
            )

        self.assertEqual(
            canlib.canSetBusOutputControl.call_args[0][1], constants.canDRIVER_SILENT
        )

        bus.shutdown()

    @staticmethod
    def canGetNumberOfChannels(count):
        count._obj.value = 2

    def canWrite(self, handle, arb_id, buf, dlc, flags):
        self.msg["arb_id"] = arb_id
        self.msg["dlc"] = dlc
        self.msg["flags"] = flags
        self.msg["data"] = bytearray(buf._obj)

    def canReadWait(self, handle, arb_id, data, dlc, flags, timestamp, timeout):
        if not self.msg_in_cue:
            return constants.canERR_NOMSG

        arb_id._obj.value = self.msg_in_cue.arbitration_id
        dlc._obj.value = self.msg_in_cue.dlc
        data._obj.raw = self.msg_in_cue.data
        flags_temp = 0
        if self.msg_in_cue.is_extended_id:
            flags_temp |= constants.canMSG_EXT
        else:
            flags_temp |= constants.canMSG_STD
        if self.msg_in_cue.is_remote_frame:
            flags_temp |= constants.canMSG_RTR
        if self.msg_in_cue.is_error_frame:
            flags_temp |= constants.canMSG_ERROR_FRAME
        flags._obj.value = flags_temp
        timestamp._obj.value = 0

        return constants.canOK


if __name__ == "__main__":
    unittest.main()
