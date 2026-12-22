"""Tests for the pure helpers in planning.py (no Home Assistant needed)."""

from __future__ import annotations

from datetime import date

from conftest import planning

HOOK = "http://ha.example:8123/api/webhook/nuki_ng_bridge_hook_x"
OTHER = "http://other.example/cb"


def cb(*urls):
    return [{"id": i, "url": u} for i, u in enumerate(urls)]


class TestCallbackPlan:
    def test_ours_once_in_any_slot_is_left_alone(self):
        plan = planning.plan_callback_changes(cb(OTHER, HOOK), HOOK)
        assert plan == dict(remove_ids=[], add=False, full=False)

    def test_duplicates_removed_highest_id_first(self):
        plan = planning.plan_callback_changes(cb(HOOK, HOOK, HOOK), HOOK)
        assert plan["remove_ids"] == [2, 1]
        assert plan["add"] is False

    def test_missing_is_added(self):
        plan = planning.plan_callback_changes(cb(OTHER), HOOK)
        assert plan == dict(remove_ids=[], add=True, full=False)

    def test_full_slots_of_others_are_never_evicted(self):
        plan = planning.plan_callback_changes(cb(OTHER, OTHER + "2", OTHER + "3"), HOOK)
        assert plan == dict(remove_ids=[], add=True, full=True)

    def test_empty_list(self):
        assert planning.plan_callback_changes([], HOOK)["add"] is True


class TestAuthAttributes:
    AUTH = {
        "id": "abc",
        "authId": 4242,
        "type": 13,
        "name": "Guest",
        "enabled": True,
        "code": 123456,
        "fingerprints": {"f1": "x"},
        "remoteAllowed": False,
        "lockCount": 3,
        "lastActiveDate": "2026-10-01T00:00:00Z",
    }

    def test_pin_never_exposed(self):
        attrs = planning.auth_attributes(self.AUTH)
        assert "code" not in {k.lower() for k in attrs}
        assert 123456 not in attrs.values()

    def test_identity_attributes(self):
        attrs = planning.auth_attributes(self.AUTH)
        assert attrs["Nuki name"] == "Guest"
        assert attrs["Auth ID"] == 4242
        assert attrs["Type"] == "keypad code"
        assert attrs["Fingerprints"] == 1

    def test_unknown_type_passes_through(self):
        assert planning.auth_attributes({"type": 99})["Type"] == 99

    def test_object_id_ends_with_auth_id(self):
        assert planning.auth_object_id(self.AUTH, "abc").endswith(" 4242")

    def test_object_id_falls_back_to_entry_id(self):
        assert planning.auth_object_id({"name": "X"}, "abc").endswith(" abc")


class TestRemovedAuths:
    def test_removed_entry_detected(self):
        gone = planning.removed_auths({(1, "a"), (1, "b")}, {1: {"a": {}}}, {1: True})
        assert gone == {(1, "b")}

    def test_failed_fetch_never_removes(self):
        assert planning.removed_auths({(1, "a")}, {1: {"b": {}}}, {1: False}) == set()

    def test_empty_list_is_treated_as_outage(self):
        assert planning.removed_auths({(1, "a")}, {1: {}}, {1: True}) == set()

    def test_unknown_device_is_skipped(self):
        assert planning.removed_auths({(2, "a")}, {1: {"x": {}}}, {1: True}) == set()


class TestActionMismatches:
    def test_lock_action_on_lock(self):
        assert planning.action_mismatches("unlock", {1: "lock"}) == []

    def test_opener_action_never_reaches_a_lock(self):
        """activate_rto shares code 1 with unlock."""
        assert planning.action_mismatches("activate_rto", {1: "lock", 2: "opener"}) == [1]

    def test_lock_action_never_reaches_an_opener(self):
        assert planning.action_mismatches("open", {2: "opener"}) == [2]

    def test_unknown_action_matches_nothing(self):
        assert planning.action_mismatches("bogus", {1: "lock"}) == [1]

    def test_unknown_device_kind_is_refused(self):
        assert planning.action_mismatches("lock", {3: "other"}) == [3]


