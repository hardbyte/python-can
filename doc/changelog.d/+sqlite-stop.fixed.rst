Fixed ``SqliteWriter.stop()`` discarding queued messages when more than
``MAX_BUFFER_SIZE_BEFORE_WRITES`` messages were waiting to be written.
