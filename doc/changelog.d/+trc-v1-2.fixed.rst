Fixed ``TRCReader`` reading TRC version 1.2 files with the version 1.0 column layout, which failed on the
bus and type columns. Version 1.2 files are now read with their own layout, and a ``$STARTTIME`` value that
ends with a semicolon, as in the version 1.2 example of the format description, is accepted.