class TestDevicesToSync:
    def test_disabled_device_is_skipped(self):
        assert planning.devices_to_sync([1001, 1002], {1002}) == [1001]

    def test_all_enabled(self):
        assert planning.devices_to_sync([1, 2], set()) == [1, 2]

    def test_no_devices(self):
        assert planning.devices_to_sync([], {1}) == []


class TestCarryWebData:
    PREVIOUS = {
        "nukiId": 1,
        "config": {"buttonEnabled": True},
        "advancedConfig": {"autoLock": False},
        "web_auth": {7: {"id": 7, "name": "A"}},
        "last_log": {"name": "A"},
    }

    def test_missing_fields_come_from_the_last_good_poll(self):
        item = {"nukiId": 1}
        planning.carry_web_data(item, self.PREVIOUS)
        assert item["config"] == {"buttonEnabled": True}
        assert item["advancedConfig"] == {"autoLock": False}
        assert item["web_auth"] == {7: {"id": 7, "name": "A"}}
        assert item["last_log"] == {"name": "A"}
        assert item["last_unlock_log"] == {}
        assert item["web_auth_ok"] is False

    def test_fresh_fields_are_kept(self):
        item = {"nukiId": 1, "config": {"buttonEnabled": False}}
        planning.carry_web_data(item, self.PREVIOUS)
        assert item["config"] == {"buttonEnabled": False}

    def test_no_previous_poll(self):
        item = {"nukiId": 1}
        planning.carry_web_data(item, {})
        assert item["web_auth"] == {}
        assert "config" not in item
        assert item["web_auth_ok"] is False


class TestPlanReconfigure:
    DATA = {"address": "old.lan", "token": "t1", "web_token": "w1", "hass_url": "http://ha:8123", "update_seconds": 30}

    def test_new_address_only(self):
        updates, options = planning.plan_reconfigure(
            self.DATA, {"update_seconds": 20}, {"address": "new.lan", "token": "", "web_token": ""}
        )
        assert updates == {"address": "new.lan"}
        assert options == {"update_seconds": 20}

    def test_blank_fields_keep_the_current_values(self):
        updates, _ = planning.plan_reconfigure(self.DATA, {}, {"address": "", "hass_url": "", "token": "", "web_token": ""})
        assert updates == {}

    def test_new_token_replaces_one_set_in_the_options(self):
        updates, options = planning.plan_reconfigure(
            self.DATA, {"token": "t2", "use_hashed": True}, {"token": "t3"}
        )
        assert updates == {"token": "t3"}
        # Otherwise the options token would still win at setup
        assert options == {"use_hashed": True}

    def test_unchanged_values_are_no_updates(self):
        updates, _ = planning.plan_reconfigure(self.DATA, {}, {"address": "old.lan", "web_token": "w1"})
        assert updates == {}

    def test_effective_config(self):
        updates, options = planning.plan_reconfigure(self.DATA, {"token": "t2"}, {"address": "new.lan"})
        assert planning.effective_config(self.DATA, updates, options)["address"] == "new.lan"
        assert planning.effective_config(self.DATA, updates, options)["token"] == "t2"


class TestSameBridge:
    def test_same_hardware_id(self):
        assert planning.is_same_bridge({1}, 1) is True

    def test_other_bridge(self):
        assert planning.is_same_bridge({1, "12345"}, 2) is False

    def test_unknown_before(self):
        # Web-only entries or entries whose bridge never answered: nothing to compare
        assert planning.is_same_bridge(set(), 2) is True

    def test_new_bridge_reports_no_id(self):
        assert planning.is_same_bridge({"1"}, None) is False


