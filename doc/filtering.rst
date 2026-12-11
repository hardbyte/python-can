.. _filtering_guide:

Filtering Messages
==================

A CAN bus delivers every frame to every node. Most applications only care about
a few arbitration IDs, so python-can lets you attach *filters* to a bus so that
:meth:`~can.BusABC.recv` and iteration only return the frames you are interested in.
This guide explains how filters work, with worked examples.
See :meth:`~can.BusABC.set_filters` for the reference documentation.


How a filter matches
--------------------

A filter is a dictionary with the keys ``can_id``, ``can_mask`` and, optionally, ``extended``.
A received frame matches the filter if

.. code-block:: python

    received_id & can_mask == can_id & can_mask

In other words, ``can_mask`` selects the bits that must be compared, and ``can_id`` gives
the value those bits must have. Bits that are ``0`` in the mask are ignored ("don't care").

* ``can_mask = 0x7FF`` (all 11 bits set) matches exactly one standard ID.
* ``can_mask = 0x7F0`` ignores the lowest 4 bits, so it matches a block of 16 IDs.
* ``can_mask = 0x000`` ignores all bits, so it matches every ID.

Example: ``{"can_id": 0x120, "can_mask": 0x7F0}`` passes all IDs from ``0x120`` to ``0x12F``:

=============  =====================  ========================
Received ID    ``ID & 0x7F0``          Matches (``== 0x120``)?
=============  =====================  ========================
``0x120``      ``0x120``              yes
``0x123``      ``0x120``              yes
``0x12F``      ``0x120``              yes
``0x130``      ``0x130``              no
``0x220``      ``0x220``              no
=============  =====================  ========================


Standard and extended frames
----------------------------

The optional ``extended`` key restricts a filter to 11-bit (``False``) or
29-bit (``True``) identifiers. If it is left out, the filter matches standard
and extended frames alike, and the mask is applied to the full arbitration ID,
which has 29 bits for an extended frame. Bits that are ``0`` in the mask are
ignored here too, so a filter written with an 11-bit mask also passes extended
frames far outside its range, as long as their masked bits match:

.. code-block:: python

    import can

    # Only standard (11-bit) frames 0x120..0x12F
    filters = [{"can_id": 0x120, "can_mask": 0x7F0, "extended": False}]

    # Standard frames 0x120..0x12F, plus every extended frame with
    # ID & 0x7F0 == 0x120, such as 0x925 or 0x1ABCD123
    filters = [{"can_id": 0x120, "can_mask": 0x7F0}]

To filter extended frames, set ``"extended": True`` and use a 29-bit mask,
for example ``0x1FFFFFFF`` to match one exact ID.


Using several filters
---------------------

A frame is returned if it matches **at least one** filter, i.e. multiple filters are
combined with a logical OR:

.. code-block:: python

    import can

    filters = [
        {"can_id": 0x451, "can_mask": 0x7FF, "extended": False},      # exactly 0x451
        {"can_id": 0xA0000, "can_mask": 0x1FFFFFFF, "extended": True},  # exactly 0xA0000
    ]
    with can.Bus(interface="virtual", channel="demo", can_filters=filters) as bus:
        msg = bus.recv(timeout=1.0)  # None if no matching frame arrives within 1 s
        print(msg)

Filters can be passed when creating the bus (``can_filters=``), or changed later with
:meth:`~can.BusABC.set_filters`. Calling ``set_filters()`` without arguments, or with an
empty list, removes all filters so that every message is received again.


What you will see
-----------------

The following program applies the filter ``{"can_id": 0x120, "can_mask": 0x7F0, "extended": False}``
and sends seven frames. Only the frames that match are received:

.. code-block:: python

    import can

    filters = [{"can_id": 0x120, "can_mask": 0x7F0, "extended": False}]

    with can.Bus(interface="virtual", channel="demo", can_filters=filters) as rx, \
         can.Bus(interface="virtual", channel="demo") as tx:

        for arbitration_id, extended in [
            (0x120, False), (0x123, False), (0x12F, False), (0x130, False),
            (0x220, False), (0x120, True), (0x7FF, False),
        ]:
            tx.send(can.Message(arbitration_id=arbitration_id, is_extended_id=extended))

        while (msg := rx.recv(timeout=0.2)) is not None:
            print(hex(msg.arbitration_id), msg.is_extended_id)

Output::

    0x120 False
    0x123 False
    0x12f False

``0x130``, ``0x220`` and ``0x7FF`` fail the mask comparison, and the extended frame
with ID ``0x120`` is rejected because the filter has ``"extended": False``.


Hardware and software filtering
-------------------------------

Where the interface supports it, filters are applied by the kernel or the CAN hardware,
which reduces the load on your program. Otherwise python-can applies them in Python after the frame
has been received. In both cases the result is the same, but hardware filters may be
limited in number or in the masks they support, so check the documentation of your
:doc:`interface <interfaces>` for details.
