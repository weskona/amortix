"""Sensor-Aufbau und -Werte fuer jeden Modus; Gesamtuebersicht (Bindung an andere Manager)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.amortix import const as c
from custom_components.amortix import coordinator as co
from custom_components.amortix import sensor
from custom_components.amortix.coordinator import (
    CombinedManager, DirectManager, GenericManager, HeatPumpManager, OverviewManager, PlantManager,
    StorageManager,
)
from tests.test_delta_modes import (
    COMBINED_CFG, COMBINED_STATES, GENERIC_CFG, GENERIC_STATES, HEAT_CFG, HEAT_STATES,
)
from tests.test_managers import DIRECT_CFG, RATES, STORAGE_CFG, make
from tests.test_plant import PLANT_CFG, STATES, fill
from tests.test_sensor_setup import build

MODES = [
    (c.MODE_DIRECT, DirectManager, DIRECT_CFG, RATES),
    (c.MODE_STORAGE, StorageManager, STORAGE_CFG, RATES),
    (c.MODE_COMBINED, CombinedManager, COMBINED_CFG, COMBINED_STATES),
    (c.MODE_WALLBOX, GenericManager, GENERIC_CFG, GENERIC_STATES),
    (c.MODE_GENERIC, GenericManager, GENERIC_CFG, GENERIC_STATES),
    (c.MODE_HEATPUMP, HeatPumpManager, HEAT_CFG, HEAT_STATES),
    (c.MODE_PLANT, PlantManager, PLANT_CFG, STATES),
]


@pytest.mark.parametrize("mode,cls,cfg,states", MODES, ids=[m[0] for m in MODES])
def test_every_mode_builds_unique_working_sensors(mode, cls, cfg, states):
    entities = build(mode, cls, cfg, dict(states))
    assert entities
    ids = [e._attr_unique_id for e in entities]
    assert len(ids) == len(set(ids))
    for entity in entities:
        entity.native_value
        attrs = getattr(entity, "extra_state_attributes", None)
        assert attrs is None or isinstance(attrs, dict)


def test_sensors_follow_manager_updates_and_unsubscribe():
    entities = build(c.MODE_DIRECT, DirectManager, DIRECT_CFG, dict(RATES))
    manager = entities[0].manager
    entity = entities[0]
    entity.async_write_ha_state = MagicMock()
    removers = []
    entity.async_on_remove = removers.append
    asyncio.run(entity.async_added_to_hass())
    manager._notify()
    entity.async_write_ha_state.assert_called_once()
    removers[0]()
    manager._notify()
    entity.async_write_ha_state.assert_called_once()


def test_sensor_values_after_real_evaluation():
    m = make(PlantManager, {**PLANT_CFG, "mode": c.MODE_PLANT}, dict(STATES))
    m.entry.entry_id = "x"
    hass = MagicMock()
    hass.data = {c.DOMAIN: {"x": m}}
    fill(m, pv=80, b1=10, b2=10, export=30, chg=20, dis=16)
    m._async_evaluate()
    added = []
    asyncio.run(sensor.async_setup_entry(hass, m.entry, added.extend))
    by_name = {e._attr_name: e for e in added}
    assert by_name["Einsparung gesamt"].native_value == round(m.total_savings, 2)
    assert by_name["Erzeugung gesamt"].native_value == 100.0
    assert by_name["Roundtrip-Wirkungsgrad"].native_value == 80.0
    assert by_name["Einsparung Netzbezug"].native_value == round(m.parts["self"], 2)
    dev = by_name["Einsparung Grosse PV"]
    assert dev.extra_state_attributes["investition_eur"] == 8000.0


def test_storage_and_direct_specific_values():
    storage = make(StorageManager, {**STORAGE_CFG, "mode": c.MODE_STORAGE}, dict(RATES))
    storage.entry.entry_id = "s"
    storage.charge.total, storage.discharge.total = 10.0, 8.0
    storage._async_evaluate()
    hass = MagicMock()
    hass.data = {c.DOMAIN: {"s": storage}}
    added = []
    asyncio.run(sensor.async_setup_entry(hass, storage.entry, added.extend))
    names = {e._attr_name: e for e in added}
    assert names["Entladung gesamt"].native_value == 8.0 and names["Ladung gesamt"].native_value == 10.0
    assert names["Roundtrip-Wirkungsgrad"].native_value == 80.0
    attrs = names["Speicher-Ersparnis gesamt"].extra_state_attributes
    assert attrs["entladung_kwh"] == 8.0 and "spruenge_verworfen" in attrs

    direct = make(DirectManager, {**DIRECT_CFG, "mode": c.MODE_DIRECT}, dict(RATES))
    direct.entry.entry_id = "d"
    direct.prod_counters["sensor.prod"].total = 10.0
    direct.grid.total = 4.0
    direct._async_evaluate()
    hass.data = {c.DOMAIN: {"d": direct}}
    added = []
    asyncio.run(sensor.async_setup_entry(hass, direct.entry, added.extend))
    names = {e._attr_name: e for e in added}
    assert names["Einsparung Netzbezug"].native_value == round(direct.savings_self, 2)
    assert names["Einsparung Einspeisung"].native_value == round(direct.savings_export, 2)
    assert names["Eigenverbrauch gesamt"].native_value == 6.0
    attrs = names["Einsparung gesamt"].extra_state_attributes
    assert attrs["erzeugung_kwh"] == 10.0 and attrs["einspeisung_kwh"] == 4.0


def test_metric_sensors_return_none_without_data():
    m = make(DirectManager, {**DIRECT_CFG, c.CONF_INVESTMENT_ENTITY: None}, {})
    m.entry.entry_id = "n"
    for cls in (sensor.ProgressSensor, sensor.RemainingSensor, sensor.DailyAverageSensor,
                sensor.RemainingDaysSensor, sensor.PaybackDateSensor):
        assert cls(m, m.entry).native_value is None


def test_cop_sensor():
    m = make(HeatPumpManager, {**HEAT_CFG, "mode": c.MODE_HEATPUMP}, dict(HEAT_STATES))
    m.entry.entry_id = "h"
    assert sensor.CopSensor(m, m.entry).native_value is None
    m.groups["heat"]["sensor.heat"].total = 30.0
    m.groups["electric"]["sensor.elec"].total = 10.0
    assert sensor.CopSensor(m, m.entry).native_value == 3.0


def test_overview_sensors_aggregate_other_entries():
    plant = make(PlantManager, PLANT_CFG, dict(STATES))
    fill(plant, pv=100)
    plant._async_evaluate()
    overview_entry = SimpleNamespace(entry_id="o", title="Gesamt", data={"mode": c.MODE_OVERVIEW}, options={})
    overview = OverviewManager(MagicMock(), overview_entry)
    overview.hass.data = {c.DOMAIN: {"p": plant, "o": overview}}
    assert overview.others() == [plant]
    entities = {e._attr_name: e for e in build(c.MODE_OVERVIEW, OverviewManager, {}, {})}
    sav = sensor.OverviewSavingsSensor(overview, overview_entry)
    inv = sensor.OverviewInvestmentSensor(overview, overview_entry)
    assert sav.native_value == round(plant.total_savings, 2)
    assert inv.native_value == 14000.0
    attrs = sav.extra_state_attributes
    assert attrs["eintraege"] == 1 and len(attrs["geraete"]) == 4
    assert entities  # Aufbau ohne andere Eintraege darf nicht werfen


def test_overview_binding_follows_signal_and_stops(monkeypatch):
    plant = make(PlantManager, PLANT_CFG, dict(STATES))
    entry = SimpleNamespace(entry_id="o", title="Gesamt", data={}, options={})
    hass = MagicMock()
    hass.data = {c.DOMAIN: {"p": plant}}
    overview = OverviewManager(hass, entry)
    signal_unsub = MagicMock()
    captured = []
    monkeypatch.setattr(co, "async_dispatcher_connect", lambda h, sig, cb: captured.append((sig, cb)) or signal_unsub)
    cb = MagicMock()
    overview.add_listener(cb)

    asyncio.run(overview.async_start())
    assert captured[0][0] == c.SIGNAL_MANAGERS_CHANGED
    cb.reset_mock()
    plant._notify()                                                # Aenderung eines Eintrags
    cb.assert_called_once()

    other = make(PlantManager, PLANT_CFG, dict(STATES))
    hass.data[c.DOMAIN]["q"] = other
    captured[0][1]()                                               # neuer Eintrag -> neu binden
    cb.reset_mock()
    other._notify()
    cb.assert_called_once()

    overview.async_stop()
    signal_unsub.assert_called_once()
    cb.reset_mock()
    plant._notify()
    cb.assert_not_called()
    overview.async_stop()                                          # idempotent
    assert overview.start_time is None or isinstance(overview.start_time, str)
