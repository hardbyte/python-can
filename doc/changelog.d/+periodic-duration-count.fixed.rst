Fixed ``send_periodic()`` with a ``duration`` sending one message too few on the ``socketcan`` and ``ixxat`` interfaces for some
multiples of the period, for example 2 instead of 3 messages with ``period=0.1`` and ``duration=0.3``. On ``ixxat``, a
``duration`` shorter than the period no longer repeats the message endlessly.
