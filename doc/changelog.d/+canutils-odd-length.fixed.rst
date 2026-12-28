``CanutilsLogReader`` now raises ``ValueError`` for odd-length frame data
instead of silently turning the trailing nibble into an extra byte.
