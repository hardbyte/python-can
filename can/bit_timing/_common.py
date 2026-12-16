def _validate_positive(name: str, value: int) -> None:
    """Raise a :class:`ValueError` if *value* is not greater than zero."""
    if value <= 0:
        raise ValueError(f"{name} (={value}) must be greater than 0.")


def _validate_segments(
    brp: int, tseg1: int, tseg2: int, sjw: int, prefix: str = ""
) -> None:
    """Check the structural requirements that every bit timing must fulfil."""
    for name, value in (("brp", brp), ("tseg1", tseg1), ("tseg2", tseg2), ("sjw", sjw)):
        if value < 1:
            raise ValueError(f"{prefix}{name} (={value}) must be at least 1.")

    # SJW must not exceed either phase buffer segment; Phase_Seg1 is part of tseg1
    for name, value in (("tseg1", tseg1), ("tseg2", tseg2)):
        if sjw > value:
            raise ValueError(
                f"{prefix}sjw (={sjw}) must not be greater than "
                f"{prefix}{name} (={value})."
            )


def _nearest_segments(
    bit_time: int,
    sample_point: float,
    *,
    tseg1_min: int,
    tseg1_max: int,
    tseg2_min: int,
    tseg2_max: int,
) -> tuple[int, int] | None:
    """Split *bit_time* into the (tseg1, tseg2) pair closest to *sample_point*.

    Both segments stay within the given ranges and the sample point is at
    least 50 %. Return ``None`` if no split fits these limits.
    """
    # strict mode requires a sample point of at least 50 %
    low = max(tseg1_min, bit_time - 1 - tseg2_max, (bit_time + 1) // 2 - 1)
    high = min(tseg1_max, bit_time - 1 - tseg2_min)
    if low > high:
        return None

    # the sample point lies after 1 + tseg1 time quanta
    tseg1 = round(sample_point / 100 * bit_time) - 1
    tseg1 = min(max(tseg1, low), high)
    return tseg1, bit_time - 1 - tseg1


def _validate_sjw_with_prop_seg(sjw: int, tseg1: int, prefix: str = "") -> None:
    """Check SJW against Phase_Seg1 for bit times with a propagation segment.

    In the nominal bit time, tseg1 contains at least one time quantum of
    propagation segment, so Phase_Seg1 and therefore SJW is at most ``tseg1 - 1``.
    """
    if sjw > tseg1 - 1:
        raise ValueError(
            f"{prefix}sjw (={sjw}) must be less than {prefix}tseg1 (={tseg1}), "
            f"because {prefix}tseg1 contains at least one quantum of propagation segment."
        )


def _oscillator_tolerance_condition_1(nom_sjw: int, nbt: int) -> float:
    """Arbitration phase - resynchronization"""
    return nom_sjw / (2 * 10 * nbt)


def _oscillator_tolerance_condition_2(
    nbt: int, nom_phase_seg1: int, nom_phase_seg2: int
) -> float:
    """Arbitration phase - sampling of bit after error flag"""
    return min(nom_phase_seg1, nom_phase_seg2) / (2 * (13 * nbt - nom_phase_seg2))


def _oscillator_tolerance_condition_3(data_sjw: int, dbt: int) -> float:
    """Data phase - resynchronization"""
    return data_sjw / (2 * 10 * dbt)


def _oscillator_tolerance_condition_4(
    nom_phase_seg1: int,
    nom_phase_seg2: int,
    data_phase_seg2: int,
    nbt: int,
    dbt: int,
    data_brp: int,
    nom_brp: int,
) -> float:
    """Data phase - sampling of bit after error flag"""
    return min(nom_phase_seg1, nom_phase_seg2) / (
        2 * ((6 * dbt - data_phase_seg2) * data_brp / nom_brp + 7 * nbt)
    )


def _oscillator_tolerance_condition_5(
    data_sjw: int,
    data_brp: int,
    nom_brp: int,
    nom_phase_seg2: int,
    data_phase_seg2: int,
    nbt: int,
    dbt: int,
) -> float:
    """Data phase - bit rate switch"""
    max_correctable_phase_shift = data_sjw - max(0.0, nom_brp / data_brp - 1)
    time_between_resync = 2 * (
        (2 * nbt - nom_phase_seg2) * nom_brp / data_brp + data_phase_seg2 + 4 * dbt
    )
    return max_correctable_phase_shift / time_between_resync
