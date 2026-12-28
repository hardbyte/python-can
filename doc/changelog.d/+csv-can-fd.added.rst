Added support for CAN FD messages to ``CSVWriter`` and ``CSVReader``. The writer adds the columns ``fd``, ``bitrate_switch`` and
``error_state_indicator``. Files without these columns can still be read.
