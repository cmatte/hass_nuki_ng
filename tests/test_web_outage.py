"""The coordinator poll when Nuki Web (api.nuki.io) is down but the bridge works.

Runs `NukiCoordinator._update` without Home Assistant: the few HA modules
`nuki.py` imports are stubbed, and the coordinator is built without __init__.
"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timezone

import pytest

import conftest


class HomeAssistantError(Exception):
    pass


class UpdateFailed(Exception):
    pass


def _stub(name, **attrs):
    module = sys.modules.get(name) or types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_nuki():
    if not conftest.REAL_HA:  # real HA: nothing to stub
        _stub("homeassistant")
        _stub("homeassistant.helpers")
        _stub("homeassistant.components")
        _stub("homeassistant.helpers.update_coordinator",
              DataUpdateCoordinator=object, UpdateFailed=UpdateFailed)
        _stub("homeassistant.helpers.event", async_call_later=lambda *a, **k: None)
        _stub("homeassistant.helpers.device_registry")
        _stub("homeassistant.helpers.network", get_url=lambda hass: "")
        _stub("homeassistant.components.webhook")
        _stub("homeassistant.exceptions", HomeAssistantError=HomeAssistantError)
    try:
        import requests  # noqa: F401
    except ImportError:
        _stub("requests", RequestException=Exception)
    return conftest._load("nuki")


nuki = _load_nuki()
HAError = nuki.HomeAssistantError

LOCK = {"nukiId": 0x1A2B, "deviceType": 0, "name": "Door", "lastKnownState": {"state": 1}}


class FakeApi:
    def __init__(self, web_up=True, auth_up=True):
        self.web_up = web_up
        self.auth_up = auth_up
        self.web_calls = 0

    def can_bridge(self):
        return True

    def can_web(self):
        return True

    async def bridge_check_callback(self, hook):
        return []

    async def bridge_info(self):
        return {"ids": {"hardwareId": 1}, "scanResults": []}

    async def bridge_list(self):
        return {LOCK["nukiId"]: dict(LOCK)}

    async def web_list(self):
        self.web_calls += 1
        if not self.web_up:
            raise HAError("Bridge request failed: ConnectTimeout")
        web_id = int("1a2b", 16)
        return {web_id: {"config": {"buttonEnabled": True}, "advancedConfig": {"autoLock": False}}}

    async def web_list_all_auths(self, web_id):
        self.web_calls += 1
        if not self.auth_up:
            raise HAError("timeout")
        return {7: {"id": 7, "name": "A"}}

    async def web_get_logs(self, web_id):
        return {"name": "A"}, {"name": "A"}


class FakeDevice:
    def __init__(self, disabled):
        self.disabled = disabled


class FakeRegistry:
    """Only the supported lookup: `async_get_device` (deprecated, removed in HA
    2027.8) does not exist here, so any call to it fails the test."""

    def __init__(self, disabled=()):
        self.disabled = set(disabled)
        self.lookups = []

    def async_get_device_by_identifier(self, identifier, config_entry_id):
        self.lookups.append((identifier, config_entry_id))
        return FakeDevice(identifier[1] in self.disabled)


class FakeEntry:
    entry_id = "entry-1"


def coordinator(api, registry=None):
    coord = nuki.NukiCoordinator.__new__(nuki.NukiCoordinator)
    coord.api = api
    coord.hass = object()
    coord.entry = FakeEntry()
    coord.data = None  # before the first successful poll
    coord.bridge_hook = "http://ha/hook"
    coord._web_failed_at = None
    coord._device_web_state = {}
    coord._registry = registry or FakeRegistry()
    return coord


@pytest.fixture(autouse=True)
def fake_device_registry(monkeypatch):
    # Each coordinator carries its own fake registry
    monkeypatch.setattr(nuki.dr, "async_get", lambda hass: _current["registry"], raising=False)
    yield


_current = {}


def poll(coord):
    _current["registry"] = coord._registry
    result = asyncio.run(coord._update())
    coord.data = result
    return result



def test_first_poll_succeeds_with_nuki_web_down():
    coord = coordinator(FakeApi(web_up=False))
    device = poll(coord)["devices"][LOCK["nukiId"]]
    assert device["lastKnownState"] == {"state": 1}
    assert device["web_auth"] == {}
    assert device["web_auth_ok"] is False
    assert coord._web_failed_at is not None


def test_auth_fetch_failing_at_first_poll_does_not_fail_setup():
    # Upstream fell back to self.data here, which is None at the first poll
    coord = coordinator(FakeApi(auth_up=False))
    device = poll(coord)["devices"][LOCK["nukiId"]]
    assert device["web_auth_ok"] is False
    assert device["config"] == {"buttonEnabled": True}


def test_outage_keeps_last_web_data_and_skips_web_until_retry():
    api = FakeApi()
    coord = coordinator(api)
    poll(coord)
    api.web_up = False
    poll(coord)  # fails, noted
    calls = api.web_calls
    device = poll(coord)["devices"][LOCK["nukiId"]]  # within WEB_RETRY: no Nuki Web call
    assert api.web_calls == calls
    assert device["web_auth"] == {7: {"id": 7, "name": "A"}}
    assert device["advancedConfig"] == {"autoLock": False}
    assert device["web_auth_ok"] is False


def test_web_back_after_retry():
    api = FakeApi(web_up=False)
    coord = coordinator(api)
    poll(coord)
    api.web_up = True
    coord._web_failed_at = datetime.now(timezone.utc) - nuki.WEB_RETRY
    device = poll(coord)["devices"][LOCK["nukiId"]]
    assert device["web_auth_ok"] is True
    assert device["config"] == {"buttonEnabled": True}
    assert coord._web_failed_at is None


def test_web_only_entry_still_fails_without_nuki_web():
    api = FakeApi(web_up=False)
    api.can_bridge = lambda: False
    coord = coordinator(api)
    with pytest.raises(Exception) as err:
        poll(coord)
    assert type(err.value).__name__ == "UpdateFailed"


def test_device_unknown_to_nuki_web_does_not_stall_the_others():
    # e.g. a Smart Door (bridge only) listed before a lock Nuki Web holds
    door = {"nukiId": 0x99, "deviceType": 3, "name": "Smart Door", "lastKnownState": {}}

    class TwoDevices(FakeApi):
        async def bridge_list(self):
            return {door["nukiId"]: dict(door), LOCK["nukiId"]: dict(LOCK)}

        async def web_list_all_auths(self, web_id):
            if web_id != int("1a2b", 16):
                raise HAError("404")
            return await super().web_list_all_auths(web_id)

    coord = coordinator(TwoDevices())
    devices = poll(coord)["devices"]
    assert devices[LOCK["nukiId"]]["web_auth_ok"] is True
    assert devices[LOCK["nukiId"]]["web_auth"] == {7: {"id": 7, "name": "A"}}
    assert devices[door["nukiId"]]["web_auth_ok"] is False
    assert coord._web_failed_at is None


def test_per_device_failure_stays_with_that_device():
    coord = coordinator(FakeApi(auth_up=False))
    poll(coord)
    assert coord._web_failed_at is None  # Nuki Web itself answered


GB_LOCK = {"nukiId": 0x3C4D, "deviceType": 0, "name": "Other house", "lastKnownState": {"state": 1}}


class TwoLocks(FakeApi):
    """Two locks on one Nuki Web account; counts the per-device requests."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.auth_ids = []

    async def bridge_list(self):
        return {LOCK["nukiId"]: dict(LOCK), GB_LOCK["nukiId"]: dict(GB_LOCK)}

    async def web_list(self):
        listed = await super().web_list()
        listed[int("3c4d", 16)] = {"config": {"buttonEnabled": False}}
        return listed

    async def web_list_all_auths(self, web_id):
        self.auth_ids.append(web_id)
        return await super().web_list_all_auths(web_id)


