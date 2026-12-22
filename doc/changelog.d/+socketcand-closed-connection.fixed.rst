Fixed the ``socketcand`` interface ignoring that the server closed the connection. ``recv()`` now raises ``CanOperationError``
instead of returning ``None`` or, without a timeout, never returning. A ``Notifier`` passes the error to ``on_error()`` of its
listeners.
