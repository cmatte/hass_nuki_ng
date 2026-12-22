"""An authorization that Nuki Web drops and brings back under a new Web id.

Runs the switch platform's setup without Home Assistant (stubbed modules and a
fake entity registry): the returning entry must take over its old registry row,
so its entity id stays the one automations address.
"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime

import conftest

DOMAIN = conftest.constants.DOMAIN
DEV = 9001


def _stub(name, **attrs):
    module = sys.modules.get(name) or types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


class Row:
    def __init__(self, entity_id, unique_id):
        self.entity_id = entity_id
        self.unique_id = unique_id
        self.domain = "switch"
        self.options = {}


class Registry:
    def __init__(self):
        self.rows = {}

    def async_get_entity_id(self, domain, platform, unique_id):
        return next((r.entity_id for r in self.rows.values() if r.unique_id == unique_id), None)

    def async_update_entity(self, entity_id, *, new_unique_id):
        assert new_unique_id not in {row.unique_id for row in self.rows.values()}
        self.rows[entity_id].unique_id = new_unique_id
        return self.rows[entity_id]

    def async_update_entity_options(self, entity_id, domain, options):
        self.rows[entity_id].options = {**self.rows[entity_id].options, domain: dict(options)}
        return self.rows[entity_id]


REGISTRY = Registry()


class FakeNukiEntity:
    def __init__(self, coordinator, device_id):
        self.coordinator = coordinator
        self.device_id = device_id
        self.hass = None
        self.registry_entry = None
        self.entity_id = None

    def set_id(self, prefix, suffix):
        self.id_suffix = suffix

    @property
    def unique_id(self):
        return "nuki-%s-%s" % (self.device_id, self.id_suffix)

    @property
    def data(self):
        return self.coordinator.device_data(self.device_id)

    async def async_added_to_hass(self):
        pass

    def _handle_coordinator_update(self):
        pass

    async def async_remove(self):
        self.hass.live.discard(self.entity_id)
        self.hass = None


def _load_switch():
    _stub("homeassistant")
    _stub("homeassistant.components")
    _stub("homeassistant.components.switch", SwitchEntity=type("SwitchEntity", (), {}))
    _stub("homeassistant.helpers")
    _stub(
        "homeassistant.helpers.entity_registry",
        async_get=lambda hass: REGISTRY,
        async_entries_for_config_entry=lambda registry, entry_id: list(registry.rows.values()),
    )
    _stub("homeassistant.helpers.entity", EntityCategory=types.SimpleNamespace(CONFIG="config"))
    _stub("homeassistant.core", callback=lambda func: func)
    _stub("homeassistant.util")
    _stub("homeassistant.util.dt", now=lambda: datetime(2026, 12, 22, 12, 0))
    sys.modules["homeassistant.util"].dt = sys.modules["homeassistant.util.dt"]
    sys.modules["homeassistant.helpers"].entity_registry = sys.modules["homeassistant.helpers.entity_registry"]
    conftest._pkg.NukiEntity = FakeNukiEntity
    conftest._pkg.NukiOpenerRingSuppressionEntity = FakeNukiEntity
    conftest._load("states")
    return conftest._load("switch")


# With real HA installed the stubbed run does not apply.
switch = None if conftest.REAL_HA else _load_switch()


def _drive(coro):
    """Run a coroutine that never really waits (usable inside a running loop)."""
    try:
        coro.send(None)
    except StopIteration:
        return
    raise AssertionError("coroutine waited")


class Coordinator:
    def __init__(self, web_auth):
        self.data = {"devices": {DEV: {"nukiId": DEV, "web_auth": web_auth, "web_auth_ok": True}}}
        self.listener = None

    def device_data(self, dev_id):
        return self.data["devices"][dev_id]

    def info_field(self, dev_id, default, *path):
        return default

    def is_opener(self, dev_id):
        return False

    def async_add_listener(self, listener):
        self.listener = listener
        return lambda: None


class Hass:
    def __init__(self):
        self.tasks = []
        self.live = set()
        self.states = types.SimpleNamespace(get=self._state)

    def _state(self, entity_id):
        if entity_id in REGISTRY.rows:
            return types.SimpleNamespace(attributes={} if entity_id in self.live else {"restored": True})
        return None

    def async_create_task(self, coro):
        self.tasks.append(coro)


def code(web_id, auth_id, name):
    return {"id": web_id, "authId": auth_id, "type": 13, "name": name, "enabled": False}


def run(first, second, row_ids):
    """Set up with `first`, then poll `second`; returns the registry rows."""
    REGISTRY.rows.clear()
    hass = Hass()
    coordinator = Coordinator(first)
    entry = types.SimpleNamespace(runtime_data=coordinator, entry_id="e1", async_on_unload=lambda x: None)
    added = []

    def add_entities(entities):
        # What the entity platform does: reuse the row with this unique id, or make one
        for entity in entities:
            row = next((r for r in REGISTRY.rows.values() if r.unique_id == entity.unique_id), None)
            if row is None:
                entity_id = row_ids.pop(0)
                row = REGISTRY.rows[entity_id] = Row(entity_id, entity.unique_id)
            entity.hass, entity.registry_entry, entity.entity_id = hass, row, row.entity_id
            hass.live.add(row.entity_id)
            _drive(entity.async_added_to_hass())
            added.append(entity)

    asyncio.run(switch.async_setup_entry(hass, entry, add_entities))
    coordinator.data["devices"][DEV]["web_auth"] = second
    coordinator.listener()
    for task in hass.tasks:
        asyncio.run(task)
    return REGISTRY.rows, added


if switch is not None:

    def test_slot_is_stored_without_the_pin():
        rows, _ = run({"w1": dict(code("w1", 1, "Anna (Code)"), code=123456)}, {"w1": code("w1", 1, "Anna (Code)")}, ["switch.anna_code_1"])
        assert rows["switch.anna_code_1"].options == {
            DOMAIN: {"auth_slot": {"type": 13, "auth_id": 1, "name": "Anna (Code)"}, "auth_seen": "2026-12-22"}
        }

    def test_returning_entry_keeps_its_entity_id():
        first = {"w1": code("w1", 1, "Anna (Code)"), "w3": code("w3", 3, "Ben (Code)")}
        second = {"w9": code("w9", 1, "Anna (Code)"), "w3": code("w3", 3, "Ben (Code)")}
        rows, added = run(first, second, ["switch.anna_code_1", "switch.ben_code_3", "switch.anna_code_1_2"])
        assert set(rows) == {"switch.anna_code_1", "switch.ben_code_3"}
        assert rows["switch.anna_code_1"].unique_id == "nuki-%s-w9_auth_entry" % DEV
        assert added[-1].entity_id == "switch.anna_code_1"

    def test_entry_gone_one_poll_and_back_the_next():
        first = {"w1": code("w1", 1, "Anna (Code)"), "w3": code("w3", 3, "Ben (Code)")}
        rows, _ = run(first, {"w3": code("w3", 3, "Ben (Code)")}, ["switch.anna_code_1", "switch.ben_code_3"])
        assert rows["switch.anna_code_1"].unique_id == "nuki-%s-w1_auth_entry" % DEV

    def test_other_person_on_the_same_keypad_slot_gets_a_new_switch():
        first = {"w1": code("w1", 1, "Anna (Code)"), "w3": code("w3", 3, "Ben (Code)")}
        second = {"w9": code("w9", 1, "Carl (Code)"), "w3": code("w3", 3, "Ben (Code)")}
        rows, _ = run(first, second, ["switch.anna_code_1", "switch.ben_code_3", "switch.carl_code_1"])
        assert rows["switch.anna_code_1"].unique_id == "nuki-%s-w1_auth_entry" % DEV
        assert rows["switch.carl_code_1"].unique_id == "nuki-%s-w9_auth_entry" % DEV