def test_disabled_device_gets_no_per_device_web_requests():
    api = TwoLocks()
    registry = FakeRegistry(disabled={GB_LOCK["nukiId"]})
    coord = coordinator(api, registry)
    devices = poll(coord)["devices"]
    assert api.auth_ids == [int("1a2b", 16)]  # the enabled lock only
    assert devices[LOCK["nukiId"]]["web_auth_ok"] is True
    assert devices[GB_LOCK["nukiId"]]["web_auth_ok"] is False
    assert devices[GB_LOCK["nukiId"]]["config"] == {"buttonEnabled": False}  # from web_list
    # looked up by identifier within this config entry (the supported API)
    assert ((nuki.DOMAIN, GB_LOCK["nukiId"]), "entry-1") in registry.lookups


def test_one_slow_answer_is_not_a_warning(caplog):
    coord = coordinator(FakeApi(auth_up=False))
    with caplog.at_level("DEBUG"):
        poll(coord)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert any("failed" in r.getMessage() for r in caplog.records if r.levelname == "DEBUG")
    assert coord._device_web_state[LOCK["nukiId"]]["warned"] is False


def test_warns_once_when_device_stays_without_web_data_then_info_on_recovery(caplog):
    api = FakeApi()
    coord = coordinator(api)
    poll(coord)
    api.auth_up = False
    poll(coord)
    state = coord._device_web_state[LOCK["nukiId"]]
    state["since"] -= nuki.WEB_RETRY
    with caplog.at_level("INFO"):
        poll(coord)
        poll(coord)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "has not answered for device" in warnings[0].getMessage()
    device = coord.data["devices"][LOCK["nukiId"]]
    assert device["web_auth"] == {7: {"id": 7, "name": "A"}}  # last good data kept
    caplog.clear()
    api.auth_up = True
    with caplog.at_level("INFO"):
        poll(coord)
    assert [r.getMessage() for r in caplog.records if r.levelname == "INFO"] == [
        f"Nuki Web answers again for device {LOCK['nukiId']}"
    ]
    assert LOCK["nukiId"] not in coord._device_web_state


