"""
Tests for frame length calculation and the bus load listener in can.bus_load.
"""

from unittest import mock

import pytest

import can
from can.bus_load import BusLoadListener, frame_bit_length, frame_duration


def _msg(**kwargs) -> can.Message:
    kwargs.setdefault("arbitration_id", 0x123)
    kwargs.setdefault("is_extended_id", False)
    return can.Message(**kwargs)


# Classical CAN frames including the 3 bit intermission. The values with bit stuffing
# match the well-known worst-case formula from Davis et al., "Controller Area Network
# (CAN) schedulability analysis: Refuted, revisited and revised" (2007), e.g. 135 bits
# for a standard and 160 bits for an extended frame with 8 data bytes.
@pytest.mark.parametrize(
    ("is_extended_id", "nof_bytes", "without_stuffing", "with_stuffing"),
    [
        (False, 0, 47, 55),
        (False, 1, 55, 65),
        (False, 4, 79, 95),
        (False, 8, 111, 135),
        (True, 0, 67, 80),
        (True, 1, 75, 90),
        (True, 8, 131, 160),
    ],
)
def test_classic_frame_bit_length(
    is_extended_id, nof_bytes, without_stuffing, with_stuffing
):
    msg = _msg(is_extended_id=is_extended_id, data=bytes(nof_bytes))
    assert frame_bit_length(msg, bit_stuffing=False) == without_stuffing
    assert frame_bit_length(msg) == with_stuffing


def test_remote_frame_has_no_data_field():
    remote = _msg(is_remote_frame=True, dlc=8)
    empty = _msg(data=b"")
    assert frame_bit_length(remote) == frame_bit_length(empty) == 55
    assert frame_bit_length(remote, bit_stuffing=False) == 47


def test_classic_frame_dlc_above_8_sends_8_bytes():
    msg = can.Message(arbitration_id=0x123, is_extended_id=False, dlc=15, check=False)
    assert frame_bit_length(msg, bit_stuffing=False) == 111


# CAN FD frames: header (22 or 41 bits), data, CRC field with stuff count and
# fixed stuff bits (27 bits with CRC-17, 32 bits with CRC-21) and 13 bits for
# CRC delimiter, ACK, EOF and intermission. Worst-case dynamic stuff bits are
# added for the header and the data field only.
@pytest.mark.parametrize(
    ("is_extended_id", "nof_bytes", "without_stuffing", "with_stuffing"),
    [
        (False, 0, 62, 67),
        (False, 8, 126, 147),
        (False, 16, 190, 227),
        (False, 20, 227, 272),
        (False, 64, 579, 712),
        (True, 0, 81, 91),
        (True, 64, 598, 736),
    ],
)
def test_fd_frame_bit_length(
    is_extended_id, nof_bytes, without_stuffing, with_stuffing
):
    for bitrate_switch in (False, True):
        msg = _msg(
            is_extended_id=is_extended_id,
            is_fd=True,
            bitrate_switch=bitrate_switch,
            data=bytes(nof_bytes),
        )
        assert frame_bit_length(msg, bit_stuffing=False) == without_stuffing
        assert frame_bit_length(msg) == with_stuffing


def test_fd_frame_is_padded_to_valid_length():
    padded = _msg(is_fd=True, data=bytes(10))
    assert frame_bit_length(padded) == frame_bit_length(
        _msg(is_fd=True, data=bytes(12))
    )


def test_error_frame_has_no_length():
    with pytest.raises(ValueError, match="error frames"):
        frame_bit_length(_msg(is_error_frame=True))


def test_frame_duration_classic():
    msg = _msg(data=bytes(8))
    assert frame_duration(msg, 500_000) == pytest.approx(135 / 500_000)
    assert frame_duration(msg, 500_000, bit_stuffing=False) == pytest.approx(
        111 / 500_000
    )
    # the data bitrate is not used without bitrate switching
    assert frame_duration(msg, 500_000, 2_000_000) == pytest.approx(135 / 500_000)


def test_frame_duration_fd_without_bitrate_switch():
    msg = _msg(is_fd=True, bitrate_switch=False, data=bytes(64))
    assert frame_duration(msg, 500_000, 2_000_000) == pytest.approx(712 / 500_000)
    assert frame_duration(msg, 500_000) == pytest.approx(712 / 500_000)


