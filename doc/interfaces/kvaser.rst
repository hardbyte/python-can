.. _kvaserdoc:

Kvaser's CANLIB
===============

`Kvaser <http://www.kvaser.com>`__'s CANLib SDK for Windows (also available on
Linux).

Bus
---

.. autoclass:: can.interfaces.kvaser.canlib.KvaserBus
    :members:
    :exclude-members: get_stats


``can.detect_available_configs(interfaces="kvaser")`` reports whether each
channel supports ISO CAN FD (``fd=True``) in ``supports_fd``. If CANlib cannot
determine support, the channel is still listed without this key.


Internals
---------

The Kvaser :class:`~can.Bus` object with a physical CAN Bus can be operated in two
modes; ``single_handle`` mode with one shared bus handle used for both reading and
writing to the CAN bus, or with two separate bus handles.
Two separate handles are needed if receiving and sending messages in
different threads (see `Kvaser documentation
<http://www.kvaser.com/canlib-webhelp/page_user_guide_threads_applications.html>`_).


.. warning:: Any objects inheriting from `Bus`_ should *not* directly
        use the interface handle(/s).


Message filtering
~~~~~~~~~~~~~~~~~

The Kvaser driver keeps one acceptance filter per handle for 11-bit identifiers
and an independent one for 29-bit identifiers. If one filter is requested,
python-can sets it as the 29-bit filter if ``extended`` is true, otherwise as
the 11-bit filter, and clears the other one. Messages of the other identifier
type then pass the driver, so the ``recv`` method also checks every received
message against the filter in Python code.
If more than one filter is needed, these will be handled in Python code
in the ``recv`` method. A message that does not match any of the filters is
skipped, and ``recv()`` returns None if no matching message arrives before
the timeout.


Custom methods
~~~~~~~~~~~~~~

This section contains Kvaser driver specific methods.


.. automethod:: can.interfaces.kvaser.canlib.KvaserBus.get_stats
.. autoclass::  can.interfaces.kvaser.structures.BusStatistics
    :members:
