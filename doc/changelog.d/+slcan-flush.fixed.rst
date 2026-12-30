Fixed ``slcanBus.flush()`` leaving frames queued by ``get_version()`` or
``get_serial_number()`` available to the next ``recv()`` call.
