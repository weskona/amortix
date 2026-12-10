"""Regressionstest: gleichzeitig startende Eintraege duerfen das Panel nur einmal registrieren."""
import asyncio
import sys
import types
from unittest.mock import MagicMock

import pytest

from custom_components.amortix import panel


class FakeHttp:
    def __init__(self):
        self.calls = 0

    async def async_register_static_paths(self, configs):
        self.calls += 1
        await asyncio.sleep(0)  # Zeitfenster, in dem der zweite Eintrag mitlaeuft


class FakeHass:
    def __init__(self):
        self.data = {}
        self.http = FakeHttp()


@pytest.fixture
def fake_ha(monkeypatch):
    registered = []

    async def async_register_panel(hass, **kwargs):
        await asyncio.sleep(0)
        if registered:
            raise ValueError("Overwriting panel amortix")  # wie Home Assistant
        registered.append(kwargs)

    panel_custom = types.SimpleNamespace(async_register_panel=async_register_panel)
    components = sys.modules["homeassistant.components"]
    monkeypatch.setattr(components, "panel_custom", panel_custom, raising=False)
    monkeypatch.setattr(components, "websocket_api", MagicMock(), raising=False)
    http = types.ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *a: a
    monkeypatch.setitem(sys.modules, "homeassistant.components.http", http)
    monkeypatch.setattr(panel, "_register_websocket", lambda hass, api: None)
    return registered


def test_concurrent_entries_register_the_panel_once(fake_ha):
    async def run():
        hass = FakeHass()
        await asyncio.gather(*(panel.async_register_panel(hass) for _ in range(4)))
        return hass

    hass = asyncio.run(run())
    assert len(fake_ha) == 1
    assert hass.http.calls == 1


def test_panel_failure_never_breaks_entry_setup(monkeypatch, fake_ha):
    async def boom(hass):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(panel, "_async_register_panel_locked", boom)
    asyncio.run(panel.async_register_panel(FakeHass()))  # darf nicht werfen
