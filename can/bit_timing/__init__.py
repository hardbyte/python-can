"""Bit timing configurations for classic CAN and CAN FD."""

from ._classic import BitTiming
from ._fd import BitTimingFd

__all__ = ["BitTiming", "BitTimingFd"]