class TestWebRetry:
    def test_web_is_asked_when_never_failed(self):
        from datetime import datetime, timezone
        assert planning.web_due(None, datetime.now(timezone.utc)) is True

    def test_web_waits_after_a_failure(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        assert planning.web_due(now, now + planning.WEB_RETRY / 2) is False
        assert planning.web_due(now, now + planning.WEB_RETRY) is True


def test_version_str():
    assert planning.version_str(199425) == "199425"
    assert planning.version_str("3.4.6") == "3.4.6"
    assert planning.version_str(None) is None


def test_device_web_failed_warns_once_after_web_retry():
    from datetime import datetime, timezone
    t0 = datetime(2026, 11, 1, 13, 54, tzinfo=timezone.utc)
    state, warn = planning.device_web_failed(None, t0)
    assert state == {"since": t0, "warned": False} and warn is False
    state, warn = planning.device_web_failed(state, t0 + planning.WEB_RETRY / 2)
    assert warn is False and state["since"] == t0
    state, warn = planning.device_web_failed(state, t0 + planning.WEB_RETRY)
    assert warn is True and state["warned"] is True
    state, warn = planning.device_web_failed(state, t0 + 3 * planning.WEB_RETRY)
    assert warn is False and state["since"] == t0


def test_no_deprecated_registry_lookups_in_the_integration():
    # device_registry.async_get_device stops working in HA 2027.8
    import re
    from conftest import COMPONENT
    hits = [
        f"{f.name}:{n}"
        for f in sorted(COMPONENT.glob("*.py"))
        for n, line in enumerate(f.read_text().splitlines(), 1)
        if re.search(r"\.async_get_device\(", line)
    ]
    assert hits == []


class TestAuthSlot:
    def test_slot_is_the_lock_side_identity(self):
        auth = {"id": "web1", "authId": 1, "type": 13, "name": "Anna (Code)", "code": 123456}
        assert planning.auth_slot(auth) == {"type": 13, "auth_id": 1, "name": "Anna (Code)"}

    def test_never_holds_the_pin(self):
        slot = planning.auth_slot({"authId": 1, "type": 13, "name": "x", "code": 123456})
        assert "code" not in slot and 123456 not in slot.values()

    def test_entry_not_yet_on_the_lock_has_no_slot(self):
        assert planning.auth_slot({"id": "web1", "name": "x", "type": 13}) is None


class TestAdoptableAuthRow:
    SLOT = {"type": 13, "auth_id": 1, "name": "Anna (Code)"}
    TODAY = date(2026, 12, 22)
    SEEN = "2026-12-22"

    def pick(self, slot, rows, live=frozenset()):
        return planning.adoptable_auth_row(slot, rows, set(live), self.TODAY)

    def test_recreated_entry_takes_over_its_orphan_row(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, self.SEEN),
                ("switch.ben_code_3", "nuki-9-b_auth_entry", {"type": 13, "auth_id": 3, "name": "Ben (Code)"}, self.SEEN)]
        assert self.pick(self.SLOT, rows, {"nuki-9-b_auth_entry"}) == "switch.anna_code_1"

    def test_live_row_is_never_taken(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, self.SEEN)]
        assert self.pick(self.SLOT, rows, {"nuki-9-old_auth_entry"}) is None

    def test_other_name_on_the_same_keypad_slot_is_a_new_switch(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, self.SEEN)]
        assert self.pick(dict(self.SLOT, name="Carl (Code)"), rows) is None

    def test_other_type_with_the_same_number_is_a_new_switch(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, self.SEEN)]
        assert self.pick(dict(self.SLOT, type=0), rows) is None

    def test_row_without_a_stored_slot_is_never_taken(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", None, None)]
        assert self.pick(self.SLOT, rows) is None

    def test_entry_gone_for_a_week_is_still_relinked(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, "2026-12-15")]
        assert self.pick(self.SLOT, rows) == "switch.anna_code_1"

    def test_long_gone_entry_does_not_hand_over_its_switch(self):
        rows = [("switch.anna_code_1", "nuki-9-old_auth_entry", self.SLOT, "2026-12-14")]
        assert self.pick(self.SLOT, rows) is None

    def test_unknown_or_future_seen_date_adopts_nothing(self):
        for seen in (None, "garbage", "2026-12-23"):
            assert self.pick(self.SLOT, [("switch.a", "nuki-9-o_auth_entry", self.SLOT, seen)]) is None

    def test_two_candidates_adopt_nothing(self):
        rows = [("switch.a", "nuki-9-o1_auth_entry", self.SLOT, self.SEEN), ("switch.a_2", "nuki-9-o2_auth_entry", self.SLOT, self.SEEN)]
        assert self.pick(self.SLOT, rows) is None

    def test_no_slot_adopts_nothing(self):
        assert self.pick(None, [("switch.a", "u", None, self.SEEN)]) is None
