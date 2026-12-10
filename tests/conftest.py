"""Stubs fuer homeassistant, damit die reine Berechnungslogik ohne HA testbar ist."""
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


if "homeassistant" not in sys.modules:
    _module("homeassistant")
    class _Flow:
        """Minimaler Ersatz fuer ConfigFlow/OptionsFlow: Ergebnisse als Dicts."""

        def __init_subclass__(cls, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)

        def async_show_form(self, **kw):
            return {"type": "form", **kw}

        def async_show_menu(self, **kw):
            return {"type": "menu", **kw}

        def async_create_entry(self, **kw):
            return {"type": "create_entry", **kw}

        def async_abort(self, **kw):
            return {"type": "abort", **kw}

        def _async_current_entries(self):
            return list(getattr(self, "_entries", []))

    _module(
        "homeassistant.config_entries",
        ConfigEntry=object,
        ConfigFlow=_Flow,
        ConfigFlowResult=dict,
        OptionsFlow=_Flow,
    )
    _module("homeassistant.const", CONF_NAME="name")
    _module(
        "homeassistant.core",
        CALLBACK_TYPE=object,
        Event=object,
        HomeAssistant=object,
        State=object,
        callback=lambda f: f,
    )
    _module("homeassistant.helpers")

    class _Sel:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs

        def __call__(self, value):  # echte Selektoren sind aufrufbare Validatoren
            return value

    _module(
        "homeassistant.helpers.selector",
        EntitySelector=_Sel,
        EntitySelectorConfig=_Sel,
        BooleanSelector=_Sel,
        NumberSelector=_Sel,
        NumberSelectorConfig=_Sel,
        NumberSelectorMode=type("M", (), {"BOX": "box"}),
        TextSelector=_Sel,
        SelectSelector=_Sel,
        SelectSelectorConfig=_Sel,
        SelectSelectorMode=type("M", (), {"LIST": "list"}),
        SelectOptionDict=dict,
    )
    sys.modules["homeassistant.helpers"].selector = sys.modules["homeassistant.helpers.selector"]

    class _Attr:
        def __getattr__(self, name):
            return name

    _module("homeassistant.components")
    _module("homeassistant.components.persistent_notification", async_create=MagicMock())
    sys.modules["homeassistant.components"].persistent_notification = sys.modules[
        "homeassistant.components.persistent_notification"
    ]
    _module(
        "homeassistant.components.sensor",
        SensorDeviceClass=_Attr(),
        SensorEntity=object,
        SensorStateClass=_Attr(),
    )
    _module("homeassistant.helpers.device_registry", DeviceInfo=dict)
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    _module(
        "homeassistant.helpers.dispatcher",
        async_dispatcher_connect=MagicMock(return_value=lambda: None),
        async_dispatcher_send=MagicMock(),
    )
    _module(
        "homeassistant.helpers.event",
        async_track_state_change_event=MagicMock(),
        async_track_time_interval=MagicMock(),
    )
    _module("homeassistant.helpers.storage", Store=MagicMock())
    _module("homeassistant.util")
    _module(
        "homeassistant.util.dt",
        utcnow=lambda: datetime.now(timezone.utc),
        parse_datetime=datetime.fromisoformat,
        utc_from_timestamp=lambda ts: datetime.fromtimestamp(ts, timezone.utc),
    )
    sys.modules["homeassistant.util"].dt = sys.modules["homeassistant.util.dt"]


try:  # echtes voluptuous nutzen, sonst minimaler Ersatz (CI installiert es nicht zwingend)
    import voluptuous  # noqa: F401
except ImportError:  # pragma: no cover
    class _Marker:
        def __init__(self, schema, default=None, description=None):
            self.schema, self.description = schema, description
            self.default = (lambda: default) if default is not None else None

        def __hash__(self):
            return hash(self.schema)

        def __eq__(self, other):
            return getattr(other, "schema", other) == self.schema

    class _Required(_Marker):
        pass

    class _Optional(_Marker):
        pass

    class _Schema:
        def __init__(self, schema):
            self.schema = schema

    _module("voluptuous", Required=_Required, Optional=_Optional, Schema=_Schema)
