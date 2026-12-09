Command Line Tools
==================

The following modules are callable from ``python-can``.

They can be called for example by ``python -m can.logger`` or ``can_logger`` (if installed using pip).

can.logger
----------

Command line help, called with ``--help``:


.. command-output:: python -m can.logger -h
    :shell:


can.player
----------

.. command-output:: python -m can.player -h
    :shell:

By default, ``--skip S`` caps each remaining playback wait at ``S`` seconds;
it does not remove the whole wait. Add ``--remove-gaps`` to remove waits greater
than that threshold when replaying recorded timestamps. A wait equal to the
threshold is retained. For example, ``--skip 1 --remove-gaps`` removes a five-second
wait entirely, whereas ``--skip 1`` retains one second. Later recorded intervals
are preserved relative to the shortened playback timeline.

``--skip 0`` disables both behaviors. ``--remove-gaps`` has no effect with
``--ignore-timestamps``, which keeps the existing fixed-gap playback behavior.


can.viewer
----------

A screenshot of the application can be seen below:

.. image:: images/viewer.png
    :width: 100%

The first column is the number of times a frame with the particular ID that has been received, next is the timestamp of the frame relative to the first received message. The third column is the time between the current frame relative to the previous one. Next is the length of the frame, the data and then the decoded data converted according to the ``-d`` argument. The top red row indicates an error frame. 
Use ``--separate-dlc`` to display messages with the same CAN ID but different
payload lengths on separate rows. Each row retains its own count and interval;
this is useful for CAN FD protocols that reuse an ID for different lengths.
Without this option, changing the length replaces the existing row as before.

There are several keyboard shortcuts that can be used with the viewer script, they function as follows:

* ESCAPE - Quit the viewer script
* q - as ESCAPE
* c - Clear the stored frames
* s - Sort the stored frames
* h - Toggle highlighting of changed bytes in the data field - see the below image
* SPACE - Pause the viewer
* UP/DOWN - Scroll the viewer

.. image:: images/viewer_changed_bytes_highlighting.png
    :width: 50%

A byte in the data field is highlighted blue if the value is different from the last time the message was received.

Command line arguments
^^^^^^^^^^^^^^^^^^^^^^

By default the ``can.viewer`` uses the :doc:`/interfaces/socketcan` interface. All interfaces are supported and can be specified using the ``-i`` argument or configured following :doc:`/configuration`.

The full usage page can be seen below:

.. command-output:: python -m can.viewer -h
    :shell:


can.bridge
----------

A small application that can be used to connect two can buses:

.. command-output:: python -m can.bridge -h
    :shell:


can.logconvert
--------------

.. command-output:: python -m can.logconvert -h
    :shell:
