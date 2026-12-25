"""Configuration writes must not publish unconfirmed or stale snapshots."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from test_web_outage import FakeApi, HAError, coordinator


def configured():
    coord = coordinator(FakeApi())
    coord._config_lock = asyncio.Lock()
    coord.data = {"devices": {1: {"config": {"a": 0, "b": 0}, "webId": 42}}}
    coord.async_set_updated_data = Mock(side_effect=lambda data: setattr(coord, "data", data))
    return coord


def test_failed_post_leaves_cache_untouched():
    coord = configured()
    coord.api.web_update_config = AsyncMock(side_effect=HAError("offline"))
    with pytest.raises(HAError):
        asyncio.run(coord.update_config(1, "config", {"a": 1}))
    assert coord.device_data(1)["config"]["a"] == 0
    coord.async_set_updated_data.assert_not_called()


def test_missing_section_does_not_post():
    coord = configured()
    coord.api.web_update_config = AsyncMock()
    with pytest.raises(HAError):
        asyncio.run(coord.update_config(1, "advancedConfig", {"a": 1}))
    coord.api.web_update_config.assert_not_called()


def test_concurrent_writes_merge_with_intervening_poll():
    coord = configured()
    posts = []

    async def post(web_id, section, payload):
        posts.append((web_id, section, payload))
        if len(posts) == 1:
            await asyncio.sleep(0)
            assert len(posts) == 1
            assert coord.device_data(1)["config"]["a"] == 0
            coord.data = {"devices": {1: {"webId": 42, "config": {"a": 0, "b": 0, "c": 3}}}}

    async def run():
        await asyncio.gather(
            coord.update_config(1, "config", {"a": 1}),
            coord.update_config(1, "config", {"b": 2}),
        )

    coord.api.web_update_config = post
    asyncio.run(run())
    assert posts == [(42, "config", {"a": 1, "b": 0}), (42, "config", {"a": 1, "b": 2, "c": 3})]
    assert coord.device_data(1)["config"] == {"a": 1, "b": 2, "c": 3}


def test_replaced_device_does_not_receive_old_confirmation():
    coord = configured()

    async def replace(*args):
        coord.data = {"devices": {1: {"config": {"a": 7}, "webId": 99}}}

    coord.api.web_update_config = replace
    asyncio.run(coord.update_config(1, "config", {"a": 1}))
    coord.async_set_updated_data.assert_not_called()
