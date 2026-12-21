"""Bit timing configurations for classic CAN and CAN FD."""

from ._classic import BitTiming, BitTimingLimits
from ._fd import BitTimingFd

__all__ = ["BitTiming", "BitTimingFd", "BitTimingLimits"]
