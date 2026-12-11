``gs_usb``: ``GsUsbBus.recv(timeout=None)`` no longer returns an empty message without reading from the device, and timeouts shorter than 0.5 ms no longer turn into a blocking read.
