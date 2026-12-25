Fixed ``TRCWriter`` writing negative or decreasing time offsets when a
message has a timestamp earlier than the previous message or ``None``,
matching its documented behavior.
