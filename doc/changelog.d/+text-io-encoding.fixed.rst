Fixed the text log readers and writers (ASC, CSV, candump ``.log``, TRC and ``Printer``) ignoring the
``encoding`` argument when they open a file by path. Files were always read and written with the locale
encoding, so for example an ASC file with Windows-1252 comments could not be read on a UTF-8 system.
Compressed ``.gz`` files are not affected by this change.
