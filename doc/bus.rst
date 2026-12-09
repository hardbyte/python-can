.. _bus:

Bus
---

The :class:`~can.BusABC` class provides a wrapper around a physical or virtual CAN Bus.

An interface specific instance is created by calling the :func:`~can.Bus`
function with a particular ``interface``, for example::

    vector_bus = can.Bus(interface='vector', ...)

The created bus is then able to handle the interface specific software/hardware interactions
while giving the user the same top level API.

A thread safe bus wrapper is also available, see `Thread safe bus`_.


Transmitting
''''''''''''

Writing individual messages to the bus is done by calling the :meth:`~can.BusABC.send` method
and passing a :class:`~can.Message` instance.

.. code-block:: python
   :emphasize-lines: 8

   with can.Bus() as bus:
       msg = can.Message(
           arbitration_id=0xC0FFEE,
           data=[0, 25, 0, 1, 3, 1, 4, 1],
           is_extended_id=True
       )
       try:
           bus.send(msg)
           print(f"Message sent on {bus.channel_info}")
       except can.CanError:
           print("Message NOT sent")


Periodic sending is controlled by the :ref:`broadcast manager <bcm>`.

Receiving
'''''''''

Reading from the bus is achieved by either calling the :meth:`~can.BusABC.recv` method or
by directly iterating over the bus::

    with can.Bus() as bus:
        for msg in bus:
            print(msg.data)

Alternatively the :ref:`listeners_doc` api can be used, which is a list of various
:class:`~can.Listener` implementations that receive and handle messages from a :class:`~can.Notifier`.


Filtering
'''''''''

Message filtering can be set up for each bus. Where the interface supports it, this is carried
out in the hardware or kernel layer - not in Python. All messages that match at least one filter
are returned.

Example defining two filters, one to pass 11-bit ID ``0x451``, the other to pass 29-bit ID ``0xA0000``:

.. code-block:: python

    filters = [
        {"can_id": 0x451, "can_mask": 0x7FF, "extended": False},
        {"can_id": 0xA0000, "can_mask": 0x1FFFFFFF, "extended": True},
    ]
    bus = can.interface.Bus(channel="can0", interface="socketcan", can_filters=filters)


See :ref:`filtering_guide` for a more detailed explanation with examples,
and :meth:`~can.BusABC.set_filters` for the implementation.

.. _listen_only:

Listen-only mode
''''''''''''''''

A bus in listen-only mode only receives: it never puts frames, acknowledgements
or error frames on the wire, which makes it safe for passively logging a live
bus. Listen-only mode corresponds to the bus monitoring mode of
ISO 11898-1:2015, §10.14.

Listen-only mode is selected when the bus is created, with the ``listen_only``
argument, with ``listen_only = True`` in a :ref:`configuration file <configuration>`,
or with ``--listen-only`` on ``can.logger`` and ``can.viewer``. ``listen_only=False``
or ``--no-listen-only`` opens the bus in normal mode, overriding the configuration.
``listen_only=False`` is accepted by every interface, so a shared configuration
file can set it. The interfaces in the table below support listen-only mode; on
other interfaces, ``listen_only=True`` raises
:class:`~can.exceptions.CanInterfaceNotImplementedError`. If the mode cannot be
applied, :class:`~can.exceptions.CanInitializationError` is raised.

.. code-block:: python

    with can.Bus(interface="vector", channel=0, listen_only=True) as bus:
        for msg in bus:
            print(msg)

The :attr:`~can.BusABC.listen_only` property tells whether a bus is in listen-only
mode; if listen-only mode was not requested, it reports ``False``. Interfaces that
can switch the mode at runtime also allow setting it.

.. list-table::
    :header-rows: 1
    :widths: 12 18 10 20 40

    * - Interface
      - ``listen_only=None`` means
      - Switch at runtime
      - :meth:`~can.BusABC.send` in listen-only mode (raises
        :class:`~can.exceptions.CanOperationError`)
      - Notes
    * - ``cantact``
      - mode unchanged
      - no
      - raises
      -
    * - ``kvaser``
      - mode unchanged
      - no
      - raises
      - Silent mode is supported only by some CAN controllers (Kvaser CANlib
        help, "CAN Driver Modes"). A channel without init access is accepted
        only if it already is in the requested mode; otherwise
        :class:`~can.exceptions.CanInitializationError` is raised, for
        ``listen_only=False`` as well.
    * - ``nixnet``
      - mode unchanged
      - no
      - raises
      -
    * - ``pcan``
      - mode unchanged
      - yes
      - raises
      - On PCAN-LAN devices, the mode can only be set on the device itself.
    * - ``seeedstudio``
      - normal mode
      - no
      - raises, except with ``operation_mode="loopback"``
      - With ``operation_mode="loopback"``, sent frames are looped back by the
        device and not put on the bus.
    * - ``slcan``
      - normal mode
      - no
      - raises
      -
    * - ``systec``
      - normal mode
      - yes
      - raises
      -
    * - ``vector``
      - mode unchanged
      - no
      - raises, except with ``receive_own_messages=True``
      - With ``receive_own_messages=True``, a sent frame is received back as
        the bus's own message and is not put on the bus. ``listen_only=False``
        requests init access too, so other applications cannot change the
        channel settings while the bus is open. A channel without init access
        is accepted only if it already is in the requested mode; otherwise
        :class:`~can.exceptions.CanInitializationError` is raised, for
        ``listen_only=False`` as well.
    * - ``virtual``
      - normal mode
      - no
      - raises
      -

On ``socketcan``, set listen-only mode on the network interface, e.g.
``ip link set can0 type can bitrate 500000 listen-only on``. See
:ref:`businternals` for how a plugin interface declares support.

.. deprecated:: 4.7.0
    The interface specific ways to request listen-only mode are deprecated in favour
    of ``listen_only``: the ``monitor`` argument of ``cantact``, the ``driver_mode``
    argument of ``kvaser``, the ``"silent"`` and ``"loopback_and_silent"`` operation
    modes of ``seeedstudio``, the ``state`` argument and setting ``bus.state`` for
    ``pcan`` and ``systec``, and the ``--passive`` and ``--active`` arguments of
    ``can.logger``. If ``listen_only`` is also given, e.g. in a configuration file,
    and contradicts a deprecated option, :class:`ValueError` is raised.

.. versionchanged:: 4.7.0
    In listen-only mode, :meth:`~can.BusABC.send` raises
    :class:`~can.exceptions.CanOperationError` instead of passing the frame to the
    driver, except for the two cases in the table above.

Bus API
'''''''

.. autofunction:: can.Bus

.. autoclass:: can.BusABC
    :class-doc-from: class
    :members:
    :inherited-members:

.. autoclass:: can.BusState
    :members:
    :undoc-members:

.. autoclass:: can.bus.CanProtocol
    :members:
    :undoc-members:


Thread safe bus
'''''''''''''''

This thread safe version of the :class:`~can.BusABC` class can be used by multiple threads at once.
Sending and receiving is locked separately to avoid unnecessary delays.
Conflicting calls are executed by blocking until the bus is accessible.

It can be used exactly like the normal :class:`~can.BusABC`:

.. code-block:: python

    # 'socketcan' is only an example interface, it works with all the others too
    my_bus = can.ThreadSafeBus(interface='socketcan', channel='vcan0')
    my_bus.send(...)
    my_bus.recv(...)

.. autoclass:: can.ThreadSafeBus
    :members:
