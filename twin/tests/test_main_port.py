import socket
from types import SimpleNamespace

import pytest
import uvicorn

import twin.__main__ as twin_main
import twin.app as twin_app


def _settings(port):
    return SimpleNamespace(config=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1", port=port)))


def _free_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_busy_port_is_refused_before_the_app_is_created(monkeypatch, capsys):
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()                                  # a listening socket really blocks the port
    port = blocker.getsockname()[1]
    created = []
    monkeypatch.setattr(twin_main, "load_settings", lambda: _settings(port))
    monkeypatch.setattr(twin_app, "create_app", lambda settings: created.append(settings))
    try:
        assert twin_main.main() == 1
    finally:
        blocker.close()
    assert created == []
    out = capsys.readouterr().out
    assert "ERROR" in out and str(port) in out


def test_free_port_is_taken_before_the_app_is_created(monkeypatch):
    port = _free_port()
    order, handed = [], []

    def fake_create_app(settings):
        probe = socket.socket()  
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)                      # no SO_REUSEADDR: must fail while our socket holds the port
        with pytest.raises(OSError):
            probe.bind(("127.0.0.1", port))
        probe.close()
        order.append("app created")
        return object()

    monkeypatch.setattr(twin_main, "load_settings", lambda: _settings(port))
    monkeypatch.setattr(twin_app, "create_app", fake_create_app)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: handed.append(sockets))
    assert twin_main.main() == 0
    assert order == ["app created"]
    assert handed and handed[0] and handed[0][0].getsockname()[1] == port
    for sock in handed[0]:
        sock.close()


def test_the_port_is_released_when_create_app_fails(monkeypatch):
    port = _free_port()

    def broken_create_app(settings):
        raise RuntimeError("boom")

    monkeypatch.setattr(twin_main, "load_settings", lambda: _settings(port))
    monkeypatch.setattr(twin_app, "create_app", broken_create_app)
    with pytest.raises(RuntimeError):
        twin_main.main()
    probe = socket.socket()
    probe.bind(("127.0.0.1", port))                   # would raise if the port were still held
    probe.close()