def test_recovery_without_warning_logs_nothing(caplog):
    api = FakeApi(auth_up=False)
    coord = coordinator(api)
    poll(coord)
    api.auth_up = True
    with caplog.at_level("INFO"):
        poll(coord)
    assert not [r for r in caplog.records if r.levelname in ("INFO", "WARNING")]


def test_sync_on_start_skips_disabled_devices_via_supported_lookup():
    synced = []

    class SyncApi(TwoLocks):
        async def web_sync(self, web_id):
            synced.append(web_id)

    api = SyncApi()
    registry = FakeRegistry(disabled={GB_LOCK["nukiId"]})
    coord = coordinator(api, registry)
    poll(coord)

    async def refresh():
        pass

    coord.async_request_refresh = refresh
    asyncio.run(coord.sync_on_start())
    assert synced == [int("1a2b", 16)]


def test_one_web_log_request_for_both_sensors():
    from unittest.mock import AsyncMock, Mock

    api = nuki.NukiInterface(None, web_token="test")
    client = Mock()
    client.get.return_value = [
        {"deviceType": 0, "action": 2, "date": "2026-01-02Z", "name": "A"},
        {"deviceType": 0, "action": 1, "date": "2026-01-01Z", "name": "B"},
    ]
    api.web_async_json = AsyncMock(side_effect=lambda cb: cb(client, {}))
    last, unlock = asyncio.run(api.web_get_logs(42))
    client.get.assert_called_once_with(api.web_url("/smartlock/42/log"), headers={})
    assert last == {"action": "lock", "timestamp": "2026-01-02+00:00", "name": "A"}
    assert unlock == {"action": "unlock", "timestamp": "2026-01-01+00:00", "name": "B"}


def test_empty_history_clears_both_sensors():
    from unittest.mock import AsyncMock

    api = nuki.NukiInterface(None, web_token="test")
    api.web_async_json = AsyncMock(return_value=[])
    assert asyncio.run(api.web_get_logs(42)) == ({}, {})


def test_failed_log_request_preserves_both_previous_values():
    from unittest.mock import AsyncMock

    api = FakeApi()
    coord = coordinator(api)
    api.web_get_logs = AsyncMock(return_value=({"name": "A"}, {"name": "B"}))
    poll(coord)
    api.web_get_logs.assert_awaited_once()
    api.web_get_logs.side_effect = HAError("offline")
    device = poll(coord)["devices"][LOCK["nukiId"]]
    assert device["last_log"] == {"name": "A"}
    assert device["last_unlock_log"] == {"name": "B"}
