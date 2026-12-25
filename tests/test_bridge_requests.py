"""Exercise the Bridge transport without a real Bridge or Home Assistant."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from test_web_outage import HAError, nuki


class TransportError(Exception):
    pass


class Hass:
    async def async_add_executor_job(self, job):
        return job()


def bridge():
    return nuki.NukiInterface(Hass(), bridge="bridge", token="private")


def response(status=200):
    return SimpleNamespace(
        ok=status == 200, status_code=status, reason="response",
        request=SimpleNamespace(url="http://bridge/info?token=private"),
        json=lambda: {"ok": True},
    )


def transport(*results):
    return SimpleNamespace(
        get=Mock(side_effect=results), RequestException=TransportError,
        Timeout=TransportError, ConnectionError=TransportError,
    )


def test_transient_reads_retry_twice_with_backoff():
    client = transport(TransportError("timeout"), response(503), response())
    with patch.object(nuki, "requests", client), patch.object(nuki, "BRIDGE_GAP", 0), \
            patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
        assert asyncio.run(bridge().bridge_info()) == {"ok": True}
        assert client.get.call_count == 3
        assert [call.args[0] for call in sleep.await_args_list] == [0.5, 1.0]


def test_read_budget_and_token_masking():
    for status, expected in [(503, 3), (401, 1), (400, 1)]:
        client = transport(*[response(status) for _ in range(expected)])
        with patch.object(nuki, "requests", client), patch.object(asyncio, "sleep", new_callable=AsyncMock):
            with pytest.raises(HAError) as error:
                asyncio.run(bridge().bridge_list())
            assert "private" not in str(error.value)
            assert client.get.call_count == expected


def test_uncertain_command_result_never_replayed():
    for path in ("/lockAction", "/reboot", "/fwupdate", "/callback/add", "/callback/remove", "/new"):
        client = transport(TransportError("timeout"))
        with patch.object(nuki, "requests", client), pytest.raises(HAError):
            asyncio.run(bridge()._bridge_request(path))
        client.get.assert_called_once()


def test_poll_and_command_are_serialized_with_gap():
    api = bridge()
    events = []

    async def send(cb):
        events.append("start")
        await asyncio.sleep(0)
        events.append("end")

    async def run():
        api.async_json = send
        before = asyncio.get_running_loop().time()
        await asyncio.gather(api.bridge_info(), api.bridge_lock_action(1, "lock", 0))
        assert asyncio.get_running_loop().time() - before >= nuki.BRIDGE_GAP - 0.01

    asyncio.run(run())
    assert events == ["start", "end", "start", "end"]
