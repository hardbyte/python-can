``TRCWriter`` now raises a ``ValueError`` when it is used with ``append=True``, like ``ASCWriter`` and ``MF4Writer``. Before,
it silently overwrote the existing file, for example with ``can_logger --append -f log.trc``.
