"""Bit timing configuration for classic CAN."""

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from ._common import (
    _nearest_segments,
    _oscillator_tolerance_condition_1,
    _oscillator_tolerance_condition_2,
    _validate_positive,
    _validate_segments,
    _validate_sjw_with_prop_seg,
)

if TYPE_CHECKING:
    from can.typechecking import BitTimingDict


@dataclass(frozen=True)
class BitTimingLimits:
    """The bit timing register limits of a CAN controller.

    The defaults are the minimum ranges that every non-FD CAN controller compliant
    with ISO 11898-1 has to support (Table 8). Controllers that report wider
    ranges -- FDCAN controllers, for example -- should pass their own limits to
    :meth:`BitTiming.from_sample_point` or :meth:`BitTiming.iterate_from_sample_point`
    so that timings outside the minimum ranges are found instead of rejected::

        limits = can.BitTimingLimits(tseg1_max=256, tseg2_max=128, brp_max=512)
        can.BitTiming.from_sample_point(
            f_clock=160_000_000,
            bitrate=250_000,
            sample_point=87.5,
            limits=limits,
        )

    :raises ValueError:
        if a range is empty or contains a value the registers cannot hold.
    """

    #: Minimum propagation + phase segment 1 length in time quanta.
    tseg1_min: int = 2
    #: Maximum propagation + phase segment 1 length in time quanta.
    tseg1_max: int = 16
    #: Minimum phase segment 2 length in time quanta.
    tseg2_min: int = 2
    #: Maximum phase segment 2 length in time quanta.
    tseg2_max: int = 8
    #: Maximum synchronization jump width in time quanta.
    sjw_max: int = 4
    #: Minimum bit rate prescaler value.
    brp_min: int = 1
    #: Maximum bit rate prescaler value.
    brp_max: int = 32
    #: Prescaler step: every bit rate prescaler must be a multiple of ``brp_inc``.
    brp_inc: int = 1

    def __post_init__(self) -> None:
        for name in (
            "tseg1_min",
            "tseg1_max",
            "tseg2_min",
            "tseg2_max",
            "sjw_max",
            "brp_min",
            "brp_max",
            "brp_inc",
        ):
            _validate_positive(name, getattr(self, name))

        if self.tseg1_min > self.tseg1_max:
            raise ValueError(
                f"tseg1_min (={self.tseg1_min}) must not be greater than "
                f"tseg1_max (={self.tseg1_max})."
            )
        if self.tseg2_min > self.tseg2_max:
            raise ValueError(
                f"tseg2_min (={self.tseg2_min}) must not be greater than "
                f"tseg2_max (={self.tseg2_max})."
            )
        if -(-self.brp_min // self.brp_inc) * self.brp_inc > self.brp_max:
            raise ValueError(
                f"[brp_min...brp_max] (=[{self.brp_min}...{self.brp_max}]) "
                f"contains no multiple of brp_inc (={self.brp_inc})."
            )


class BitTiming(Mapping[str, int]):
    """Representation of a bit timing configuration for a CAN 2.0 bus.

    The class can be constructed in multiple ways, depending on the information
    available. The preferred way is using CAN clock frequency, prescaler, tseg1, tseg2 and sjw::

        can.BitTiming(f_clock=8_000_000, brp=1, tseg1=5, tseg2=2, sjw=1)

    Alternatively you can set the bitrate instead of the bit rate prescaler::

        can.BitTiming.from_bitrate_and_segments(
            f_clock=8_000_000, bitrate=1_000_000, tseg1=5, tseg2=2, sjw=1
        )

    It is also possible to specify BTR registers::

        can.BitTiming.from_registers(f_clock=8_000_000, btr0=0x00, btr1=0x14)

    or to calculate the timings for a given sample point::

        can.BitTiming.from_sample_point(f_clock=8_000_000, bitrate=1_000_000, sample_point=75.0)
    """

    def __init__(
        self,
        f_clock: int,
        brp: int,
        tseg1: int,
        tseg2: int,
        sjw: int,
        nof_samples: int = 1,
        strict: bool = False,
    ) -> None:
        """
        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int brp:
            Bit rate prescaler.
        :param int tseg1:
            Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int tseg2:
            Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int sjw:
            The Synchronization Jump Width. Decides the maximum number of time quanta
            that the controller can resynchronize every bit.
        :param int nof_samples:
            Either 1 or 3. Some CAN controllers can also sample each bit three times.
            In this case, the bit will be sampled three quanta in a row,
            with the last sample being taken in the edge between TSEG1 and TSEG2.
            Three samples should only be used for relatively slow baudrates.
        :param bool strict:
            If True, restrict bit timings to the minimum configuration ranges, which
            every CAN controller compliant with ISO 11898-1 has to support,
            and require a sample point of at least 50%. This can be used to ensure
            compatibility across a wide variety of CAN hardware. If False, only the
            structural requirements are checked.
        :raises ValueError:
            if the arguments are invalid.
        """
        self._data: BitTimingDict = {
            "f_clock": f_clock,
            "brp": brp,
            "tseg1": tseg1,
            "tseg2": tseg2,
            "sjw": sjw,
            "nof_samples": nof_samples,
        }
        self._validate()
        if strict:
            self._restrict_to_minimum_range()

    def _validate(self) -> None:
        _validate_positive("f_clock", self.f_clock)
        _validate_segments(
            brp=self.brp, tseg1=self.tseg1, tseg2=self.tseg2, sjw=self.sjw
        )

        if self.nof_samples not in (1, 3):
            raise ValueError("nof_samples must be 1 or 3")

    def _restrict_to_minimum_range(self) -> None:
        if not 2 <= self.tseg1 <= 16:
            raise ValueError(f"tseg1 (={self.tseg1}) must be in [2...16].")

        if not 2 <= self.tseg2 <= 8:
            raise ValueError(f"tseg2 (={self.tseg2}) must be in [2...8].")

        if not 1 <= self.sjw <= 4:
            raise ValueError(f"sjw (={self.sjw}) must be in [1...4].")

        _validate_sjw_with_prop_seg(sjw=self.sjw, tseg1=self.tseg1)

        if self.sample_point < 50.0:
            raise ValueError(
                f"The sample point must be greater than or equal to 50% "
                f"(sample_point={self.sample_point:.2f}%)."
            )

        if not 8 <= self.nbt <= 25:
            raise ValueError(f"nominal bit time (={self.nbt}) must be in [8...25].")

        if not 1 <= self.brp <= 32:
            raise ValueError(f"bitrate prescaler (={self.brp}) must be in [1...32].")

        if not 5_000 <= self.bitrate <= 1_000_000:
            raise ValueError(
                f"bitrate (={self.bitrate}) must be in [5,000...1,000,000]."
            )

    @classmethod
    def from_bitrate_and_segments(
        cls,
        f_clock: int,
        bitrate: int,
        tseg1: int,
        tseg2: int,
        sjw: int,
        nof_samples: int = 1,
        strict: bool = False,
    ) -> "BitTiming":
        """Create a :class:`~can.BitTiming` instance from bitrate and segment lengths.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int bitrate:
            Bitrate in bit/s.
        :param int tseg1:
            Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int tseg2:
            Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int sjw:
            The Synchronization Jump Width. Decides the maximum number of time quanta
            that the controller can resynchronize every bit.
        :param int nof_samples:
            Either 1 or 3. Some CAN controllers can also sample each bit three times.
            In this case, the bit will be sampled three quanta in a row,
            with the last sample being taken in the edge between TSEG1 and TSEG2.
            Three samples should only be used for relatively slow baudrates.
        :param bool strict:
            If True, restrict bit timings to the minimum configuration ranges, which
            every CAN controller compliant with ISO 11898-1 has to support, and
            require a sample point of at least 50%. This can be used to ensure
            compatibility across a wide variety of CAN hardware. If False, only the
            structural requirements are checked.
        :raises ValueError:
            if the arguments are invalid.
        """
        _validate_positive("bitrate", bitrate)
        try:
            brp = round(f_clock / (bitrate * (1 + tseg1 + tseg2)))
        except ZeroDivisionError:
            raise ValueError("Invalid inputs") from None

        bt = cls(
            f_clock=f_clock,
            brp=brp,
            tseg1=tseg1,
            tseg2=tseg2,
            sjw=sjw,
            nof_samples=nof_samples,
            strict=strict,
        )
        if abs(bt.bitrate - bitrate) > bitrate / 256:
            raise ValueError(
                f"the effective bitrate (={bt.bitrate}) diverges "
                f"from the requested bitrate (={bitrate})"
            )
        return bt

    @classmethod
    def from_registers(
        cls,
        f_clock: int,
        btr0: int,
        btr1: int,
    ) -> "BitTiming":
        """Create a :class:`~can.BitTiming` instance from registers btr0 and btr1.

        The registers are expected in the SJA1000-compatible (82C200) layout.
        A combined 16-bit value, as used e.g. by PCAN, can be split with
        ``btr0, btr1 = divmod(value, 256)``.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int btr0:
            The 8-bit BTR0 register value (0...255).
        :param int btr1:
            The 8-bit BTR1 register value (0...255).
        :raises ValueError:
            if the arguments are invalid.
        """
        if not 0 <= btr0 < 2**8:
            raise ValueError(f"Invalid btr0 value. ({btr0})")
        if not 0 <= btr1 < 2**8:
            raise ValueError(f"Invalid btr1 value. ({btr1})")

        brp = (btr0 & 0x3F) + 1
        sjw = (btr0 >> 6) + 1
        tseg1 = (btr1 & 0xF) + 1
        tseg2 = ((btr1 >> 4) & 0x7) + 1
        nof_samples = 3 if btr1 & 0x80 else 1
        return cls(
            brp=brp,
            f_clock=f_clock,
            tseg1=tseg1,
            tseg2=tseg2,
            sjw=sjw,
            nof_samples=nof_samples,
        )

    @classmethod
    def iterate_from_sample_point(
        cls,
        f_clock: int,
        bitrate: int,
        sample_point: float = 69.0,
        limits: BitTimingLimits | None = None,
    ) -> Iterator["BitTiming"]:
        """Create a :class:`~can.BitTiming` iterator with all the solutions for a sample point.

        With ``limits=None``, all returned timings are valid in strict mode. Passing
        an explicit :class:`~can.BitTimingLimits` only checks the structural
        requirements, not the strict mode's bitrate range.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int bitrate:
            Bitrate in bit/s.
        :param float sample_point:
            The sample point value in percent, in the range [50...100).
        :param limits:
            The register limits of the controller. ``None`` (the default) uses the
            ISO 11898-1 minimum ranges and keeps the result within strict mode.
        :raises ValueError:
            if the arguments are invalid.
        """
        _validate_positive("bitrate", bitrate)
        strict = limits is None
        limits = limits or BitTimingLimits()

        if not 50.0 <= sample_point < 100.0:
            raise ValueError(
                f"sample_point (={sample_point}) must be in the range [50...100)%."
            )

        first_brp = -(-limits.brp_min // limits.brp_inc) * limits.brp_inc
        for brp in range(first_brp, limits.brp_max + 1, limits.brp_inc):
            nbt = round(f_clock / (bitrate * brp))
            if nbt < 8:
                break

            effective_bitrate = f_clock / (nbt * brp)
            if abs(effective_bitrate - bitrate) > bitrate / 256:
                continue

            segments = _nearest_segments(
                bit_time=nbt,
                sample_point=sample_point,
                tseg1_min=limits.tseg1_min,
                tseg1_max=limits.tseg1_max,
                tseg2_min=limits.tseg2_min,
                tseg2_max=limits.tseg2_max,
            )
            if segments is None:
                continue

            tseg1, tseg2 = segments
            sjw = min(tseg1 - 1, tseg2, limits.sjw_max)

            try:
                yield BitTiming(
                    f_clock=f_clock,
                    brp=brp,
                    tseg1=tseg1,
                    tseg2=tseg2,
                    sjw=sjw,
                    strict=strict,
                )
            except ValueError:
                continue

    @classmethod
    def from_sample_point(
        cls,
        f_clock: int,
        bitrate: int,
        sample_point: float = 69.0,
        limits: BitTimingLimits | None = None,
    ) -> "BitTiming":
        """Create a :class:`~can.BitTiming` instance for a sample point.

        This function tries to find bit timings, which are close to the requested
        sample point. If several solutions exist, the one with the most accurate
        bitrate is preferred, then the one closest to the requested sample point.
        It does not take physical bus properties into account, so the
        calculated bus timings might not work properly for you.

        The :func:`oscillator_tolerance` function might be helpful to evaluate the
        bus timings.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int bitrate:
            Bitrate in bit/s.
        :param float sample_point:
            The sample point value in percent, in the range [50...100).
        :param limits:
            The register limits of the controller; pass the ranges the datasheet
            reports to solve clocks the defaults cannot. ``None`` (the default) uses
            the ISO 11898-1 minimum ranges and keeps the result within strict mode.
        :raises ValueError:
            if the arguments are invalid.
        """

        if not 50.0 <= sample_point < 100.0:
            raise ValueError(
                f"sample_point (={sample_point}) must be in the range [50...100)%."
            )

        possible_solutions: list[BitTiming] = list(
            cls.iterate_from_sample_point(f_clock, bitrate, sample_point, limits=limits)
        )

        if not possible_solutions:
            raise ValueError("No suitable bit timings found.")

        # prefer the most accurate bitrate, then the lowest sample point deviation,
        # then the lowest prescaler
        return min(
            possible_solutions,
            key=lambda x: (
                abs(x.f_clock / (x.nbt * x.brp) - bitrate),
                abs(x.sample_point - sample_point),
                x.brp,
            ),
        )

    @property
    def f_clock(self) -> int:
        """The CAN system clock frequency in Hz."""
        return self._data["f_clock"]

    @property
    def bitrate(self) -> int:
        """Bitrate in bits/s."""
        return round(self.f_clock / (self.nbt * self.brp))

    @property
    def brp(self) -> int:
        """Bit Rate Prescaler."""
        return self._data["brp"]

    @property
    def tq(self) -> int:
        """Time quantum in nanoseconds"""
        return round(self.brp / self.f_clock * 1e9)

    @property
    def nbt(self) -> int:
        """Nominal Bit Time."""
        return 1 + self.tseg1 + self.tseg2

    @property
    def tseg1(self) -> int:
        """Time segment 1.

        The number of quanta from (but not including) the Sync Segment to the sampling point.
        """
        return self._data["tseg1"]

    @property
    def tseg2(self) -> int:
        """Time segment 2.

        The number of quanta from the sampling point to the end of the bit.
        """
        return self._data["tseg2"]

    @property
    def sjw(self) -> int:
        """Synchronization Jump Width."""
        return self._data["sjw"]

    @property
    def nof_samples(self) -> int:
        """Number of samples (1 or 3)."""
        return self._data["nof_samples"]

    @property
    def sample_point(self) -> float:
        """Sample point in percent."""
        return 100.0 * (1 + self.tseg1) / (1 + self.tseg1 + self.tseg2)

    @property
    def btr0(self) -> int:
        """Bit timing register 0 for SJA1000.

        :raises ValueError:
            if brp or sjw do not fit into the register.
        """
        if self.brp > 64:
            raise ValueError(f"brp (={self.brp}) cannot be encoded in BTR0 (max. 64).")
        if self.sjw > 4:
            raise ValueError(f"sjw (={self.sjw}) cannot be encoded in BTR0 (max. 4).")
        return (self.sjw - 1) << 6 | self.brp - 1

    @property
    def btr1(self) -> int:
        """Bit timing register 1 for SJA1000.

        :raises ValueError:
            if tseg1 or tseg2 do not fit into the register.
        """
        if self.tseg1 > 16:
            raise ValueError(
                f"tseg1 (={self.tseg1}) cannot be encoded in BTR1 (max. 16)."
            )
        if self.tseg2 > 8:
            raise ValueError(
                f"tseg2 (={self.tseg2}) cannot be encoded in BTR1 (max. 8)."
            )
        sam = 1 if self.nof_samples == 3 else 0
        return sam << 7 | (self.tseg2 - 1) << 4 | self.tseg1 - 1

    def oscillator_tolerance(
        self,
        node_loop_delay_ns: float = 250.0,
        bus_length_m: float = 10.0,
    ) -> float:
        """Oscillator tolerance in percent according to ISO 11898-1.

        :param float node_loop_delay_ns:
            Transceiver loop delay in nanoseconds.
        :param float bus_length_m:
            Bus length in meters.
        :returns:
            The maximum permissible oscillator tolerance in percent. A value of 0.0
            means that the propagation delay does not fit into time segment 1.
        """
        delay_per_meter = 5
        bidirectional_propagation_delay_ns = 2 * (
            node_loop_delay_ns + delay_per_meter * bus_length_m
        )

        # use the exact time quantum, self.tq is rounded to integer nanoseconds
        tq_ns = self.brp * 1_000_000_000 / self.f_clock
        prop_seg = math.ceil(bidirectional_propagation_delay_ns / tq_ns)
        nom_phase_seg1 = self.tseg1 - prop_seg
        nom_phase_seg2 = self.tseg2
        df_clock_list = [
            _oscillator_tolerance_condition_1(nom_sjw=self.sjw, nbt=self.nbt),
            _oscillator_tolerance_condition_2(
                nbt=self.nbt,
                nom_phase_seg1=nom_phase_seg1,
                nom_phase_seg2=nom_phase_seg2,
            ),
        ]
        return max(0.0, min(df_clock_list) * 100)

    def recreate_with_f_clock(self, f_clock: int) -> "BitTiming":
        """Return a new :class:`~can.BitTiming` instance with the given *f_clock* but the same
        bit rate and sample point.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :raises ValueError:
            if no suitable bit timings were found.
        """
        # try the most simple solution first: another bitrate prescaler
        try:
            return BitTiming.from_bitrate_and_segments(
                f_clock=f_clock,
                bitrate=self.bitrate,
                tseg1=self.tseg1,
                tseg2=self.tseg2,
                sjw=self.sjw,
                nof_samples=self.nof_samples,
                strict=True,
            )
        except ValueError:
            pass

        # create a new timing instance with the same sample point
        bt = BitTiming.from_sample_point(
            f_clock=f_clock, bitrate=self.bitrate, sample_point=self.sample_point
        )
        if abs(bt.sample_point - self.sample_point) > 1.0:
            raise ValueError(
                "f_clock change failed because of sample point discrepancy."
            )
        # adapt synchronization jump width, so it has the same size relative to bit time as self
        sjw = round(self.sjw / self.nbt * bt.nbt)
        sjw = max(1, min(4, bt.tseg1 - 1, bt.tseg2, sjw))
        bt._data["sjw"] = sjw  # pylint: disable=protected-access
        bt._data["nof_samples"] = self.nof_samples  # pylint: disable=protected-access
        bt._validate()  # pylint: disable=protected-access
        return bt

    def __str__(self) -> str:
        try:
            btr = f"{self.btr0:02X}{self.btr1:02X}h"
        except ValueError:
            btr = "n/a"
        segments = [
            f"BR: {self.bitrate:_} bit/s",
            f"SP: {self.sample_point:.2f}%",
            f"BRP: {self.brp}",
            f"TSEG1: {self.tseg1}",
            f"TSEG2: {self.tseg2}",
            f"SJW: {self.sjw}",
            f"BTR: {btr}",
            f"CLK: {self.f_clock / 1e6:.0f}MHz",
        ]
        return ", ".join(segments)

    def __repr__(self) -> str:
        args = ", ".join(f"{key}={value}" for key, value in self.items())
        return f"can.{self.__class__.__name__}({args})"

    def __getitem__(self, key: str) -> int:
        return cast("int", self._data.__getitem__(key))

    def __len__(self) -> int:
        return self._data.__len__()

    def __iter__(self) -> Iterator[str]:
        return self._data.__iter__()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BitTiming):
            return False

        return self._data == other._data

    def __hash__(self) -> int:
        return tuple(self._data.values()).__hash__()
