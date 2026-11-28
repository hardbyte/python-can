#!/usr/bin/env python

"""
Shows how to receive messages via polling.
"""

import can


def receive_all():
    """Receives all messages and prints them to the console until Ctrl+C is pressed."""

    # this uses the default configuration (for example from environment variables, or a
    # config file) see https://python-can.readthedocs.io/en/stable/configuration.html
    # listen-only mode is only supported on some interfaces, see
    # https://python-can.readthedocs.io/en/stable/bus.html#listen-only-mode
    with can.Bus(listen_only=True) as bus:
        try:
            while True:
                msg = bus.recv(1)
                if msg is not None:
                    print(msg)

        except KeyboardInterrupt:
            pass  # exit normally


if __name__ == "__main__":
    receive_all()
