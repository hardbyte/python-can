Fixed ``can.util.cast_from_string()`` leaving values such as ``"500e3"``,
``"1E2"`` and ``"1."`` as strings, so configuration and CLI values written
in scientific notation are converted to floats like ``".1e2"`` already was.
