Ensured ``Notifier.stop()`` stops all remaining listeners and unregisters all buses before re-raising the first exception from a failing listener's ``stop()``.
