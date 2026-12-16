The CANtact channels returned by ``can.detect_available_configs()`` are now channel numbers that ``can.Bus`` accepts, instead of ``"ch:0"`` strings that made it raise ``ValueError``.
