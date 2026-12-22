Fixed ``CSVWriter`` with ``append=True`` (``can.logger --append``) not writing the header line to a new or empty file, so that
``CSVReader`` skipped the first message.