def test_frame_duration_fd_with_bitrate_switch():
    msg = _msg(is_fd=True, bitrate_switch=True, data=bytes(64))
    # The bitrate switches at the sample points of BRS and the CRC delimiter, so the
    # two bits together take one nominal and one data bit time. SOF to BRS (17 bits)
    # and ACK slot to intermission (12 bits) at the nominal bitrate; ESI, DLC,
    # 64 data bytes, the CRC field and the CRC delimiter (5 + 512 + 32 + 1 bits)
    # at the data bitrate.
    assert frame_duration(msg, 500_000, 2_000_000, bit_stuffing=False) == pytest.approx(
        29 / 500_000 + 550 / 2_000_000
    )
    # 133 stuff bits (upper bound), 4 of them in the first 17 bits
    assert frame_duration(msg, 500_000, 2_000_000) == pytest.approx(
        33 / 500_000 + 679 / 2_000_000
    )


def test_frame_duration_fd_with_bitrate_switch_needs_data_bitrate():
    msg = _msg(is_fd=True, bitrate_switch=True, data=bytes(8))
    with pytest.raises(ValueError, match="data_bitrate is required"):
        frame_duration(msg, 500_000)


@pytest.mark.parametrize(("bitrate", "data_bitrate"), [(0, None), (500_000, 0)])
def test_frame_duration_invalid_bitrate(bitrate, data_bitrate):
    with pytest.raises(ValueError, match="must be positive"):
        frame_duration(_msg(), bitrate, data_bitrate)


def _feed(listener: BusLoadListener, timestamps, **kwargs) -> None:
    for timestamp in timestamps:
        listener.on_message_received(_msg(timestamp=timestamp, **kwargs))


# 111 bits at 500 kbit/s without bit stuffing
CLASSIC_8_BYTES_DURATION = 111 / 500_000


def test_listener_window():
    listener = BusLoadListener(bitrate=500_000, window=0.1, bit_stuffing=False)
    assert listener.get_bus_load() == 0.0

    # one frame every 10 ms
    _feed(listener, [i / 100 for i in range(100)], data=bytes(8))
    # frames at 0.90 to 0.99
    expected = 100 * 10 * CLASSIC_8_BYTES_DURATION / 0.1
    assert listener.get_bus_load(timestamp=0.995) == pytest.approx(expected)

    # a window that ends after the newest frame: frames at 0.95 to 0.99
    expected = 100 * 5 * CLASSIC_8_BYTES_DURATION / 0.1
    assert listener.get_bus_load(timestamp=1.045) == pytest.approx(expected)

    assert listener.get_bus_load(timestamp=1.1) == 0.0


def test_listener_discards_old_frames_on_receive():
    listener = BusLoadListener(bitrate=500_000, window=0.95, bit_stuffing=False)
    _feed(listener, [i / 10 for i in range(100)], data=bytes(8))
    # only the frames within the window before the newest frame are kept,
    # so an earlier window can no longer be measured
    with pytest.raises(ValueError, match="earlier than the newest received frame"):
        listener.get_bus_load(timestamp=5.0)
    expected = 100 * 10 * CLASSIC_8_BYTES_DURATION / 0.95
    assert listener.get_bus_load(timestamp=9.9) == pytest.approx(expected)


def test_listener_timestamp_must_not_decrease():
    listener = BusLoadListener(bitrate=500_000, window=1.0, bit_stuffing=False)
    _feed(listener, [10.0], data=bytes(8))
    assert listener.get_bus_load(timestamp=10.5) == pytest.approx(
        100 * CLASSIC_8_BYTES_DURATION
    )
    # a frame between the two calls must not make an earlier window look valid
    _feed(listener, [10.2], data=bytes(8))
    with pytest.raises(ValueError, match="or a previous call"):
        listener.get_bus_load(timestamp=10.4)
    assert listener.get_bus_load(timestamp=10.5) == pytest.approx(
        100 * 2 * CLASSIC_8_BYTES_DURATION
    )


def test_listener_bus_load_with_bit_stuffing():
    listener = BusLoadListener(bitrate=500_000, window=1.0)
    _feed(listener, [0.5], data=bytes(8))
    assert listener.get_bus_load(timestamp=1.0) == pytest.approx(100 * 135 / 500_000)


