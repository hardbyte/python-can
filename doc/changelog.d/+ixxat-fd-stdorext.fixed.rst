Fixed IXXAT VCI v4 (CAN FD) controller initialization checking ``CAN_FEATURE_STDANDEXT``
twice instead of ``CAN_FEATURE_STDOREXT`` in the fallback branch, which left ``bOpMode``
at ``CAN_OPMODE_UNDEFINED`` for controllers that support 11-bit or 29-bit IDs exclusively.
