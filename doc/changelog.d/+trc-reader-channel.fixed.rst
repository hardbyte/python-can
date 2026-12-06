Fixed :class:`~can.TRCReader` to convert 1-based TRC bus numbers to 0-based
:attr:`can.Message.channel` values, matching :class:`~can.TRCWriter`,
:class:`~can.ASCReader` and :class:`~can.BLFReader`, so ``can_logconvert``
keeps positive bus numbers when converting from ``.trc`` to ``.asc``.
Note that this changes the channels read from ``.trc`` files: bus ``N`` now
reads as channel ``N - 1`` (bus ``1`` becomes ``0``), bus ``0`` reads as
``None``, and files without a bus column read as channel ``0`` instead of ``1``.