def test_listener_out_of_order_frames():
    listener = BusLoadListener(bitrate=500_000, window=1.0, bit_stuffing=False)
    with mock.patch("can.bus_load.time.monotonic", return_value=1000.0):
        _feed(listener, [5.0, 5.5, 3.0], data=bytes(8))
        # by default, the window ends at the newest frame (5.5), not at the
        # last received one, and the late frame at 3.0 is outside the window
        assert listener.get_bus_load() == pytest.approx(
            100 * 2 * CLASSIC_8_BYTES_DURATION
        )
    assert listener.get_bus_load(timestamp=5.6) == pytest.approx(
        100 * 2 * CLASSIC_8_BYTES_DURATION
    )


def test_listener_ignores_error_frames():
    listener = BusLoadListener(bitrate=500_000)
    _feed(listener, [0.0, 0.1], is_error_frame=True)
    assert listener.get_bus_load(timestamp=0.5) == 0.0


def test_listener_default_timestamp_advances_while_bus_is_silent():
    listener = BusLoadListener(bitrate=500_000, window=1.0, bit_stuffing=False)
    with mock.patch("can.bus_load.time.monotonic", return_value=1000.0):
        # message timestamps need not use the same clock as time.monotonic()
        _feed(listener, [10.0, 10.5], data=bytes(8))
        assert listener.get_bus_load() == pytest.approx(
            100 * 2 * CLASSIC_8_BYTES_DURATION
        )
    with mock.patch("can.bus_load.time.monotonic", return_value=1000.7):
        # the window now ends at 11.2, so the frame at 10.0 has left it
        assert listener.get_bus_load() == pytest.approx(100 * CLASSIC_8_BYTES_DURATION)
    with mock.patch("can.bus_load.time.monotonic", return_value=1001.6):
        assert listener.get_bus_load() == 0.0
    # the default window end does not discard frames that an explicit
    # timestamp at the newest frame still needs
    assert listener.get_bus_load(timestamp=10.5) == pytest.approx(
        100 * 2 * CLASSIC_8_BYTES_DURATION
    )


def test_listener_fd_with_data_bitrate():
    listener = BusLoadListener(
        bitrate=500_000, data_bitrate=2_000_000, bit_stuffing=False
    )
    _feed(listener, [0.0], is_fd=True, bitrate_switch=True, data=bytes(64))
    assert listener.get_bus_load(timestamp=0.5) == pytest.approx(
        100 * (29 / 500_000 + 550 / 2_000_000)
    )


def test_listener_fd_with_bitrate_switch_needs_data_bitrate():
    listener = BusLoadListener(bitrate=500_000)
    with pytest.raises(ValueError, match="data_bitrate is required"):
        _feed(listener, [0.0], is_fd=True, bitrate_switch=True)


def test_listener_from_timing():
    timing = can.BitTiming.from_sample_point(
        f_clock=8_000_000, bitrate=250_000, sample_point=87.5
    )
    listener = BusLoadListener(timing=timing)
    assert listener.bitrate == 250_000
    assert listener.data_bitrate is None

    timing_fd = can.BitTimingFd.from_sample_point(
        f_clock=80_000_000,
        nom_bitrate=500_000,
        nom_sample_point=80.0,
        data_bitrate=2_000_000,
        data_sample_point=80.0,
    )
    listener = BusLoadListener(timing=timing_fd)
    assert listener.bitrate == 500_000
    assert listener.data_bitrate == 2_000_000


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({}, "Either bitrate or timing"),
        ({"bitrate": 0}, "bitrate must be positive"),
        ({"bitrate": 500_000, "data_bitrate": -1}, "data_bitrate must be positive"),
        ({"bitrate": 500_000, "window": 0}, "window must be positive"),
        (
            {
                "bitrate": 500_000,
                "timing": can.BitTiming.from_sample_point(
                    f_clock=8_000_000, bitrate=500_000, sample_point=87.5
                ),
            },
            "not both",
        ),
    ],
)
def test_listener_invalid_arguments(kwargs, match):
    with pytest.raises(ValueError, match=match):
        BusLoadListener(**kwargs)
