Fixed ``EtasBus`` ignoring the ``can_filters`` passed to its constructor: the base class then installed an accept-all filter, so frames with any identifier were received.
