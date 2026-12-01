``UdpMulticastBus`` now logs and drops a received datagram that is not a valid message, instead of raising a ``CanOperationError`` that stopped a ``Notifier``'s receive thread for good.
