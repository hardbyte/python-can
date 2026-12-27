Fixed :class:`~can.BLFWriter` dropping buffered data when more than
``max_container_size`` bytes were buffered during writes or on :meth:`~can.BLFWriter.stop`.
