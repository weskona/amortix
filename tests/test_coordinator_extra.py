"""Zusaetzliche Tests: Kennzahlen, Lifecycle, Events, Attribute und Randfaelle des Coordinators."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.amortix import const as c
from custom_components.amortix import coordinator as co
from custom_components.amortix.coordinator import (
    BaseManager, CombinedManager, DeltaManager, DirectManager, GenericManager, HeatPumpManager,
    MetricsMixin, MonotonicCounter, PlantManager, StorageManager,
)
from tests.test_delta_modes import (
    COMBINED_CFG, COMBINED_STATES, GENERIC_CFG, GENERIC_STATES, HEAT_CFG, HEAT_STATES,
)
from tests.test_managers import DIRECT_CFG, RATES, STORAGE_CFG, make, start
from tests.test_plant import PLANT_CFG, STATES, fill


@pytest.fixture(autouse=True)
def _no_ha_tracking(monkeypatch):
    monkeypatch.setattr(co, "async_track_state_change_event", MagicMock())
    monkeypatch.setattr(co, "async_track_time_interval", MagicMock())


# ------------------------------------------------------------------ Kennzahlen
class Metrics(MetricsMixin):
    def __init__(self, investment, savings, initial=0.0, start=None):
        self.investment, self.total_savings, self.initial_credit, self.start_time = investment, savings, initial, start


def iso(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def test_metrics_without_investment_or_start_time():
    m = Metrics(None, 10.0)
    assert m.progress is None and m.remaining is None and m.remaining_days is None
    assert m.elapsed_days == 0.0 and m.daily_average is None and m.payback_date is None
    assert Metrics(0, 10.0).progress is None


def test_metrics_invalid_start_time_counts_as_zero(monkeypatch):
    monkeypatch.setattr(co.dt_util, "parse_datetime", lambda s: None)
    assert Metrics(100, 10.0, start="kaputt").elapsed_days == 0.0


def test_metrics_forecast():
    m = Metrics(1000.0, 400.0, initial=0.0, start=iso(100))   # 4 EUR/Tag
    assert m.progress == pytest.approx(40.0)
    assert m.remaining == pytest.approx(600.0)
    assert m.daily_average == pytest.approx(4.0, rel=0.01)
    assert m.remaining_days == pytest.approx(150.0, rel=0.01)
    assert m.payback_date > datetime.now(timezone.utc)


def test_metrics_paid_back_and_no_trend():
    done = Metrics(100.0, 150.0, start=iso(10))
    assert done.remaining == 0.0 and done.remaining_days == 0.0
    assert done.progress == 100.0
    young = Metrics(100.0, 1.0, start=iso(0.1))                 # < 0,5 Tage Laufzeit
    assert young.daily_average is None and young.remaining_days is None
    credit_only = Metrics(100.0, 20.0, initial=20.0, start=iso(30))   # nur Startgutschrift
    assert credit_only.daily_average is None


# ------------------------------------------------------------------ MonotonicCounter / Basis
def test_counter_initial_is_zero_until_read():
    counter = MonotonicCounter()
    assert counter.initial == 0.0
    counter.update(120.0)
    counter.update(130.0)
    assert counter.initial == pytest.approx(120.0)


def test_read_entity_invalid_and_non_finite_values():
    m = make(DirectManager, DIRECT_CFG, {**RATES, "sensor.junk": "abc", "sensor.nan": "nan", "sensor.inf": "inf"})
    assert m._read_entity("sensor.junk") is None
    assert m._read_entity("sensor.nan") is None
    assert m._read_entity("sensor.inf") is None
    assert m._read_entity("sensor.missing") is None
    assert m._read_entity(None) is None


def test_price_zero_glitch_keeps_last_valid_and_investment_is_remembered():
    states = dict(RATES)
    m = make(DirectManager, DIRECT_CFG, states)
    assert m._current_price() == 0.30
    states["input_number.price"] = 0
    assert m._current_price() == 0.30                              # 0 ist ein Glitch
    states["input_number.price"] = "unavailable"
    assert m._current_price() == 0.30
    assert m.investment == 1000
    states["input_number.inv"] = "unavailable"
    assert m.investment == 1000                                    # letzter Wert bleibt


def test_feed_in_defaults_to_zero_and_remembers_last_value():
    cfg = {k: v for k, v in DIRECT_CFG.items() if k != c.CONF_FEED_IN_ENTITY}
    assert make(DirectManager, cfg, RATES)._current_feed_in() == 0.0
    states = dict(RATES)
    m = make(DirectManager, DIRECT_CFG, states)
    assert m._current_feed_in() == 0.08
    states["input_number.feed"] = "unavailable"
    assert m._current_feed_in() == 0.08
    fresh = make(DirectManager, DIRECT_CFG, {"input_number.price": 0.3})
    assert fresh._current_feed_in() == 0.0


def test_abstract_base_methods_raise():
    base = make(BaseManager, DIRECT_CFG, RATES)
    for call in (base._counters, lambda: base._restore_counters({}), base._extra_save,
                 base._async_evaluate, base._initial_sources_ready, base._compute_initial_credit):
        with pytest.raises(NotImplementedError):
            call()
    with pytest.raises(NotImplementedError):
        DeltaManager._value(make(GenericManager, GENERIC_CFG, GENERIC_STATES), "energy", 1.0, {})


# ------------------------------------------------------------------ Lifecycle / Events
def test_stop_unsubscribes_everything():
    m = make(DirectManager, DIRECT_CFG, RATES)
    start(m)
    unsub_state, unsub_timer = MagicMock(), MagicMock()
    m._unsub_state, m._unsub_timer = unsub_state, unsub_timer
    m.async_stop()
    unsub_state.assert_called_once()
    unsub_timer.assert_called_once()
    m.async_stop()                                               # idempotent


def test_listeners_are_notified_and_removable():
    m = make(DirectManager, DIRECT_CFG, RATES)
    cb = MagicMock()
    remove = m.add_listener(cb)
    m._notify()
    cb.assert_called_once()
    remove()
    remove()                                                      # doppelt entfernen ist ok
    m._notify()
    cb.assert_called_once()


def event(entity_id, state):
    new_state = None if state is None else SimpleNamespace(state=str(state))
    return SimpleNamespace(data={"entity_id": entity_id, "new_state": new_state})


def test_handle_event_updates_counter_and_ignores_garbage():
    m = make(DirectManager, DIRECT_CFG, RATES)
    counter = m.prod_counters["sensor.prod"]
    counter.update(100.0)
    m._handle_event(event("sensor.prod", 101.5))
    assert counter.total == pytest.approx(1.5) and counter.name == "sensor.prod"
    for bad in (None, "unavailable", "unknown", "abc"):
        m._handle_event(event("sensor.prod", bad))
    m._handle_event(event("sensor.other", 5))
    assert counter.total == pytest.approx(1.5)


def test_handle_event_notifies_about_rebase(monkeypatch):
    created = MagicMock()
    monkeypatch.setattr(co.persistent_notification, "async_create", created)
    m = make(DirectManager, DIRECT_CFG, RATES)
    counter = m.prod_counters["sensor.prod"]
    counter.update(100.0)
    for _ in range(3):
        m._handle_event(event("sensor.prod", 9000.0))
    created.assert_called_once()
    assert "sensor.prod" in created.call_args.args[1]
    attrs = m.jump_attributes()
    assert attrs["spruenge_neu_aufgesetzt"] == 1 and attrs["letzter_sprung"]["aktion"] == "rebase"


def test_tick_applies_pending_credit_then_evaluates():
    states = dict(RATES)
    cfg = {**DIRECT_CFG, c.CONF_INITIAL_AUTO: True}
    m = make(DirectManager, cfg, states)
    start(m)
    assert m.initial_pending is True
    notified = MagicMock()
    m.add_listener(notified)
    m.prod_counters["sensor.prod"].raw_last = 100.0
    m.grid.raw_last = 20.0
    m._async_tick()
    assert m.initial_pending is False and m.initial_credit > 0
    notified.assert_called()


# ------------------------------------------------------------------ Modi: Attribute & Randfaelle
def test_storage_roundtrip_prefers_sensor_and_attributes():
    states = {**RATES, "sensor.eta": 91.5}
    m = make(StorageManager, {**STORAGE_CFG, c.CONF_ROUNDTRIP_ENTITY: "sensor.eta"}, states)
    m.charge.total, m.discharge.total = 10.0, 8.0
    assert m.roundtrip == 91.5
    states["sensor.eta"] = "unavailable"
    assert m.roundtrip == pytest.approx(80.0)                   # Rueckfall auf Zaehler
    assert m.total_charged == 10.0 and m.total_discharged == 8.0
    states["input_number.price"] = "unavailable"
    fresh = make(StorageManager, STORAGE_CFG, {})
    fresh._async_evaluate()                                       # ohne Preis keine Buchung
    assert fresh.total_savings == 0.0


def test_direct_totals_and_no_price():
    m = make(DirectManager, DIRECT_CFG, RATES)
    m.prod_counters["sensor.prod"].total = 10.0
    m.grid.total = 4.0
    m._async_evaluate()
    assert m.total_produced == 10.0 and m.total_self_consumed == 6.0 and m.total_fed_in == 4.0
    assert make(DirectManager, DIRECT_CFG, {})._initial_sources_ready() is True


def test_delta_attributes_for_every_mode():
    generic = make(GenericManager, GENERIC_CFG, GENERIC_STATES)
    generic.groups["energy"]["sensor.energy"].total = 5.0
    assert generic.attributes()["energie_kwh"] == 5.0

    heat = make(HeatPumpManager, HEAT_CFG, HEAT_STATES)
    heat.groups["heat"]["sensor.heat"].total = 30.0
    heat.groups["electric"]["sensor.elec"].total = 10.0
    attrs = heat.attributes()
    assert attrs["waerme_kwh"] == 30.0 and attrs["strom_kwh"] == 10.0 and heat.cop == 3.0

    combined = make(CombinedManager, COMBINED_CFG, COMBINED_STATES)
    for key, value in (("production", 20.0), ("export", 5.0), ("charge", 4.0), ("discharge", 3.0)):
        next(iter(combined.groups[key].values())).total = value
    attrs = combined.attributes()
    assert (attrs["erzeugung_kwh"], attrs["einspeisung_kwh"], attrs["ladung_kwh"], attrs["entladung_kwh"]) == (20.0, 5.0, 4.0, 3.0)
    assert combined.total_self_consumed == 15.0
    assert combined.roundtrip == pytest.approx(75.0)
    assert make(CombinedManager, COMBINED_CFG, COMBINED_STATES).roundtrip is None


def test_plant_attributes_roundtrip_and_no_rates():
    m = make(PlantManager, PLANT_CFG, dict(STATES))
    assert m.roundtrip is None
    fill(m, pv=80, b1=10, b2=10, export=30, chg=20, dis=16)
    m._async_evaluate()
    attrs = m.attributes()
    assert attrs["erzeugung_kwh"] == 100.0 and attrs["einspeisung_kwh"] == 30.0
    assert attrs["ladung_kwh"] == 20.0 and attrs["entladung_kwh"] == 16.0
    assert len(attrs["geraete"]) == 4
    assert m.roundtrip == pytest.approx(80.0)
    before = m.total_savings
    no_price = make(PlantManager, PLANT_CFG, {})
    fill(no_price, pv=10)
    no_price._async_evaluate()
    assert no_price.total_savings == 0.0 and before > 0


def test_plant_flat_credit_line_in_breakdown():
    m = make(PlantManager, {**PLANT_CFG, c.CONF_INITIAL_SAVINGS: 100}, dict(STATES))
    start(m)
    lines = m.breakdown()
    assert lines[-1]["name"] == "Pauschale Startgutschrift" and lines[-1]["savings"] == 100.0
    assert m.flat_credit == 100.0
