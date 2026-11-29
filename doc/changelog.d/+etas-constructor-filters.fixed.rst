Fixed ``EtasBus`` discarding the ``can_filters`` passed to its constructor: the bus installed them and then replaced them with an accept-all filter, so it received every frame.
