Fixed ``TRCReader`` aborting the whole read with a ``ValueError`` (or ``KeyError`` for a missing data column)
on a malformed message line, for example a non-hex arbitration ID or data byte. Such lines are now logged
and skipped, as truncated lines already were, and the remaining messages are still read.
