Fixed ``ASCReader`` with ``relative_timestamp=False`` ignoring the time of events that are not CAN frames, for example bus
statistics or events written with ``ASCWriter.log_event()``, in log files with relative timestamps. The messages after such an
event got a timestamp that was too early.
