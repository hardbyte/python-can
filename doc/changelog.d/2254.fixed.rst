Fixed ``with can.ThreadSafeBus(...) as bus`` returning the wrapped bus, and ``for msg in bus`` reading from it. Both
bypassed the locks of the ``ThreadSafeBus``.
