"""Tests fuer Setup, Entladen und Migration der Integration."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components import amortix
from custom_components.amortix import const as c
from custom_components.amortix.coordinator import (
    CombinedManager, DirectManager, GenericManager, HeatPumpManager,
    OverviewManager, PlantManager, StorageManager,
)


class FakeManager:
    def __init__(self, hass, entry):
        self.started = self.stopped = self.flushed = False

    async def async_start(self):
        self.started = True

    def async_stop(self):
        self.stopped = True

    async def async_flush(self):
        self.flushed = True


def make_hass():
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_reload = AsyncMock()
    return hass


def make_entry(mode=None, version=4, data=None):
    d = dict(data or {})
    if mode:
        d[c.CONF_MODE] = mode
    return SimpleNamespace(entry_id="e1", version=version, data=d, options={}, async_on_unload=MagicMock(),
                           add_update_listener=MagicMock(return_value="unsub"))


@pytest.fixture
def fake_env(monkeypatch):
    registered = []

    async def reg(hass):
        registered.append("reg")

    async def unreg(hass):
        registered.append("unreg")

    monkeypatch.setattr(amortix, "MANAGERS", {c.MODE_DIRECT: FakeManager})
    monkeypatch.setattr(amortix, "async_register_panel", reg)
    monkeypatch.setattr(amortix, "async_unregister_panel", unreg)
    monkeypatch.setattr(amortix, "async_dispatcher_send", MagicMock())
    return registered


def test_manager_table_covers_every_mode():
    assert amortix.MANAGERS == {
        c.MODE_DIRECT: DirectManager, c.MODE_STORAGE: StorageManager, c.MODE_COMBINED: CombinedManager,
        c.MODE_WALLBOX: GenericManager, c.MODE_GENERIC: GenericManager, c.MODE_HEATPUMP: HeatPumpManager,
        c.MODE_PLANT: PlantManager, c.MODE_OVERVIEW: OverviewManager,
    }


def test_setup_starts_manager_forwards_platforms_and_registers_panel(fake_env):
    hass, entry = make_hass(), make_entry(c.MODE_DIRECT)
    assert asyncio.run(amortix.async_setup_entry(hass, entry)) is True
    manager = hass.data[c.DOMAIN]["e1"]
    assert manager.started
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(entry, c.PLATFORMS)
    entry.async_on_unload.assert_called_once()
    amortix.async_dispatcher_send.assert_called_with(hass, c.SIGNAL_MANAGERS_CHANGED)
    assert fake_env == ["reg"]


def test_setup_without_mode_falls_back_to_direct(fake_env):
    hass, entry = make_hass(), make_entry(mode=None)
    asyncio.run(amortix.async_setup_entry(hass, entry))
    assert isinstance(hass.data[c.DOMAIN]["e1"], FakeManager)


def test_unload_stops_flushes_and_unregisters(fake_env):
    hass, entry = make_hass(), make_entry(c.MODE_DIRECT)
    asyncio.run(amortix.async_setup_entry(hass, entry))
    manager = hass.data[c.DOMAIN]["e1"]
    assert asyncio.run(amortix.async_unload_entry(hass, entry)) is True
    assert manager.stopped and manager.flushed
    assert "e1" not in hass.data[c.DOMAIN]
    assert fake_env[-1] == "unreg"


def test_unload_failure_keeps_manager(fake_env):
    hass, entry = make_hass(), make_entry(c.MODE_DIRECT)
    asyncio.run(amortix.async_setup_entry(hass, entry))
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
    assert asyncio.run(amortix.async_unload_entry(hass, entry)) is False
    assert "e1" in hass.data[c.DOMAIN]
    assert "unreg" not in fake_env


def test_unload_manager_without_flush(fake_env):
    hass, entry = make_hass(), make_entry(c.MODE_DIRECT)
    hass.data[c.DOMAIN] = {"e1": SimpleNamespace(async_stop=MagicMock())}
    assert asyncio.run(amortix.async_unload_entry(hass, entry)) is True


def test_reload_listener_reloads_entry():
    hass, entry = make_hass(), make_entry()
    asyncio.run(amortix._async_reload_entry(hass, entry))
    hass.config_entries.async_reload.assert_awaited_once_with("e1")


def test_migration_adds_direct_mode_and_bumps_version():
    hass, entry = make_hass(), make_entry(version=3, data={"production_sensor": "sensor.x"})
    assert asyncio.run(amortix.async_migrate_entry(hass, entry)) is True
    kwargs = hass.config_entries.async_update_entry.call_args.kwargs
    assert kwargs["version"] == 4 and kwargs["data"][c.CONF_MODE] == c.MODE_DIRECT
    assert kwargs["data"]["production_sensor"] == "sensor.x"


def test_migration_keeps_existing_mode_and_current_entries_untouched():
    hass = make_hass()
    old = make_entry(c.MODE_STORAGE, version=2)
    asyncio.run(amortix.async_migrate_entry(hass, old))
    assert hass.config_entries.async_update_entry.call_args.kwargs["data"][c.CONF_MODE] == c.MODE_STORAGE

    hass = make_hass()
    assert asyncio.run(amortix.async_migrate_entry(hass, make_entry(version=4))) is True
    hass.config_entries.async_update_entry.assert_not_called()


def test_migration_refuses_downgrade():
    assert asyncio.run(amortix.async_migrate_entry(make_hass(), make_entry(version=5))) is False
