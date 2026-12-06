Fixed :class:`~can.TRCReader` to convert 1-based TRC bus numbers to 0-based
:attr:`can.Message.channel` values, matching :class:`~can.TRCWriter`,
:class:`~can.ASCReader` and :class:`~can.BLFReader`, so ``can_logconvert``
keeps bus numbers when converting from ``.trc``. A bus number of ``0`` reads
as ``None``, and files without a bus column read as channel ``0`` instead of
``1``. Note that channels read from ``.trc`` files are now one lower than
before (bus ``1`` becomes channel ``0``).
