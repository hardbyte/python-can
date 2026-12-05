Notifier and Listeners
======================

.. _notifier:

Notifier
--------

The Notifier object is used as a message distributor for a bus. The Notifier
uses an event loop or creates a thread to read messages from the bus and
distributes them to listeners.

.. autoclass:: can.Notifier
    :members:

.. _listeners_doc:

Listener
--------

The Listener class is an "abstract" base class for any objects which wish to
register to receive notifications of new messages on the bus. A Listener can
be used in two ways; the default is to **call** the Listener with a new
message, or by calling the method **on_message_received**.

Listeners are registered with :ref:`notifier` object(s) which ensure they are
notified whenever a new message is received.

.. literalinclude:: ../examples/print_notifier.py
    :language: python
    :linenos:
    :emphasize-lines: 8,9


Subclasses of Listener that do not override **on_message_received** will cause
:class:`NotImplementedError` to be thrown when a message is received on
the CAN bus.

.. autoclass:: can.Listener
    :members:

There are some listeners that already ship together with `python-can`
and are listed below.
Some of them allow messages to be written to files, and the corresponding file
readers are also documented here.

.. note ::

    Please note that writing and the reading a message might not always yield a
    completely unchanged message again, since some properties are not (yet)
    supported by some file formats.

.. note ::

    Additional file formats for both reading/writing log files can be added via
    a plugin reader/writer. An external package can register a new reader
    by using the ``can.io.message_reader`` entry point. Similarly, a writer can
    be added using the ``can.io.message_writer`` entry point.

    The format of the entry point is ``reader_name=module:classname`` where ``classname``
    is a concrete implementation of :class:`~can.io.generic.MessageReader` or
    :class:`~can.io.generic.MessageWriter`.

    ::

     entry_points={
         'can.io.message_reader': [
            '.asc = my_package.io.asc:ASCReader'
        ]
     },


BufferedReader
--------------

Pass ``timeout=0`` to poll a buffered reader without waiting for a message::

    message = reader.get_message(timeout=0)
    if message is not None:
        print(message)

This removes the oldest queued message, if any. An empty queue returns ``None``
without waiting. A stopped reader can still be drained in the same way.

.. autoclass:: can.BufferedReader
    :members:

.. autoclass:: can.AsyncBufferedReader
    :members:


RedirectReader
--------------

.. autoclass:: can.RedirectReader
    :members:


BusLoadListener
---------------

The :class:`~can.BusLoadListener` estimates how busy the bus is from the frames it
receives, similar to ``canbusload`` from can-utils. The bus load is the share of a
sliding time window during which frames occupied the bus::

    import time

    import can

    with can.Bus(interface="socketcan", channel="can0") as bus:
        bus_load = can.BusLoadListener(bitrate=500_000, window=1.0)
        with can.Notifier(bus, [bus_load]):
            while True:
                time.sleep(1)
                print(f"bus load: {bus_load.get_bus_load():.1f} %")

For CAN FD buses with bitrate switching, pass the data bitrate as well, e.g.
``can.BusLoadListener(bitrate=500_000, data_bitrate=2_000_000)``, or the
:class:`~can.BitTimingFd` of the bus as ``timing``.

By default, each frame is counted with an upper bound on its number of stuff bits
(Davis et al., "Controller Area Network (CAN) schedulability analysis: Refuted,
revisited and revised", 2007). Real frames usually have fewer, so the result tends
to be higher than the real bus load. Pass ``bit_stuffing=False`` to leave dynamic
stuff bits out.

.. autoclass:: can.BusLoadListener
    :members:

The frame lengths that the listener uses are also available as functions:

.. autofunction:: can.bus_load.frame_bit_length

.. autofunction:: can.bus_load.frame_duration
