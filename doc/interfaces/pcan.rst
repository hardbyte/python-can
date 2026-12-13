.. _pcandoc:

PCAN Basic API
==============

Interface to `Peak-System <https://www.peak-system.com>`__'s PCAN-Basic API.

Configuration
-------------

Here is an example configuration file for using `PCAN-USB <https://www.peak-system.com/PCAN-USB.199.0.html?&L=1>`_:

::

    [default]
    interface = pcan
    channel = PCAN_USBBUS1
    listen_only = True
    bitrate = 500000

``channel`` (default ``"PCAN_USBBUS1"``)
 CAN interface name.
 Valid ``channel`` values::

    PCAN_ISABUSx
    PCAN_DNGBUSx
    PCAN_PCIBUSx
    PCAN_USBBUSx
    PCAN_PCCBUSx
    PCAN_LANBUSx

 Where ``x`` should be replaced with the desired channel number starting at ``1``.

``listen_only`` (default ``None``: leave the channel's mode unchanged)
 Open the channel in :ref:`listen-only mode <listen_only>`.

``state`` (default ``None``)
 BusState of the channel.
 Deprecated since 4.7.0, use ``listen_only`` instead.
 If ``listen_only`` is also given with a contradicting value, :class:`ValueError` is raised.

``bitrate`` (default ``500000``)
 Channel bitrate


.. _pcandoc linux installation:

Linux installation
------------------

Beginning with version 3.4, Linux kernels support the PCAN adapters natively via :doc:`/interfaces/socketcan`, refer to: :ref:`socketcan-pcan`.

.. _pcandoc timestamps:

Timestamps
----------

Timestamps are relative to the Unix epoch.
On Cygwin, this requires the ``uptime`` package
(``pip install python-can[pcan]``);
without it, timestamps are relative to system startup.

On macOS, PCBUSB counts timestamps on the system uptime clock, which stops
while the Mac sleeps (see
`PCBUSB issue #26 <https://github.com/mac-can/PCBUSB-Library/issues/26>`__).
python-can converts them with an offset from the same clock that is updated
on every receive, so sleep does not shift them, see :issue:`2092`.

Bus
---

.. autoclass:: can.interfaces.pcan.PcanBus
    :members:
