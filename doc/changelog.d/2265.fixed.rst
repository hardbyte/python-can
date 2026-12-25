:class:`~can.MessageSync` applies ``gap`` as the minimum time between messages
also when it follows their timestamps (the default), as ``can_player -g``
documents. It was ignored in that mode.
