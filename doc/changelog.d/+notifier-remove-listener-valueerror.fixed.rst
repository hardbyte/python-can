``Notifier.remove_listener()`` raises ``ValueError`` again, as documented, for a listener that was never added. Since the listeners are stored in a set, it raised ``KeyError``.
