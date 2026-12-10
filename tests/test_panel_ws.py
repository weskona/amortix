"""Tests fuer Websocket-API, Entladen und Hilfsfunktionen des Panels."""
import asyncio
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.amortix import const as c
from custom_components.amortix import panel
from custom_components.amortix.coordinator import PlantManager
from tests.test_managers import make
from tests.test_plant import PLANT_CFG, STATES, fill


class FakeWsApi:
    """Ersatz fuer homeassistant.components.websocket_api."""

    def __init__(self):
        self.commands = {}

    def websocket_command(self, schema):
        msg_type = next(iter(schema.values()))

        def deco(fn):
            fn._ws_type = msg_type
            return fn

        return deco

    def async_register_command(self, hass, fn):
        self.commands[fn._ws_type] = fn

    @staticmethod
    def event_message(msg_id, payload):
        return {"id": msg_id, "event": payload}


class Connection:
    def __init__(self):
        self.sent, self.results, self.subscriptions = [], [], {}

    def send_message(self, msg):
        self.sent.append(msg)

    def send_result(self, msg_id, result=None):
        self.results.append((msg_id, result))


@pytest.fixture
def plant():
    m = make(PlantManager, PLANT_CFG, dict(STATES))
    fill(m, pv=50, export=10)
    m._async_evaluate()
    return m


def make_hass(manager):
    hass = MagicMock()
    hass.data = {c.DOMAIN: {"e1": manager}}
    hass.config_entries.async_entries.return_value = [
        SimpleNamespace(entry_id="e1", title="Haus", data={"mode": "plant"}),
        SimpleNamespace(entry_id="missing", title="Nicht geladen", data={}),
    ]
    return hass


def test_entries_skip_unloaded_and_summary_is_built(plant):
    hass = make_hass(plant)
    entries = panel._entries(hass)
    assert [e[0] for e in entries] == ["e1"]
    assert panel.summary(hass)["entries"][0]["title"] == "Haus"


@pytest.fixture
def ws(monkeypatch):
    api = FakeWsApi()
    dispatcher, timer = [], []
    unsub_signal, unsub_timer = MagicMock(), MagicMock()

    def connect(hass, signal, cb):
        dispatcher.append((signal, cb))
        return unsub_signal

    def track(hass, cb, interval):
        timer.append((cb, interval))
        return unsub_timer

    monkeypatch.setattr(sys.modules["homeassistant.helpers.dispatcher"], "async_dispatcher_connect", connect)
    monkeypatch.setattr(sys.modules["homeassistant.helpers.event"], "async_track_time_interval", track)
    return SimpleNamespace(api=api, dispatcher=dispatcher, timer=timer, unsub_signal=unsub_signal, unsub_timer=unsub_timer)


def test_ws_summary_returns_data(ws, plant):
    hass = make_hass(plant)
    panel._register_websocket(hass, ws.api)
    conn = Connection()
    ws.api.commands["amortix/summary"](hass, conn, {"id": 7})
    msg_id, result = conn.results[0]
    assert msg_id == 7 and result["entries"][0]["title"] == "Haus"


def test_ws_subscribe_pushes_updates_and_cleans_up(ws, plant):
    hass = make_hass(plant)
    panel._register_websocket(hass, ws.api)
    conn = Connection()
    ws.api.commands["amortix/subscribe"](hass, conn, {"id": 3})

    assert conn.results == [(3, None)]
    assert len(conn.sent) == 1 and conn.sent[0]["id"] == 3          # Erstabzug
    assert ws.dispatcher[0][0] == c.SIGNAL_MANAGERS_CHANGED
    assert ws.timer[0][1].total_seconds() == panel.REFRESH_SECONDS

    plant._notify()                                                  # Manager meldet Aenderung
    assert len(conn.sent) == 2
    ws.timer[0][0]()                                                 # Zeitgeber
    assert len(conn.sent) == 3
    ws.dispatcher[0][1]()                                            # neue/entfernte Eintraege
    assert len(conn.sent) == 4

    conn.subscriptions[3]()                                          # Verbindung geschlossen
    ws.unsub_signal.assert_called_once()
    ws.unsub_timer.assert_called_once()
    plant._notify()
    assert len(conn.sent) == 4                                       # kein Listener mehr


def test_unregister_only_when_last_entry_is_gone(monkeypatch):
    removed = []
    frontend = types.SimpleNamespace(async_remove_panel=lambda hass, path: removed.append(path))
    monkeypatch.setattr(sys.modules["homeassistant.components"], "frontend", frontend, raising=False)

    hass = SimpleNamespace(data={panel._PANEL_FLAG: True, c.DOMAIN: {"e1": object()}})
    asyncio.run(panel.async_unregister_panel(hass))
    assert removed == []                                  # noch Eintraege vorhanden

    hass.data[c.DOMAIN] = {}
    asyncio.run(panel.async_unregister_panel(hass))
    assert removed == [panel.PANEL_URL_PATH] and hass.data[panel._PANEL_FLAG] is False
    asyncio.run(panel.async_unregister_panel(hass))
    assert removed == [panel.PANEL_URL_PATH]              # idempotent


def test_manifest_version_never_raises():
    assert asyncio.run(panel._manifest_version(MagicMock())) is None   # kein HA-Loader im Test


def test_register_falls_back_to_legacy_static_path(monkeypatch):
    registered = []

    async def register_panel(hass, **kwargs):
        registered.append(kwargs["module_url"])

    components = sys.modules["homeassistant.components"]
    monkeypatch.setattr(components, "panel_custom", types.SimpleNamespace(async_register_panel=register_panel), raising=False)
    monkeypatch.setattr(components, "websocket_api", MagicMock(), raising=False)
    monkeypatch.setattr(panel, "_register_websocket", lambda hass, api: None)
    monkeypatch.delitem(sys.modules, "homeassistant.components.http", raising=False)

    class OldHttp:
        paths = []

        def register_static_path(self, url, path, cache):
            self.paths.append(url)

    hass = SimpleNamespace(data={}, http=OldHttp())
    asyncio.run(panel.async_register_panel(hass))
    assert any(p.endswith("amortix-panel.js") for p in OldHttp.paths)
    assert any(p.endswith("outfit.woff2") for p in OldHttp.paths)
    assert registered and registered[0].startswith(f"{panel.STATIC_URL}/amortix-panel.js?v=")
    # zweiter Aufruf aendert nichts
    asyncio.run(panel.async_register_panel(hass))
    assert len(registered) == 1


def test_register_tolerates_already_registered_panel(monkeypatch):
    async def register_panel(hass, **kwargs):
        raise ValueError("Overwriting panel amortix")

    components = sys.modules["homeassistant.components"]
    monkeypatch.setattr(components, "panel_custom", types.SimpleNamespace(async_register_panel=register_panel), raising=False)
    monkeypatch.setattr(components, "websocket_api", MagicMock(), raising=False)
    monkeypatch.setattr(panel, "_register_websocket", lambda hass, api: None)
    http = types.ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *a: a

    class Http:
        async def async_register_static_paths(self, configs):
            pass

    monkeypatch.setitem(sys.modules, "homeassistant.components.http", http)
    hass = SimpleNamespace(data={}, http=Http())
    asyncio.run(panel.async_register_panel(hass))
    assert hass.data[panel._PANEL_FLAG] is True
