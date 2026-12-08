"""Opt-in network denial for the isolated offline CI entry point."""
import os
import socket

import pytest


@pytest.fixture(autouse=True)
def deny_offline_network(monkeypatch):
    if os.environ.get('WORKBENCH_OFFLINE') != '1':
        return
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def guarded(method):
        def call(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                raise RuntimeError('offline tests cannot connect to network services')
            return method(sock, address)
        return call

    monkeypatch.setattr(socket.socket, 'connect', guarded(connect))
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded(connect_ex))
