"""Bit timing configuration for CAN FD."""

import math
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, cast

from ._common import (
    _nearest_segments,
    _oscillator_tolerance_condition_1,
    _oscillator_tolerance_condition_2,
    _oscillator_tolerance_condition_3,
    _oscillator_tolerance_condition_4,
    _oscillator_tolerance_condition_5,
    _validate_positive,
    _validate_segments,
    _validate_sjw_with_prop_seg,
)

if TYPE_CHECKING:
    from can.typechecking import BitTimingFdDict


class BitTimingFd(Mapping[str, int]):
    """Representation of a bit timing configuration for a CAN FD bus.

    The class can be constructed in multiple ways, depending on the information
    available. The preferred way is using CAN clock frequency, bit rate prescaler, tseg1,
    tseg2 and sjw for both the arbitration (nominal) and data phase::

        can.BitTimingFd(
            f_clock=80_000_000,
            nom_brp=1,
            nom_tseg1=59,
            nom_tseg2=20,
            nom_sjw=10,
            data_brp=1,
            data_tseg1=6,
            data_tseg2=3,
            data_sjw=2,
        )

    Alternatively you can set the bit rates instead of the bit rate prescalers::

        can.BitTimingFd.from_bitrate_and_segments(
            f_clock=80_000_000,
            nom_bitrate=1_000_000,
            nom_tseg1=59,
            nom_tseg2=20,
            nom_sjw=10,
            data_bitrate=8_000_000,
            data_tseg1=6,
            data_tseg2=3,
            data_sjw=2,
        )

    It is also possible to calculate the timings for a given
    pair of arbitration and data sample points::

        can.BitTimingFd.from_sample_point(
            f_clock=80_000_000,
            nom_bitrate=1_000_000,
            nom_sample_point=75.0,
            data_bitrate=8_000_000,
            data_sample_point=70.0,
        )
    """

    def __init__(  # pylint: disable=too-many-arguments
        self,
        f_clock: int,
        nom_brp: int,
        nom_tseg1: int,
        nom_tseg2: int,
        nom_sjw: int,
        data_brp: int,
        data_tseg1: int,
        data_tseg2: int,
        data_sjw: int,
        strict: bool = False,
    ) -> None:
        """
        Initialize a BitTimingFd instance with the specified parameters.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int nom_brp:
            Nominal (arbitration) phase bitrate prescaler.
        :param int nom_tseg1:
            Nominal phase Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int nom_tseg2:
            Nominal phase Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int nom_sjw:
            The Synchronization Jump Width for the nominal phase. This value determines
            the maximum number of time quanta that the controller can resynchronize every bit.
        :param int data_brp:
            Data phase bitrate prescaler.
        :param int data_tseg1:
            Data phase Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int data_tseg2:
            Data phase Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int data_sjw:
            The Synchronization Jump Width for the data phase. This value determines
            the maximum number of time quanta that the controller can resynchronize every bit.
        :param bool strict:
            If True, restrict bit timings to the minimum configuration ranges, which
            every CAN controller compliant with ISO 11898-1 has to support, and
            require a sample point of at least 50% and a data phase SJW of at least
            ``nom_brp // data_brp``, so that it is large enough to correct the phase
            error the bit rate switch can cause. This can be used to ensure
            compatibility across a wide variety of CAN hardware. If False, only the
            structural requirements are checked.
        :raises ValueError:
            if the arguments are invalid.
        """
        self._data: BitTimingFdDict = {
            "f_clock": f_clock,
            "nom_brp": nom_brp,
            "nom_tseg1": nom_tseg1,
            "nom_tseg2": nom_tseg2,
            "nom_sjw": nom_sjw,
            "data_brp": data_brp,
            "data_tseg1": data_tseg1,
            "data_tseg2": data_tseg2,
            "data_sjw": data_sjw,
        }
        self._validate()
        if strict:
            self._restrict_to_minimum_range()

    def _validate(self) -> None:
        _validate_positive("f_clock", self.f_clock)
        _validate_segments(
            brp=self.nom_brp,
            tseg1=self.nom_tseg1,
            tseg2=self.nom_tseg2,
            sjw=self.nom_sjw,
            prefix="nom_",
        )
        _validate_segments(
            brp=self.data_brp,
            tseg1=self.data_tseg1,
            tseg2=self.data_tseg2,
            sjw=self.data_sjw,
            prefix="data_",
        )

        if self.data_bitrate < self.nom_bitrate:
            raise ValueError(
                f"data_bitrate (={self.data_bitrate}) must be greater than or "
                f"equal to nom_bitrate (={self.nom_bitrate})"
            )

    def _restrict_to_minimum_range(self) -> None:
        # restrict to minimum required range as defined in ISO 11898
        if not 1 <= self.nom_brp <= 32:
            raise ValueError(f"nom_brp (={self.nom_brp}) must be in [1...32].")

        if not 1 <= self.data_brp <= 32:
            raise ValueError(f"data_brp (={self.data_brp}) must be in [1...32].")

        if not 8 <= self.nbt <= 80:
            raise ValueError(f"Nominal bit time (={self.nbt}) must be in [8...80]")

        if not 5 <= self.dbt <= 25:
            raise ValueError(f"Data bit time (={self.dbt}) must be in [5...25]")

        if not 1 <= self.data_tseg1 <= 16:
            raise ValueError(f"data_tseg1 (={self.data_tseg1}) must be in [1...16].")

        if not 2 <= self.data_tseg2 <= 8:
            raise ValueError(f"data_tseg2 (={self.data_tseg2}) must be in [2...8].")

        if not 1 <= self.data_sjw <= 8:
            raise ValueError(f"data_sjw (={self.data_sjw}) must be in [1...8].")

        min_data_sjw = _min_data_sjw(nom_brp=self.nom_brp, data_brp=self.data_brp)
        if self.data_sjw < min_data_sjw:
            raise ValueError(
                f"data_sjw (={self.data_sjw}) must be at least nom_brp // data_brp "
                f"(={min_data_sjw}) to correct the phase error "
                f"the bit rate switch can cause."
            )

        if self.nom_brp == self.data_brp:
            # shared prescaler
            if not 2 <= self.nom_tseg1 <= 128:
                raise ValueError(f"nom_tseg1 (={self.nom_tseg1}) must be in [2...128].")

            if not 2 <= self.nom_tseg2 <= 32:
                raise ValueError(f"nom_tseg2 (={self.nom_tseg2}) must be in [2...32].")

            if not 1 <= self.nom_sjw <= 32:
                raise ValueError(f"nom_sjw (={self.nom_sjw}) must be in [1...32].")
        else:
            # separate prescaler
            if not 2 <= self.nom_tseg1 <= 64:
                raise ValueError(f"nom_tseg1 (={self.nom_tseg1}) must be in [2...64].")

            if not 2 <= self.nom_tseg2 <= 16:
                raise ValueError(f"nom_tseg2 (={self.nom_tseg2}) must be in [2...16].")

            if not 1 <= self.nom_sjw <= 16:
                raise ValueError(f"nom_sjw (={self.nom_sjw}) must be in [1...16].")

        _validate_sjw_with_prop_seg(
            sjw=self.nom_sjw, tseg1=self.nom_tseg1, prefix="nom_"
        )

        if self.nom_sample_point < 50.0:
            raise ValueError(
                f"The arbitration sample point must be greater than or equal to 50% "
                f"(nom_sample_point={self.nom_sample_point:.2f}%)."
            )

        if self.data_sample_point < 50.0:
            raise ValueError(
                f"The data sample point must be greater than or equal to 50% "
                f"(data_sample_point={self.data_sample_point:.2f}%)."
            )

    @classmethod
    def from_bitrate_and_segments(  # pylint: disable=too-many-arguments
        cls,
        f_clock: int,
        nom_bitrate: int,
        nom_tseg1: int,
        nom_tseg2: int,
        nom_sjw: int,
        data_bitrate: int,
        data_tseg1: int,
        data_tseg2: int,
        data_sjw: int,
        strict: bool = False,
    ) -> "BitTimingFd":
        """
        Create a :class:`~can.BitTimingFd` instance with the bitrates and segments lengths.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int nom_bitrate:
            Nominal (arbitration) phase bitrate in bit/s.
        :param int nom_tseg1:
            Nominal phase Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int nom_tseg2:
            Nominal phase Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int nom_sjw:
            The Synchronization Jump Width for the nominal phase. This value determines
            the maximum number of time quanta that the controller can resynchronize every bit.
        :param int data_bitrate:
            Data phase bitrate in bit/s.
        :param int data_tseg1:
            Data phase Time segment 1, that is, the number of quanta from (but not including)
            the Sync Segment to the sampling point.
        :param int data_tseg2:
            Data phase Time segment 2, that is, the number of quanta from the sampling
            point to the end of the bit.
        :param int data_sjw:
            The Synchronization Jump Width for the data phase. This value determines
            the maximum number of time quanta that the controller can resynchronize every bit.
        :param bool strict:
            If True, restrict bit timings to the minimum configuration ranges, which
            every CAN controller compliant with ISO 11898-1 has to support, and
            require a sample point of at least 50% and a data phase SJW of at least
            ``nom_brp // data_brp``, so that it is large enough to correct the phase
            error the bit rate switch can cause. This can be used to ensure
            compatibility across a wide variety of CAN hardware. If False, only the
            structural requirements are checked.
        :raises ValueError:
            if the arguments are invalid.
        """
        _validate_positive("nom_bitrate", nom_bitrate)
        _validate_positive("data_bitrate", data_bitrate)
        try:
            nom_brp = round(f_clock / (nom_bitrate * (1 + nom_tseg1 + nom_tseg2)))
            data_brp = round(f_clock / (data_bitrate * (1 + data_tseg1 + data_tseg2)))
        except ZeroDivisionError:
            raise ValueError("Invalid inputs.") from None

        bt = cls(
            f_clock=f_clock,
            nom_brp=nom_brp,
            nom_tseg1=nom_tseg1,
            nom_tseg2=nom_tseg2,
            nom_sjw=nom_sjw,
            data_brp=data_brp,
            data_tseg1=data_tseg1,
            data_tseg2=data_tseg2,
            data_sjw=data_sjw,
            strict=strict,
        )

        if abs(bt.nom_bitrate - nom_bitrate) > nom_bitrate / 256:
            raise ValueError(
                f"the effective nom. bitrate (={bt.nom_bitrate}) diverges "
                f"from the requested nom. bitrate (={nom_bitrate})"
            )

        if abs(bt.data_bitrate - data_bitrate) > data_bitrate / 256:
            raise ValueError(
                f"the effective data bitrate (={bt.data_bitrate}) diverges "
                f"from the requested data bitrate (={data_bitrate})"
            )

        return bt

    @classmethod
    def iterate_from_sample_point(
        cls,
        f_clock: int,
        nom_bitrate: int,
        nom_sample_point: float,
        data_bitrate: int,
        data_sample_point: float,
    ) -> Iterator["BitTimingFd"]:
        """Create an :class:`~can.BitTimingFd` iterator with all the solutions for a sample point.

        All returned timings are valid in strict mode, and their data phase SJW
        is large enough to correct the phase error the bit rate switch can cause.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int nom_bitrate:
            Nominal bitrate in bit/s.
        :param float nom_sample_point:
            The sample point value of the arbitration phase in percent,
            in the range [50...100).
        :param int data_bitrate:
            Data bitrate in bit/s.
        :param float data_sample_point:
            The sample point value of the data phase in percent,
            in the range [50...100).
        :raises ValueError:
            if the arguments are invalid.
        """
        _validate_positive("nom_bitrate", nom_bitrate)
        _validate_positive("data_bitrate", data_bitrate)

        if not 50.0 <= nom_sample_point < 100.0:
            raise ValueError(
                f"nom_sample_point (={nom_sample_point}) must be in the range [50...100)%."
            )

        if not 50.0 <= data_sample_point < 100.0:
            raise ValueError(
                f"data_sample_point (={data_sample_point}) must be in the range [50...100)%."
            )

        for nom_brp in range(1, 257):
            nbt = round(f_clock / (nom_bitrate * nom_brp))
            if nbt < 1:
                break

            effective_nom_bitrate = f_clock / (nbt * nom_brp)
            if abs(effective_nom_bitrate - nom_bitrate) > nom_bitrate / 256:
                continue

            for data_brp in range(1, 257):
                dbt = round(f_clock / (data_bitrate * data_brp))
                if dbt < 1:
                    break

                effective_data_bitrate = f_clock / (dbt * data_brp)
                if abs(effective_data_bitrate - data_bitrate) > data_bitrate / 256:
                    continue

                # in strict mode, a shared prescaler allows longer nominal segments
                shared_prescaler = nom_brp == data_brp
                nom_segments = _nearest_segments(
                    bit_time=nbt,
                    sample_point=nom_sample_point,
                    tseg1_min=2,
                    tseg1_max=128 if shared_prescaler else 64,
                    tseg2_min=2,
                    tseg2_max=32 if shared_prescaler else 16,
                )
                data_segments = _nearest_segments(
                    bit_time=dbt,
                    sample_point=data_sample_point,
                    tseg1_min=1,
                    tseg1_max=16,
                    # data_sjw must not exceed data_tseg2
                    tseg2_min=max(2, _min_data_sjw(nom_brp=nom_brp, data_brp=data_brp)),
                    tseg2_max=8,
                )
                if nom_segments is None or data_segments is None:
                    continue

                nom_tseg1, nom_tseg2 = nom_segments
                nom_sjw = min(nom_tseg1 - 1, nom_tseg2, 128)

                data_tseg1, data_tseg2 = data_segments

                # unlike the arbitration phase, the data phase may have no
                # propagation segment, so SJW may be as large as data_tseg1
                data_sjw = min(data_tseg1, data_tseg2, 16)

                try:
                    bt = BitTimingFd(
                        f_clock=f_clock,
                        nom_brp=nom_brp,
                        nom_tseg1=nom_tseg1,
                        nom_tseg2=nom_tseg2,
                        nom_sjw=nom_sjw,
                        data_brp=data_brp,
                        data_tseg1=data_tseg1,
                        data_tseg2=data_tseg2,
                        data_sjw=data_sjw,
                        strict=True,
                    )
                    yield bt
                except ValueError:
                    continue

    @classmethod
    def from_sample_point(
        cls,
        f_clock: int,
        nom_bitrate: int,
        nom_sample_point: float,
        data_bitrate: int,
        data_sample_point: float,
    ) -> "BitTimingFd":
        """Create a :class:`~can.BitTimingFd` instance for a sample point.

        This function tries to find bit timings, which are close to the requested
        sample points. If several solutions exist, the one with the most accurate
        bitrates is preferred. Among these, a timing whose sample points deviate
        by at most 1 percentage point per phase from the best achievable sample
        points is preferred, then one using the same prescaler for both phases,
        then the one closest to the requested sample points.
        The requested sample points thus take precedence over a shared prescaler,
        although a shared prescaler improves the clock tolerance. If no timing
        lies within 1 percentage point of the best achievable sample points of
        both phases, a shared prescaler is preferred.
        It does not take physical bus properties into account, so the
        calculated bus timings might not work properly for you.

        The :func:`oscillator_tolerance` function might be helpful to evaluate the
        bus timings.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :param int nom_bitrate:
            Nominal bitrate in bit/s.
        :param float nom_sample_point:
            The sample point value of the arbitration phase in percent,
            in the range [50...100).
        :param int data_bitrate:
            Data bitrate in bit/s.
        :param float data_sample_point:
            The sample point value of the data phase in percent,
            in the range [50...100).
        :raises ValueError:
            if the arguments are invalid.
        """
        if not 50.0 <= nom_sample_point < 100.0:
            raise ValueError(
                f"nom_sample_point (={nom_sample_point}) must be in the range [50...100)%."
            )

        if not 50.0 <= data_sample_point < 100.0:
            raise ValueError(
                f"data_sample_point (={data_sample_point}) must be in the range [50...100)%."
            )

        possible_solutions: list[BitTimingFd] = list(
            cls.iterate_from_sample_point(
                f_clock,
                nom_bitrate,
                nom_sample_point,
                data_bitrate,
                data_sample_point,
            )
        )

        if not possible_solutions:
            raise ValueError("No suitable bit timings found.")

        def bitrate_error(x: BitTimingFd) -> float:
            return (
                abs(x.f_clock / (x.nbt * x.nom_brp) - nom_bitrate) / nom_bitrate
                + abs(x.f_clock / (x.dbt * x.data_brp) - data_bitrate) / data_bitrate
            )

        # only the timings with the most accurate bitrates are considered
        min_error = min(bitrate_error(x) for x in possible_solutions)
        accurate = [x for x in possible_solutions if bitrate_error(x) == min_error]
        best_nom = min(abs(x.nom_sample_point - nom_sample_point) for x in accurate)
        best_data = min(abs(x.data_sample_point - data_sample_point) for x in accurate)

        def preference(x: BitTimingFd) -> tuple[bool, bool, float, int, int]:
            nom_deviation = abs(x.nom_sample_point - nom_sample_point)
            data_deviation = abs(x.data_sample_point - data_sample_point)
            return (
                # sample points within 1 percentage point of the best achievable ones,
                # because the caller chose them, and ISO 11898-1 gives optimum clock
                # tolerance only if the nominal sample points also match those of the
                # other nodes; this keeps recreate_with_f_clock() within its 1 pp limit
                nom_deviation > best_nom + 1.0 or data_deviation > best_data + 1.0,
                # same time quantum in both phases for optimal clock tolerance
                x.nom_brp != x.data_brp,
                # closest sample points
                nom_deviation + data_deviation,
                # low prescalers
                abs(x.nom_brp - x.data_brp),
                x.nom_brp + x.data_brp,
            )

        return min(accurate, key=preference)

    @property
    def f_clock(self) -> int:
        """The CAN system clock frequency in Hz."""
        return self._data["f_clock"]

    @property
    def nom_bitrate(self) -> int:
        """Nominal (arbitration phase) bitrate."""
        return round(self.f_clock / (self.nbt * self.nom_brp))

    @property
    def nom_brp(self) -> int:
        """Prescaler value for the arbitration phase."""
        return self._data["nom_brp"]

    @property
    def nom_tq(self) -> int:
        """Nominal time quantum in nanoseconds"""
        return round(self.nom_brp / self.f_clock * 1e9)

    @property
    def nbt(self) -> int:
        """Number of time quanta in a bit of the arbitration phase."""
        return 1 + self.nom_tseg1 + self.nom_tseg2

    @property
    def nom_tseg1(self) -> int:
        """Time segment 1 value of the arbitration phase.

        This is the sum of the propagation time segment and the phase buffer segment 1.
        """
        return self._data["nom_tseg1"]

    @property
    def nom_tseg2(self) -> int:
        """Time segment 2 value of the arbitration phase. Also known as phase buffer segment 2."""
        return self._data["nom_tseg2"]

    @property
    def nom_sjw(self) -> int:
        """Synchronization jump width of the arbitration phase.

        The phase buffer segments may be shortened or lengthened by this value.
        """
        return self._data["nom_sjw"]

    @property
    def nom_sample_point(self) -> float:
        """Sample point of the arbitration phase in percent."""
        return 100.0 * (1 + self.nom_tseg1) / (1 + self.nom_tseg1 + self.nom_tseg2)

    @property
    def data_bitrate(self) -> int:
        """Bitrate of the data phase in bit/s."""
        return round(self.f_clock / (self.dbt * self.data_brp))

    @property
    def data_brp(self) -> int:
        """Prescaler value for the data phase."""
        return self._data["data_brp"]

    @property
    def data_tq(self) -> int:
        """Data time quantum in nanoseconds"""
        return round(self.data_brp / self.f_clock * 1e9)

    @property
    def dbt(self) -> int:
        """Number of time quanta in a bit of the data phase."""
        return 1 + self.data_tseg1 + self.data_tseg2

    @property
    def data_tseg1(self) -> int:
        """TSEG1 value of the data phase.

        This is the sum of the propagation time segment and the phase buffer segment 1.
        """
        return self._data["data_tseg1"]

    @property
    def data_tseg2(self) -> int:
        """TSEG2 value of the data phase. Also known as phase buffer segment 2."""
        return self._data["data_tseg2"]

    @property
    def data_sjw(self) -> int:
        """Synchronization jump width of the data phase.

        The phase buffer segments may be shortened or lengthened by this value.
        """
        return self._data["data_sjw"]

    @property
    def data_sample_point(self) -> float:
        """Sample point of the data phase in percent."""
        return 100.0 * (1 + self.data_tseg1) / (1 + self.data_tseg1 + self.data_tseg2)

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

        # use the exact time quantum, self.nom_tq is rounded to integer nanoseconds
        nom_tq_ns = self.nom_brp * 1_000_000_000 / self.f_clock
        prop_seg = math.ceil(bidirectional_propagation_delay_ns / nom_tq_ns)
        nom_phase_seg1 = self.nom_tseg1 - prop_seg
        nom_phase_seg2 = self.nom_tseg2

        data_phase_seg2 = self.data_tseg2

        df_clock_list = [
            _oscillator_tolerance_condition_1(nom_sjw=self.nom_sjw, nbt=self.nbt),
            _oscillator_tolerance_condition_2(
                nbt=self.nbt,
                nom_phase_seg1=nom_phase_seg1,
                nom_phase_seg2=nom_phase_seg2,
            ),
            _oscillator_tolerance_condition_3(data_sjw=self.data_sjw, dbt=self.dbt),
            _oscillator_tolerance_condition_4(
                nom_phase_seg1=nom_phase_seg1,
                nom_phase_seg2=nom_phase_seg2,
                data_phase_seg2=data_phase_seg2,
                nbt=self.nbt,
                dbt=self.dbt,
                data_brp=self.data_brp,
                nom_brp=self.nom_brp,
            ),
            _oscillator_tolerance_condition_5(
                data_sjw=self.data_sjw,
                data_brp=self.data_brp,
                nom_brp=self.nom_brp,
                data_phase_seg2=data_phase_seg2,
                nom_phase_seg2=nom_phase_seg2,
                nbt=self.nbt,
                dbt=self.dbt,
            ),
        ]
        return max(0.0, min(df_clock_list) * 100)

    def recreate_with_f_clock(self, f_clock: int) -> "BitTimingFd":
        """Return a new :class:`~can.BitTimingFd` instance with the given *f_clock* but the same
        bit rates and sample points.

        The data phase SJW of the returned timing is large enough to correct the
        phase error the bit rate switch can cause, even if the data phase SJW of
        this timing is too small.

        :param int f_clock:
            The CAN system clock frequency in Hz.
        :raises ValueError:
            if no suitable bit timings were found.
        """
        # try the most simple solution first: another bitrate prescaler
        try:
            return BitTimingFd.from_bitrate_and_segments(
                f_clock=f_clock,
                nom_bitrate=self.nom_bitrate,
                nom_tseg1=self.nom_tseg1,
                nom_tseg2=self.nom_tseg2,
                nom_sjw=self.nom_sjw,
                data_bitrate=self.data_bitrate,
                data_tseg1=self.data_tseg1,
                data_tseg2=self.data_tseg2,
                data_sjw=self.data_sjw,
                strict=True,
            )
        except ValueError:
            pass

        # create a new timing instance with the same sample points
        bt = BitTimingFd.from_sample_point(
            f_clock=f_clock,
            nom_bitrate=self.nom_bitrate,
            nom_sample_point=self.nom_sample_point,
            data_bitrate=self.data_bitrate,
            data_sample_point=self.data_sample_point,
        )
        if (
            abs(bt.nom_sample_point - self.nom_sample_point) > 1.0
            or abs(bt.data_sample_point - self.data_sample_point) > 1.0
        ):
            raise ValueError(
                "f_clock change failed because of sample point discrepancy."
            )
        # adapt synchronization jump width, so it has the same size relative to bit time as self
        nom_sjw = round(self.nom_sjw / self.nbt * bt.nbt)
        nom_sjw = max(1, min(bt.nom_tseg1 - 1, bt.nom_tseg2, nom_sjw))
        bt._data["nom_sjw"] = nom_sjw  # pylint: disable=protected-access
        data_sjw = round(self.data_sjw / self.dbt * bt.dbt)
        data_sjw = max(
            1,
            _min_data_sjw(nom_brp=bt.nom_brp, data_brp=bt.data_brp),
            min(bt.data_tseg1, bt.data_tseg2, data_sjw),
        )
        bt._data["data_sjw"] = data_sjw  # pylint: disable=protected-access
        bt._validate()  # pylint: disable=protected-access
        return bt

    def __str__(self) -> str:
        segments = [
            f"NBR: {self.nom_bitrate:_} bit/s",
            f"NSP: {self.nom_sample_point:.2f}%",
            f"NBRP: {self.nom_brp}",
            f"NTSEG1: {self.nom_tseg1}",
            f"NTSEG2: {self.nom_tseg2}",
            f"NSJW: {self.nom_sjw}",
            f"DBR: {self.data_bitrate:_} bit/s",
            f"DSP: {self.data_sample_point:.2f}%",
            f"DBRP: {self.data_brp}",
            f"DTSEG1: {self.data_tseg1}",
            f"DTSEG2: {self.data_tseg2}",
            f"DSJW: {self.data_sjw}",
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
        if not isinstance(other, BitTimingFd):
            return False

        return self._data == other._data

    def __hash__(self) -> int:
        return tuple(self._data.values()).__hash__()


def _min_data_sjw(nom_brp: int, data_brp: int) -> int:
    """Return the smallest data phase SJW that corrects the phase error
    the bit rate switch can cause."""
    return nom_brp // data_brp
