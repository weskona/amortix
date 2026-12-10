"""Tests fuer Einrichtungs- und Options-Flow (ohne Home Assistant, mit Stubs aus conftest)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.amortix import config_flow as cf
from custom_components.amortix import const as c


def run(coro):
    return asyncio.run(coro)


def states(units=None, names=None):
    units = units or {}
    names = names or {}

    def get(eid):
        if eid not in units and eid not in names:
            return None
        return SimpleNamespace(
            name=names.get(eid, eid), attributes={"unit_of_measurement": units.get(eid, "kWh")}
        )

    return get


def new_flow(units=None, names=None, entries=()):
    flow = cf.AmortizationConfigFlow()
    flow.hass = MagicMock()
    flow.hass.states.get.side_effect = states(units, names)
    flow._entries = list(entries)
    return flow


def new_options(data, options=None, units=None):
    flow = cf.AmortizationOptionsFlow()
    flow.hass = MagicMock()
    flow.hass.states.get.side_effect = states(units)
    flow.config_entry = SimpleNamespace(data=data, options=options or {})
    return flow


# ------------------------------------------------------------------ Hilfsfunktionen
def test_plant_used_sensors_collects_everything_and_supports_exclusions():
    data = {
        c.CONF_TO_GRID_SENSOR: "sensor.grid",
        c.CONF_DEVICES: [{"sensor": "sensor.a"}, {"sensor": "sensor.b"}],
        c.CONF_STORAGES: [{c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d"}],
    }
    assert cf._plant_used_sensors(data) == {"sensor.grid", "sensor.a", "sensor.b", "sensor.c", "sensor.d"}
    assert "sensor.grid" not in cf._plant_used_sensors(data, exclude_export=True)
    assert "sensor.a" not in cf._plant_used_sensors(data, exclude="sensor.a")
    assert not {"sensor.c", "sensor.d"} & cf._plant_used_sensors(data, exclude={"sensor.c", "sensor.d"})


@pytest.mark.parametrize(
    "mode,expected",
    [
        (c.MODE_WALLBOX, (c.CONF_INVESTMENT_ENTITY, c.CONF_REFERENCE_PRICE_ENTITY, c.CONF_OWN_PRICE_ENTITY)),
        (c.MODE_GENERIC, (c.CONF_INVESTMENT_ENTITY, c.CONF_REFERENCE_PRICE_ENTITY, c.CONF_OWN_PRICE_ENTITY)),
        (c.MODE_HEATPUMP, (c.CONF_INVESTMENT_ENTITY, c.CONF_PRICE_ENTITY, c.CONF_REFERENCE_PRICE_ENTITY)),
        (c.MODE_DIRECT, (c.CONF_INVESTMENT_ENTITY, c.CONF_PRICE_ENTITY, c.CONF_FEED_IN_ENTITY)),
    ],
)
def test_economics_keys_and_schema_match(mode, expected):
    assert cf._economics_keys(mode) == expected
    schema_keys = {k.schema for k in cf._economics_schema_for(mode, {})}
    assert schema_keys == set(expected)


# ------------------------------------------------------------------ Einrichtung
def test_user_step_offers_all_modes():
    result = run(cf.AmortizationConfigFlow().async_step_user())
    assert result["type"] == "menu"
    assert set(result["menu_options"]) == {
        c.MODE_PLANT, c.MODE_DIRECT, c.MODE_STORAGE, c.MODE_WALLBOX,
        c.MODE_HEATPUMP, c.MODE_GENERIC, c.MODE_OVERVIEW,
    }


@pytest.mark.parametrize(
    "step,default_name",
    [
        ("async_step_direct", "Balkonkraftwerk"),
        ("async_step_storage", "Speicher"),
        ("async_step_plant", "Anlage"),
        ("async_step_wallbox", "Wallbox"),
        ("async_step_generic", "Gerät"),
        ("async_step_heatpump", "Wärmepumpe"),
        ("async_step_overview", "Gesamt"),
    ],
)
def test_every_step_shows_a_form_with_default_name(step, default_name):
    result = run(getattr(new_flow(), step)())
    assert result["type"] == "form"
    name_key = next(k for k in result["data_schema"].schema if k.schema == "name")
    assert name_key.default() == default_name


def test_direct_creates_entry_with_mode():
    flow = new_flow()
    data = {
        "name": "BKW", c.CONF_PRODUCTION_SENSOR: ["sensor.p"], c.CONF_TO_GRID_SENSOR: "sensor.g",
        c.CONF_INVESTMENT_ENTITY: "input_number.i", c.CONF_PRICE_ENTITY: "input_number.p",
    }
    result = run(flow.async_step_direct(dict(data)))
    assert result["type"] == "create_entry"
    assert result["title"] == "BKW"
    assert result["data"][c.CONF_MODE] == c.MODE_DIRECT


def test_direct_rejects_wh_sensor_and_same_sensor():
    flow = new_flow(units={"sensor.p": "Wh", "sensor.g": "kWh"})
    base = {"name": "x", c.CONF_PRODUCTION_SENSOR: ["sensor.p"], c.CONF_TO_GRID_SENSOR: "sensor.g"}
    result = run(flow.async_step_direct(dict(base)))
    assert result["errors"] == {"base": "not_kwh"}
    assert result["description_placeholders"] == {"entity": "sensor.p"}

    flow = new_flow()
    same = {**base, c.CONF_TO_GRID_SENSOR: "sensor.p"}
    assert run(flow.async_step_direct(same))["errors"] == {"base": "same_sensor"}


def test_storage_creates_entry_and_rejects_errors():
    flow = new_flow()
    ok = {"name": "Akku", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d"}
    created = run(flow.async_step_storage(dict(ok)))
    assert created["type"] == "create_entry" and created["data"][c.CONF_MODE] == c.MODE_STORAGE

    same = {**ok, c.CONF_DISCHARGE_SENSOR: "sensor.c"}
    assert run(flow.async_step_storage(same))["errors"] == {"base": "same_sensor"}
    bad = new_flow(units={"sensor.c": "MWh"})
    assert run(bad.async_step_storage(dict(ok)))["errors"] == {"base": "not_kwh"}


@pytest.mark.parametrize(
    "step,sensor_key,mode",
    [
        ("async_step_wallbox", c.CONF_ENERGY_SENSOR, c.MODE_WALLBOX),
        ("async_step_generic", c.CONF_ENERGY_SENSOR, c.MODE_GENERIC),
    ],
)
def test_wallbox_and_generic_create_entries(step, sensor_key, mode):
    flow = new_flow()
    result = run(getattr(flow, step)({"name": "W", sensor_key: "sensor.e"}))
    assert result["type"] == "create_entry"
    assert result["data"][c.CONF_MODE] == mode
    bad = new_flow(units={"sensor.e": "Wh"})
    assert run(getattr(bad, step)({"name": "W", sensor_key: "sensor.e"}))["errors"] == {"base": "not_kwh"}


def test_heatpump_flow():
    ok = {"name": "WP", c.CONF_HEAT_SENSOR: "sensor.h", c.CONF_ELECTRIC_SENSOR: "sensor.e"}
    created = run(new_flow().async_step_heatpump(dict(ok)))
    assert created["type"] == "create_entry" and created["data"][c.CONF_MODE] == c.MODE_HEATPUMP
    same = {**ok, c.CONF_ELECTRIC_SENSOR: "sensor.h"}
    assert run(new_flow().async_step_heatpump(same))["errors"] == {"base": "same_sensor"}
    bad = new_flow(units={"sensor.h": "Wh"})
    assert run(bad.async_step_heatpump(dict(ok)))["errors"] == {"base": "not_kwh"}


def test_overview_is_unique_and_creates_entry():
    result = run(new_flow().async_step_overview({"name": "Gesamt"}))
    assert result["type"] == "create_entry" and result["data"][c.CONF_MODE] == c.MODE_OVERVIEW
    existing = SimpleNamespace(data={c.CONF_MODE: c.MODE_OVERVIEW})
    assert run(new_flow(entries=[existing]).async_step_overview())["reason"] == "overview_exists"


def test_options_flow_factory_returns_options_flow():
    flow = cf.AmortizationConfigFlow.async_get_options_flow(SimpleNamespace())
    assert isinstance(flow, cf.AmortizationOptionsFlow)


# ------------------------------------------------------------------ Anlage (mehrstufig)
def test_plant_full_wizard_with_two_producers_and_storage():
    flow = new_flow(names={"sensor.pv": "Dach PV", "sensor.bkw": "BKW"})
    result = run(flow.async_step_plant({
        "name": "Haus", c.CONF_PRODUCTION_SENSOR: ["sensor.pv", "sensor.bkw"],
        c.CONF_TO_GRID_SENSOR: "sensor.grid", c.CONF_PRICE_ENTITY: "input_number.price",
    }))
    assert result["step_id"] == "plant_device" and result["description_placeholders"] == {"sensor": "sensor.pv"}

    result = run(flow.async_step_plant_device({"name": "Dach", c.CONF_INVESTMENT_ENTITY: "input_number.i1", c.CONF_INITIAL_SAVINGS: 50}))
    assert result["step_id"] == "plant_device" and result["description_placeholders"] == {"sensor": "sensor.bkw"}
    result = run(flow.async_step_plant_device({"name": "BKW"}))
    assert result["type"] == "menu" and result["step_id"] == "plant_more"

    assert run(flow.async_step_plant_storage())["type"] == "form"
    result = run(flow.async_step_plant_storage({
        "name": "Akku", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d",
        c.CONF_INVESTMENT_ENTITY: "input_number.i3",
    }))
    assert result["type"] == "menu"

    done = run(flow.async_step_plant_finish())
    assert done["type"] == "create_entry" and done["title"] == "Haus"
    data = done["data"]
    assert data[c.CONF_MODE] == c.MODE_PLANT
    assert [d["sensor"] for d in data[c.CONF_DEVICES]] == ["sensor.pv", "sensor.bkw"]
    assert data[c.CONF_DEVICES][0][c.CONF_INVESTMENT_ENTITY] == "input_number.i1"
    assert c.CONF_INVESTMENT_ENTITY not in data[c.CONF_DEVICES][1]
    assert data[c.CONF_STORAGES][0]["name"] == "Akku"
    assert run(flow.async_step_plant_more())["menu_options"] == ["plant_storage", "plant_finish"]


def test_plant_rejects_bad_sensors():
    base = {"name": "H", c.CONF_PRODUCTION_SENSOR: ["sensor.pv"], c.CONF_TO_GRID_SENSOR: "sensor.pv",
            c.CONF_PRICE_ENTITY: "x"}
    assert run(new_flow().async_step_plant(base))["errors"] == {"base": "same_sensor"}
    bad = new_flow(units={"sensor.pv": "Wh"})
    assert run(bad.async_step_plant({**base, c.CONF_TO_GRID_SENSOR: "sensor.g"}))["errors"] == {"base": "not_kwh"}


def test_plant_storage_rejects_reused_sensors():
    flow = new_flow()
    run(flow.async_step_plant({
        "name": "H", c.CONF_PRODUCTION_SENSOR: ["sensor.pv"], c.CONF_TO_GRID_SENSOR: "sensor.grid",
        c.CONF_PRICE_ENTITY: "x",
    }))
    run(flow.async_step_plant_device({"name": "PV"}))
    for charge, discharge in (("sensor.pv", "sensor.d"), ("sensor.c", "sensor.c"), ("sensor.c", "sensor.grid")):
        result = run(flow.async_step_plant_storage(
            {"name": "A", c.CONF_CHARGE_SENSOR: charge, c.CONF_DISCHARGE_SENSOR: discharge}
        ))
        assert result["errors"] == {"base": "same_sensor"}
    bad = new_flow(units={"sensor.c": "Wh"})
    bad._system = {c.CONF_TO_GRID_SENSOR: "g", c.CONF_PRODUCTION_SENSOR: [], c.CONF_STORAGES: []}
    result = run(bad.async_step_plant_storage({"name": "A", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d"}))
    assert result["errors"] == {"base": "not_kwh"}


# ------------------------------------------------------------------ Options-Flow
def test_options_overview_has_no_options_and_plant_goes_to_menu():
    assert run(new_options({c.CONF_MODE: c.MODE_OVERVIEW}).async_step_init())["reason"] == "no_options"
    assert run(new_options({c.CONF_MODE: c.MODE_PLANT}).async_step_init())["step_id"] == "plant_menu"


def test_options_init_shows_form_and_saves_resolved_data():
    data = {c.CONF_MODE: c.MODE_DIRECT, c.CONF_INVESTMENT_ENTITY: "old", c.CONF_PRICE_ENTITY: "p",
            c.CONF_FEED_IN_ENTITY: "feed", "keep": 1}
    flow = new_options(data)
    assert run(flow.async_step_init())["type"] == "form"
    # geleertes Einspeise-Feld (fehlt in user_input) muss aus den Daten entfernt werden
    result = run(flow.async_step_init({c.CONF_INVESTMENT_ENTITY: "new", c.CONF_PRICE_ENTITY: "p2"}))
    assert result["type"] == "create_entry"
    saved = flow.hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert saved[c.CONF_INVESTMENT_ENTITY] == "new" and saved[c.CONF_PRICE_ENTITY] == "p2"
    assert c.CONF_FEED_IN_ENTITY not in saved and saved["keep"] == 1


PLANT_DATA = {
    c.CONF_MODE: c.MODE_PLANT,
    c.CONF_TO_GRID_SENSOR: "sensor.grid",
    c.CONF_PRICE_ENTITY: "price",
    c.CONF_PRODUCTION_SENSOR: ["sensor.pv", "sensor.bkw"],
    c.CONF_DEVICES: [
        {"sensor": "sensor.pv", "name": "PV", c.CONF_INVESTMENT_ENTITY: "inv1"},
        {"sensor": "sensor.bkw", "name": "BKW"},
    ],
    c.CONF_STORAGES: [
        {"name": "Akku", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d"},
    ],
}


def saved(flow):
    return flow.hass.config_entries.async_update_entry.call_args.kwargs["data"]


def test_options_plant_updates_prices_and_device_costs():
    flow = new_options(PLANT_DATA)
    form = run(flow.async_step_plant())
    assert form["type"] == "form" and "PV" in form["description_placeholders"]["devices"]
    result = run(flow.async_step_plant({
        c.CONF_TO_GRID_SENSOR: "sensor.grid2", c.CONF_PRICE_ENTITY: "p2",
        c.CONF_FEED_IN_ENTITY: "feed", "device_2_investment": "inv2", "storage_1_investment": "inv3",
    }))
    assert result["type"] == "create_entry"
    data = saved(flow)
    assert data[c.CONF_TO_GRID_SENSOR] == "sensor.grid2" and data[c.CONF_FEED_IN_ENTITY] == "feed"
    assert c.CONF_INVESTMENT_ENTITY not in data[c.CONF_DEVICES][0]   # nicht uebermittelt -> entfernt
    assert data[c.CONF_DEVICES][1][c.CONF_INVESTMENT_ENTITY] == "inv2"
    assert data[c.CONF_STORAGES][0][c.CONF_INVESTMENT_ENTITY] == "inv3"


def test_options_plant_validation_errors():
    flow = new_options(PLANT_DATA)
    result = run(flow.async_step_plant({c.CONF_TO_GRID_SENSOR: "sensor.pv", c.CONF_PRICE_ENTITY: "p"}))
    assert result["errors"] == {"base": "same_sensor"}
    bad = new_options(PLANT_DATA, units={"sensor.x": "Wh"})
    result = run(bad.async_step_plant({c.CONF_TO_GRID_SENSOR: "sensor.x", c.CONF_PRICE_ENTITY: "p"}))
    assert result["errors"] == {"base": "not_kwh"}


def test_options_plant_menu_lists_actions():
    menu = run(new_options(PLANT_DATA).async_step_plant_menu())
    assert menu["menu_options"] == ["plant", "plant_add_producer", "plant_add_storage", "plant_edit"]


def test_options_add_producer():
    flow = new_options(PLANT_DATA)
    assert run(flow.async_step_plant_add_producer())["type"] == "form"
    ok = run(flow.async_step_plant_add_producer(
        {"name": "Neu", "sensor": "sensor.new", c.CONF_INVESTMENT_ENTITY: "invn", c.CONF_INITIAL_SAVINGS: 10}
    ))
    assert ok["type"] == "create_entry"
    data = saved(flow)
    assert [d["sensor"] for d in data[c.CONF_DEVICES]] == ["sensor.pv", "sensor.bkw", "sensor.new"]
    assert data[c.CONF_PRODUCTION_SENSOR] == ["sensor.pv", "sensor.bkw", "sensor.new"]
    dup = run(new_options(PLANT_DATA).async_step_plant_add_producer({"name": "x", "sensor": "sensor.pv"}))
    assert dup["errors"] == {"base": "same_sensor"}
    bad = new_options(PLANT_DATA, units={"sensor.new": "Wh"})
    assert run(bad.async_step_plant_add_producer({"name": "x", "sensor": "sensor.new"}))["errors"] == {"base": "not_kwh"}


def test_options_add_storage():
    flow = new_options(PLANT_DATA)
    assert run(flow.async_step_plant_add_storage())["type"] == "form"
    ok = run(flow.async_step_plant_add_storage(
        {"name": "B", c.CONF_CHARGE_SENSOR: "sensor.c2", c.CONF_DISCHARGE_SENSOR: "sensor.d2", c.CONF_INVESTMENT_ENTITY: "i"}
    ))
    assert ok["type"] == "create_entry" and len(saved(flow)[c.CONF_STORAGES]) == 2
    for charge, discharge in (("sensor.c2", "sensor.c2"), ("sensor.pv", "sensor.d2")):
        err = run(new_options(PLANT_DATA).async_step_plant_add_storage(
            {"name": "B", c.CONF_CHARGE_SENSOR: charge, c.CONF_DISCHARGE_SENSOR: discharge}
        ))
        assert err["errors"] == {"base": "same_sensor"}
    bad = new_options(PLANT_DATA, units={"sensor.c2": "Wh"})
    err = run(bad.async_step_plant_add_storage({"name": "B", c.CONF_CHARGE_SENSOR: "sensor.c2", c.CONF_DISCHARGE_SENSOR: "sensor.d2"}))
    assert err["errors"] == {"base": "not_kwh"}


def test_options_edit_producer():
    flow = new_options(PLANT_DATA)
    form = run(flow.async_step_plant_edit())
    assert form["type"] == "form"
    assert run(flow.async_step_plant_edit({"device": "prod0"}))["step_id"] == "plant_edit_producer"
    ok = run(flow.async_step_plant_edit_producer({"name": "PV neu", "sensor": "sensor.pv"}))
    assert ok["type"] == "create_entry"
    device = saved(flow)[c.CONF_DEVICES][0]
    assert device["name"] == "PV neu" and c.CONF_INVESTMENT_ENTITY not in device  # geleert -> entfernt

    flow = new_options(PLANT_DATA)
    run(flow.async_step_plant_edit({"device": "prod0"}))
    assert run(flow.async_step_plant_edit_producer())["type"] == "form"
    assert run(flow.async_step_plant_edit_producer({"name": "x", "sensor": "sensor.bkw"}))["errors"] == {"base": "same_sensor"}
    flow.hass.states.get.side_effect = states({"sensor.z": "Wh"})
    assert run(flow.async_step_plant_edit_producer({"name": "x", "sensor": "sensor.z"}))["errors"] == {"base": "not_kwh"}


def test_options_edit_storage():
    flow = new_options(PLANT_DATA)
    assert run(flow.async_step_plant_edit({"device": "sto0"}))["step_id"] == "plant_edit_storage"
    assert run(flow.async_step_plant_edit_storage())["type"] == "form"
    ok = run(flow.async_step_plant_edit_storage(
        {"name": "Akku2", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d", c.CONF_INVESTMENT_ENTITY: "iv"}
    ))
    assert ok["type"] == "create_entry"
    storage = saved(flow)[c.CONF_STORAGES][0]
    assert storage["name"] == "Akku2" and storage[c.CONF_INVESTMENT_ENTITY] == "iv"
    for charge, discharge in (("sensor.c", "sensor.c"), ("sensor.pv", "sensor.d")):
        flow = new_options(PLANT_DATA)
        flow._edit_key = "sto0"
        err = run(flow.async_step_plant_edit_storage(
            {"name": "x", c.CONF_CHARGE_SENSOR: charge, c.CONF_DISCHARGE_SENSOR: discharge}
        ))
        assert err["errors"] == {"base": "same_sensor"}
    flow = new_options(PLANT_DATA, units={"sensor.c": "Wh"})
    flow._edit_key = "sto0"
    err = run(flow.async_step_plant_edit_storage({"name": "x", c.CONF_CHARGE_SENSOR: "sensor.c", c.CONF_DISCHARGE_SENSOR: "sensor.d"}))
    assert err["errors"] == {"base": "not_kwh"}
