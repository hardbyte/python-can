Fixed the Robotell interface silently truncating CAN FD frames to 8 data
bytes (or raising ``IndexError`` for longer payloads) when sending. FD
frames and frames with a DLC above 8 are now rejected with
``CanOperationError``.
