"""Sync with Music Assistant: every stage of the task's table."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.kindle_sync import client as client_mod
from custom_components.kindle_sync.client import (
    KindleSyncAuthError,
    KindleSyncClient,
    KindleSyncConnectionError,
    KindleSyncNotFoundError,
)
from custom_components.kindle_sync.const import DOMAIN
from custom_components.kindle_sync.sync import _UNRESOLVED
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import ASIN, LAST_HEARD_RESPONSE, SIDECAR_GET
from .helpers import queue as queue_responses
from .ma import (
    BOOK2_ASIN,
    BOOK2_URI,
    BOOK_ASIN,
    BOOK_URI,
    TRACK_URI,
    FakeMA,
    audiobook,
    set_player,
)

KINDLE_MS = 37_716_092


@pytest.fixture(autouse=True)
def _no_real_ma_unload(hass: HomeAssistant):
    """Never let HA try to unload the fake MA entry (the real component is not installed)."""
    yield
    for ma_entry in hass.config_entries.async_entries("music_assistant"):
        ma_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.fixture
def ma(hass: HomeAssistant) -> FakeMA:
    """A loaded fake Music Assistant."""
    fake = FakeMA(hass)
    fake.load()
    return fake


@pytest.fixture(autouse=True)
def seeks(hass: HomeAssistant) -> list:
    """Recorded media_seek calls."""
    return async_mock_service(hass, "media_player", "media_seek")


_STUBS: list = []


@pytest.fixture(autouse=True)
def _stop_client_stubs():
    """Undo the class-level client stubs of ``setup`` after each test."""
    yield
    _stop_stubs()


def _stop_stubs() -> None:
    while _STUBS:
        _STUBS.pop().stop()


def _stub(attribute: str, mock: AsyncMock) -> None:
    patcher = patch.object(KindleSyncClient, attribute, mock)
    patcher.start()
    _STUBS.append(patcher)


@pytest.fixture(autouse=True)
def _storage(hass_storage: dict) -> dict:
    """Keep the Stores of the entry in memory (the restart tests read them back)."""
    return hass_storage


async def setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    remote: int | None = KINDLE_MS,
    *,
    read=None,
):
    """Set the entry up with a stubbed Amazon client; return the client.

    The stubs sit on the class, so playback that is adopted while the entry
    loads already talks to the stubs.
    """
    _stub(
        "async_get_last_heard",
        AsyncMock(return_value=remote) if read is None else AsyncMock(side_effect=read),
    )
    _stub("async_set_last_heard", AsyncMock())
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data.client


async def restart(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    remote: int | None = KINDLE_MS,
    *,
    meanwhile=None,
    read=None,
):
    """Unload and set the entry up again (an HA restart or reload)."""
    _stop_stubs()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    if meanwhile is not None:
        meanwhile()  # what the players do while HA is down
    return await setup(hass, entry, remote, read=read)


def sensor_state(hass: HomeAssistant, entry: MockConfigEntry):
    """State of the "last sync" sensor (looked up by unique ID)."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_last_sync"
    )
    assert entity_id is not None
    return hass.states.get(entity_id)


async def settle(hass: HomeAssistant) -> None:
    """Wait for sync tasks."""
    await hass.async_block_till_done(wait_background_tasks=True)


async def tick(hass: HomeAssistant, freezer, seconds: int = 60) -> None:
    """Advance time, fire the interval timers and wait for the writes."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await settle(hass)


def play(hass, eid, *, uri=BOOK_URI, position=100.0, queue="queue_1", frm="paused"):
    """Bring a player into ``playing`` from a known state."""
    set_player(hass, eid, frm, uri=uri, position=position, queue=queue)
    set_player(hass, eid, "playing", uri=uri, position=position, queue=queue)


# -- stage: Music Assistant not installed / not loaded -----------------------


def _issue(hass: HomeAssistant, entry: MockConfigEntry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"music_assistant_not_found_{entry.entry_id}"
    )


async def test_ma_missing_raises_issue_and_does_nothing(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Without Music Assistant the entry loads, raises the issue and stays idle."""
    client = await setup(hass, entry)
    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.translation_key == "music_assistant_not_found"
    assert issue.is_fixable is False
    set_player(hass, "media_player.x", "paused")
    set_player(hass, "media_player.x", "playing")
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    assert sensor_state(hass, entry) is not None


async def test_ma_not_loaded_counts_as_missing_then_appears(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """An MA entry that is not loaded counts as missing; loading it clears the issue."""
    fake = FakeMA(hass)
    fake.add_entry()
    eid = fake.add_player("wohnzimmer")
    await setup(hass, entry)
    assert _issue(hass, entry) is not None
    fake.load()
    set_player(hass, eid, "paused")  # a state event of an MA player
    await settle(hass)
    assert _issue(hass, entry) is None


async def test_ma_loaded_at_setup_has_no_issue(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """With Music Assistant loaded there is no issue."""
    await setup(hass, entry)
    assert _issue(hass, entry) is None


async def test_unload_removes_issue(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Unloading removes the issue."""
    await setup(hass, entry)
    assert _issue(hass, entry) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert _issue(hass, entry) is None


# -- stage: no Audible provider / not an audiobook -----------------------------


async def test_item_without_audible_mapping_is_inactive(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Items without Audible mapping are ignored: no read, no write, no seek."""
    ma.items[BOOK_URI] = audiobook("OTHER1", "Local Book", domain="filesystem_local")
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid)
    await settle(hass)
    await tick(hass, freezer)
    set_player(hass, eid, "paused")
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    client.async_set_last_heard.assert_not_awaited()
    assert seeks == []


async def test_item_without_provider_mappings_is_inactive(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """An item with no mappings at all is ignored."""
    ma.items[BOOK_URI] = audiobook(None, "Nothing")
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid)
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()


async def test_non_audiobook_does_not_query_ma(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """Music tracks never cause an MA lookup."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry)
    play(hass, eid, uri=TRACK_URI)
    await settle(hass)
    ma.lookup.assert_not_awaited()


async def test_lookup_failure_is_not_cached(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """A failing MA lookup keeps the item inactive but is retried next time."""
    ma.lookup.side_effect = [HomeAssistantError("boom"), ma.items[BOOK_URI]]
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid)
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    set_player(hass, eid, "paused")
    play(hass, eid)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)
    assert ma.lookup.await_count == 2


async def test_lookup_is_cached_per_uri(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """The item is resolved once per URI."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry)
    for _ in range(3):
        play(hass, eid)
        await settle(hass)
        set_player(hass, eid, "paused")
        await settle(hass)
    assert ma.lookup.await_count == 1


# -- stage: one player ---------------------------------------------------------------


async def test_start_seeks_forward_to_kindle(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """The start jumps to the Kindle position (ms -> s) and the sensor says from_kindle."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid, position=37_563.0)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(ASIN)
    assert len(seeks) == 1
    assert seeks[0].data == {"entity_id": eid, "seek_position": KINDLE_MS / 1000}
    state = sensor_state(hass, entry)
    assert state.attributes["direction"] == "from_kindle"
    assert state.attributes["asin"] == BOOK_ASIN
    assert state.attributes["title"] == "Book One"
    assert state.attributes["position_ms"] == KINDLE_MS


async def test_start_seeks_backward_to_kindle(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """A Kindle position behind the player pulls the player back."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry, remote=10_000)
    play(hass, eid, position=5000.0)
    await settle(hass)
    assert [s.data["seek_position"] for s in seeks] == [10.0]


@pytest.mark.parametrize("remote", [100_000 - 3000, 100_000, 100_000 + 3000])
async def test_no_seek_within_tolerance(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, remote: int
) -> None:
    """Up to 3 s of difference: no seek (exactly 3 s counts as equal)."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry, remote=remote)
    play(hass, eid, position=100.0)
    await settle(hass)
    assert seeks == []


async def test_seek_just_beyond_tolerance(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """3.001 s of difference seeks."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry, remote=103_001)
    play(hass, eid, position=100.0)
    await settle(hass)
    assert len(seeks) == 1


async def test_no_kindle_record_means_no_seek(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """No last_heard record: no seek, writing starts."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=None)
    play(hass, eid)
    await settle(hass)
    assert seeks == []
    set_player(hass, eid, "paused", position=150.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 150_000)


async def test_no_write_before_the_seek_is_finished(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, freezer
) -> None:
    """While the seek is pending nothing is written, not even by a pause or a tick."""
    gate = asyncio.Event()

    async def slow_seek(call) -> None:
        await gate.wait()

    hass.services.async_register("media_player", "media_seek", slow_seek)
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid, position=100.0)
    await hass.async_block_till_done()  # the start task is now waiting on the seek
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    client.async_set_last_heard.assert_not_awaited()
    # leaving playing before the seek ends must not overwrite the Kindle position
    set_player(hass, eid, "paused", position=160.0)
    await hass.async_block_till_done()
    gate.set()
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()


async def test_writes_start_after_the_seek_and_run_every_minute(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After the seek the position is written once a minute while playing."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid, position=100.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert [c.args for c in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 160_000),
        (BOOK_ASIN, 220_000),
    ]
    state = sensor_state(hass, entry)
    assert state.attributes["direction"] == "to_kindle"
    assert state.attributes["position_ms"] == 220_000


async def test_unchanged_position_is_not_written_again(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A tick without any progress writes nothing."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(2):  # same frozen time: same position
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await settle(hass)
    assert client.async_set_last_heard.await_count == 1


async def test_pause_writes_immediately(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Pause writes the paused position at once, then the minute timer is gone."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    set_player(hass, eid, "paused", position=142.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 142_000)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=300))
    await settle(hass)
    assert client.async_set_last_heard.await_count == 1


@pytest.mark.parametrize("final", ["idle", "off", "standby"])
async def test_idle_and_off_write_the_extrapolated_position(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    freezer,
    final: str,
) -> None:
    """Without media_position in the new state the last playing position is used."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    freezer.tick(timedelta(seconds=20))
    set_player(hass, eid, final, position=None, uri=None)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 120_000)


async def test_resume_reads_again_and_does_not_jump_after_own_write(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Pause then play: the Kindle position is read again; equal to ours, so no seek."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    set_player(hass, eid, "paused", position=142.0)
    await settle(hass)
    client.async_get_last_heard.return_value = 142_000
    set_player(hass, eid, "playing", position=142.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 2
    assert seeks == []


async def test_new_item_while_playing_closes_old_and_starts_new(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Switching book writes the old book's last position and starts the new one."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    freezer.tick(timedelta(seconds=30))
    client.async_get_last_heard.return_value = 5000
    set_player(hass, eid, "playing", uri=BOOK2_URI, position=5.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 130_000)
    assert client.async_get_last_heard.await_args_list[-1].args == (BOOK2_ASIN,)
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_args_list[-1].args == (BOOK2_ASIN, 65_000)


# -- stage: several players and groups ------------------------------------------


async def test_two_independent_players_each_get_a_writer(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Different queues, different books: two writers."""
    a = ma.add_player("wohnzimmer")
    b = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, a, uri=BOOK_URI, queue="qa", position=100.0)
    play(hass, b, uri=BOOK2_URI, queue="qb", position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    written = sorted(c.args for c in client.async_set_last_heard.await_args_list)
    assert written == [(BOOK2_ASIN, 160_000), (BOOK_ASIN, 160_000)]


async def test_group_has_one_writer_and_one_seek(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Leader and members share the queue: one read, one seek, one write per tick."""
    leader = ma.add_player("wohnzimmer")
    m1 = ma.add_player("kueche")
    m2 = ma.add_player("schlafzimmer")
    client = await setup(hass, entry)
    for eid in (leader, m1, m2):
        play(hass, eid, queue="queue_g", position=37_563.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    assert len(seeks) == 1
    assert seeks[0].data["entity_id"] == leader
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_count == 1


async def test_group_member_leaving_does_not_write(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """A member pausing is ignored; the leader pausing writes once."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, leader, queue="q", position=100.0)
    play(hass, member, queue="q", position=100.0)
    await settle(hass)
    set_player(hass, member, "paused", queue="q", position=130.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    set_player(hass, leader, "paused", queue="q", position=131.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 131_000)


# -- not-knowing states ---------------------------------------------------------------


async def test_playing_to_unavailable_is_no_stop(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """A dropout writes nothing and the session survives it without a second read."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    set_player(hass, eid, "unavailable")
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    set_player(hass, eid, "playing", position=105.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    set_player(hass, eid, "paused", position=120.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 120_000)


# -- Amazon failures -------------------------------------------------------------------


async def test_404_at_start_retries_then_seeks(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sporadic 404 at the start is retried; the seek then happens."""
    monkeypatch.setattr(client_mod, "RETRY_DELAYS", (0, 0, 0))
    queue_responses(
        aioclient_mock,
        "get",
        SIDECAR_GET,
        {"status": 404},
        {"json": LAST_HEARD_RESPONSE},
    )
    eid = ma.add_player("wohnzimmer")
    assert await hass.config_entries.async_setup(entry.entry_id)
    play(hass, eid, position=37_563.0)
    await settle(hass)
    assert aioclient_mock.call_count == 2
    assert [s.data["seek_position"] for s in seeks] == [KINDLE_MS / 1000]


async def test_auth_error_at_start_drops_the_item(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A revoked device: no seek, no writes, nothing raised."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = KindleSyncAuthError("revoked")
    play(hass, eid)
    await settle(hass)
    await tick(hass, freezer)
    set_player(hass, eid, "paused", position=200.0)
    await settle(hass)
    assert seeks == []
    client.async_set_last_heard.assert_not_awaited()


async def test_write_failure_is_swallowed_and_logged_once(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failing writes do not raise and do not flood the log."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    client.async_set_last_heard.side_effect = KindleSyncConnectionError("down")
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert caplog.text.count("Writing the Kindle position failed") == 1


async def test_failed_seek_blocks_writes(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, freezer
) -> None:
    """If the seek fails, nothing is written (it would overwrite the Kindle position)."""

    async def broken_seek(call) -> None:
        raise HomeAssistantError("cannot seek")

    hass.services.async_register("media_player", "media_seek", broken_seek)
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    set_player(hass, eid, "paused", position=300.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()


# -- unload ----------------------------------------------------------------------------


async def test_unload_cancels_timers(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After unload no timer fires and no state change is handled."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await tick(hass, freezer)
    set_player(hass, eid, "paused", position=300.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()


async def test_sensor_before_any_sync(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA
) -> None:
    """The diagnostic sensor exists and is empty until the first sync."""
    await setup(hass, entry)
    state = sensor_state(hass, entry)
    assert state.state == "unknown"
    assert "asin" not in state.attributes
    reg = er.async_get(hass).async_get(state.entity_id)
    assert reg.entity_category.value == "diagnostic"
    assert reg.translation_key == "last_sync"
    assert reg.has_entity_name is True


# -- adoption of running playback (decision 4: F2, F3) ------------------------------


async def _write_once_then_stop_ha(hass, entry, ma, freezer):
    """Play, let the minute timer write 160 000 ms, then unload (HA goes down)."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 160_000)
    return eid


async def test_restart_mid_play_with_unchanged_kindle_record_does_not_seek(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The Kindle still holds our last write: nobody else moved it, no jump back."""
    eid = await _write_once_then_stop_ha(hass, entry, ma, freezer)

    def meanwhile() -> None:
        freezer.tick(timedelta(seconds=15))
        set_player(hass, eid, "playing", position=175.0)

    client = await restart(hass, entry, remote=160_000, meanwhile=meanwhile)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)
    assert seeks == []
    client.async_set_last_heard.assert_not_awaited()  # writing starts at the tick
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 235_000)


async def test_restart_mid_play_with_record_changed_by_kindle_seeks(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Somebody read on the Kindle while HA was down: the player jumps there."""
    eid = await _write_once_then_stop_ha(hass, entry, ma, freezer)

    def meanwhile() -> None:
        freezer.tick(timedelta(seconds=15))
        set_player(hass, eid, "playing", position=175.0)

    client = await restart(hass, entry, remote=500_000, meanwhile=meanwhile)
    await settle(hass)
    assert [s.data["seek_position"] for s in seeks] == [500.0]
    assert sensor_state(hass, entry).attributes["direction"] == "from_kindle"
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)  # writing began after the seek
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 235_000)


async def test_adoption_without_a_stored_write_treats_a_difference_as_foreign(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """No write of ours is known: more than 3 s of difference seeks."""
    eid = ma.add_player("wohnzimmer")
    set_player(hass, eid, "playing", position=500.0)
    await setup(hass, entry, remote=KINDLE_MS)
    await settle(hass)
    assert [s.data["seek_position"] for s in seeks] == [KINDLE_MS / 1000]


async def test_adoption_within_tolerance_does_not_seek(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Within 3 s there is no jump, with or without a stored write."""
    eid = ma.add_player("wohnzimmer")
    set_player(hass, eid, "playing", position=500.0)
    await setup(hass, entry, remote=502_000)
    await settle(hass)
    assert seeks == []


async def test_adoption_with_no_kindle_record_writes_without_a_seek(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The book has no position yet: no jump, writing begins."""
    eid = ma.add_player("wohnzimmer")
    set_player(hass, eid, "playing", position=500.0)
    client = await setup(hass, entry, remote=None)
    await settle(hass)
    assert seeks == []
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 560_000)


async def test_adopted_playback_is_not_written_before_the_read_is_done(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A slow read at startup keeps every write back (it would overwrite the record)."""
    gate = asyncio.Event()

    async def slow_read(asin: str) -> int:
        await gate.wait()
        return 500_000

    eid = ma.add_player("wohnzimmer")
    set_player(hass, eid, "playing", position=500.0)
    client = await setup(hass, entry, read=slow_read)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    set_player(hass, eid, "paused", position=560.0)
    await hass.async_block_till_done()
    client.async_set_last_heard.assert_not_awaited()
    gate.set()
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()


@pytest.mark.parametrize("origin", ["unavailable", "unknown"])
async def test_back_from_unavailable_with_a_cached_item_creates_a_session(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    freezer,
    origin: str,
) -> None:
    """F3: paused -> unavailable -> playing, the item is cached: the sync is not off."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)  # resolves and caches the item
    await settle(hass)
    set_player(hass, eid, "paused", position=142.0)  # our write: 142 000
    await settle(hass)
    client.async_get_last_heard.reset_mock()
    client.async_set_last_heard.reset_mock()
    client.async_get_last_heard.return_value = 142_000
    set_player(hass, eid, origin)
    set_player(hass, eid, "playing", position=500.0)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)
    assert seeks == []  # the record is our own write: nobody else moved it
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 560_000)
    set_player(hass, eid, "paused", position=570.0)
    await settle(hass)
    assert client.async_set_last_heard.await_args_list[-1].args == (BOOK_ASIN, 570_000)


async def test_back_from_unavailable_seeks_when_the_kindle_record_changed(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Somebody else moved the record while the player was away: jump there."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    set_player(hass, eid, "paused", position=142.0)
    await settle(hass)
    client.async_get_last_heard.return_value = 900_000
    set_player(hass, eid, "unavailable")
    set_player(hass, eid, "playing", position=500.0)
    await settle(hass)
    assert [s.data["seek_position"] for s in seeks] == [900.0]


# -- read failure at the start (decision 5: F5) ---------------------------------------


async def test_failed_read_is_retried_every_minute_before_any_write(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Timeout, then a sporadic 404, then success: seek first, writes after."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = [
        KindleSyncConnectionError("timeout"),
        KindleSyncNotFoundError("HTTP 404"),
        KINDLE_MS,
    ]
    play(hass, eid, position=100.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 2
    assert seeks == []
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 3
    assert [s.data["seek_position"] for s in seeks] == [KINDLE_MS / 1000]
    client.async_set_last_heard.assert_not_awaited()  # this tick only read
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 3  # no further read
    assert client.async_set_last_heard.await_count == 1


async def test_pause_while_the_read_keeps_failing_writes_nothing(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Nothing is written, not by a tick and not by the pause."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = KindleSyncConnectionError("timeout")
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    set_player(hass, eid, "paused", position=200.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()


async def test_timeouts_never_start_the_writing(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Timeouts and 5xx are no "no record": the read is tried again and again."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = KindleSyncConnectionError("HTTP 503")
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(8):
        await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 9
    client.async_set_last_heard.assert_not_awaited()
    assert seeks == []


async def test_five_404_in_a_row_mean_no_record_yet(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After five 404 reads the writing begins, without a seek."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = KindleSyncNotFoundError("HTTP 404")
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(3):  # attempts 2, 3, 4
        await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 4
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)  # attempt 5: now it counts as "no record yet"
    assert client.async_get_last_heard.await_count == 5
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 5
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 400_000)
    assert seeks == []
    set_player(hass, eid, "paused", position=470.0)
    await settle(hass)
    assert client.async_set_last_heard.await_args_list[-1].args == (BOOK_ASIN, 470_000)


async def test_a_timeout_between_404_resets_the_count(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Only five 404 in a row count; a timeout in between starts the count again."""
    nf = KindleSyncNotFoundError("HTTP 404")
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = (
        [nf] * 4 + [KindleSyncConnectionError("timeout")] + [nf] * 5
    )
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(8):  # attempts 2 ... 9
        await tick(hass, freezer)
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)  # attempt 10 = the fifth 404 in a row
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_count == 1


async def test_persistent_404_with_the_real_client(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
    freezer,
) -> None:
    """Real client: 5 reads of 1 + 3 attempts each, only then the first write."""
    monkeypatch.setattr(client_mod, "RETRY_DELAYS", (0, 0, 0))
    aioclient_mock.get(SIDECAR_GET, status=404)
    aioclient_mock.post(SIDECAR_GET, text="")
    eid = ma.add_player("wohnzimmer")
    assert await hass.config_entries.async_setup(entry.entry_id)
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(4):
        await tick(hass, freezer)
    assert [c[0].lower() for c in aioclient_mock.mock_calls] == ["get"] * 20
    assert seeks == []
    await tick(hass, freezer)
    assert [c[0].lower() for c in aioclient_mock.mock_calls][20:] == ["post"]


# -- groups: hand-over (F1) ----------------------------------------------------------


async def test_group_member_reports_first_and_leaves_while_the_leader_plays_on(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The session belongs to the queue: the leader carries it on, one writer, one seek."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=500_000)
    play(hass, member, queue="q", position=100.0)
    play(hass, leader, queue="q", position=100.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    assert [s.data["entity_id"] for s in seeks] == [member]
    # the member leaves the group (its own idle queue), the leader plays on
    set_player(hass, member, "idle", uri=None, position=None, queue=member)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 160_000)
    set_player(hass, leader, "paused", queue="q", position=170.0)
    await settle(hass)
    assert client.async_set_last_heard.await_args_list[-1].args == (
        BOOK_ASIN,
        170_000,
    )
    assert client.async_set_last_heard.await_count == 2
    assert client.async_get_last_heard.await_count == 1  # no new read
    assert len(seeks) == 1  # no second seek


async def test_group_owner_unavailable_while_the_group_plays_on(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A dropout of the first player hands over; the final write still happens."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, member, queue="q", position=100.0)
    play(hass, leader, queue="q", position=100.0)
    await settle(hass)
    set_player(hass, member, "unavailable")
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 160_000)
    set_player(hass, leader, "paused", queue="q", position=170.0)
    await settle(hass)
    assert client.async_set_last_heard.await_args_list[-1].args == (BOOK_ASIN, 170_000)
    # the member comes back paused: a known stop, but the session is over
    set_player(hass, member, "paused", position=170.0)
    await settle(hass)
    assert client.async_set_last_heard.await_count == 2
    assert client.async_get_last_heard.await_count == 1


@pytest.mark.parametrize("owner_pauses_first", [True, False])
async def test_group_pausing_writes_once_with_the_last_players_position(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    owner_pauses_first: bool,
) -> None:
    """Whichever player pauses first: the write comes with the last one."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, member, queue="q", position=100.0)  # the owner
    play(hass, leader, queue="q", position=100.0)
    await settle(hass)
    first, second = (member, leader) if owner_pauses_first else (leader, member)
    set_player(hass, first, "paused", queue="q", position=130.0)
    await settle(hass)
    client.async_set_last_heard.assert_not_awaited()
    set_player(hass, second, "paused", queue="q", position=131.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 131_000)


# -- dropout, then a stop (F7) -------------------------------------------------------


async def test_dropout_then_pause_writes_the_position_of_the_new_state(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """playing -> unavailable -> paused: the stop is known, the position is written."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    set_player(hass, eid, "unavailable")
    set_player(hass, eid, "paused", position=120.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 120_000)
    set_player(hass, eid, "playing", position=120.0)  # afterwards a normal start
    await settle(hass)
    assert client.async_get_last_heard.await_count == 2


async def test_dropout_then_idle_writes_the_position_before_the_dropout(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """No position in the new state: the last known one, extrapolated to the dropout."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    freezer.tick(timedelta(seconds=20))
    set_player(hass, eid, "unavailable")
    freezer.tick(timedelta(seconds=30))
    set_player(hass, eid, "idle", position=None, uri=None)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 120_000)


# -- write queue (F4) ----------------------------------------------------------------


async def test_a_hanging_write_keeps_the_queue_bounded(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """One write runs, one waits; the newest position wins, nothing piles up."""
    gate = asyncio.Event()
    started: list[int] = []

    async def hang(asin: str, pos: int) -> None:
        started.append(pos)
        await gate.wait()

    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    client.async_set_last_heard.side_effect = hang
    play(hass, eid, position=100.0)
    await settle(hass)
    for _ in range(5):
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert started == [160_000]
    gate.set()
    await settle(hass)
    assert started == [160_000, 400_000]


async def test_a_hanging_write_does_not_hold_back_the_read_of_another_book(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Reads and writes of other ASINs do not wait for a hanging write."""
    gate = asyncio.Event()

    async def hang(asin: str, pos: int) -> None:
        await gate.wait()

    a = ma.add_player("wohnzimmer")
    b = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    client.async_set_last_heard.side_effect = hang
    play(hass, a, uri=BOOK_URI, queue="qa", position=100.0)
    await settle(hass)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.async_set_last_heard.await_count == 1  # hanging
    play(hass, b, uri=BOOK2_URI, queue="qb", position=100.0)
    await hass.async_block_till_done()
    assert client.async_get_last_heard.await_args_list[-1].args == (BOOK2_ASIN,)
    gate.set()
    await settle(hass)


async def test_the_pause_write_lands_before_the_read_of_a_quick_restart(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Same book: the read waits for the write (else it reads the old position)."""
    gate = asyncio.Event()
    log: list[tuple] = []

    async def write(asin: str, pos: int) -> None:
        log.append(("write-start", pos))
        await gate.wait()
        log.append(("write-end", pos))

    async def read(asin: str) -> int:
        log.append(("read", asin))
        return 142_000

    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    client.async_set_last_heard.side_effect = write
    client.async_get_last_heard.side_effect = read
    play(hass, eid, position=100.0)
    await settle(hass)
    log.clear()
    set_player(hass, eid, "paused", position=142.0)  # the write hangs
    await hass.async_block_till_done()
    set_player(hass, eid, "playing", position=142.0)  # quick restart
    await hass.async_block_till_done()
    assert log == [("write-start", 142_000)]  # the read waits
    gate.set()
    await settle(hass)
    assert log == [
        ("write-start", 142_000),
        ("write-end", 142_000),
        ("read", BOOK_ASIN),
    ]


async def test_final_write_is_not_repeated_for_an_unchanged_position(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The tick wrote 160 000; a pause at exactly that position writes nothing more."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    set_player(hass, eid, "paused", position=160.0)
    await settle(hass)
    client.async_set_last_heard.assert_awaited_once_with(BOOK_ASIN, 160_000)


# -- repair issue while Music Assistant reloads (F6) ----------------------------------


@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.UNLOAD_IN_PROGRESS,
        ConfigEntryState.SETUP_IN_PROGRESS,
        ConfigEntryState.SETUP_RETRY,
    ],
)
async def test_ma_reload_states_do_not_raise_the_issue(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, state: ConfigEntryState
) -> None:
    """While Music Assistant is reloading or retrying there is no flapping issue."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry)
    ma.entry.mock_state(hass, state)
    set_player(hass, eid, "unavailable")
    await settle(hass)
    assert _issue(hass, entry) is None


@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.NOT_LOADED,
        ConfigEntryState.SETUP_ERROR,
        ConfigEntryState.MIGRATION_ERROR,
        ConfigEntryState.FAILED_UNLOAD,
    ],
)
async def test_ma_in_a_failed_state_raises_the_issue(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, state: ConfigEntryState
) -> None:
    """A Music Assistant entry that stays down counts as missing."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry)
    ma.entry.mock_state(hass, state)
    set_player(hass, eid, "unavailable")
    await settle(hass)
    assert _issue(hass, entry) is not None


# -- Amazon rejected the device (F10) ------------------------------------------------


async def test_no_amazon_requests_while_auth_failed(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After a 401 the minute timer sends no reads and no writes until reauth reloads."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_count == 1
    client._auth_failed = True
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_count == 1
    # a session that still waits for its read does not retry it either
    other = ma.add_player("kueche")
    client._auth_failed = False
    client.async_get_last_heard.side_effect = KindleSyncConnectionError("timeout")
    play(hass, other, uri=BOOK2_URI, queue="qb", position=5.0)
    await settle(hass)
    reads = client.async_get_last_heard.await_count
    client._auth_failed = True
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == reads


# -- review round 2 ---------------------------------------------------------


@pytest.mark.parametrize("pause_first", ["leader", "member"])
@pytest.mark.parametrize("first", ["leader", "member"])
async def test_group_book_switch_one_final_write_then_one_normal_start(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    freezer,
    first,
    pause_first,
) -> None:
    """Both players of a group switch the book, in either order.

    One final write for book one, one normal start for book two (read and seek,
    decision 2), one writer, one final write for book two, no session left.
    """
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    switch = (leader, member) if first == "leader" else (member, leader)
    client = await setup(hass, entry, remote=100_000)
    play(hass, leader, queue="q", position=100.0)
    play(hass, member, queue="q", position=100.0)
    await settle(hass)
    assert seeks == []
    for eid in switch:
        set_player(hass, eid, "playing", uri=BOOK2_URI, queue="q", position=0.0)
        await settle(hass)
    assert [c.args[0] for c in client.async_get_last_heard.await_args_list] == [
        BOOK_ASIN,
        BOOK2_ASIN,
    ]
    assert [c.args for c in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 100_000)
    ]
    assert [s.data["seek_position"] for s in seeks] == [100.0]
    await tick(hass, freezer)  # one writer, not two
    assert [c.args for c in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 100_000),
        (BOOK2_ASIN, 60_000),
    ]
    pauses = (leader, member) if pause_first == "leader" else (member, leader)
    for eid in pauses:
        set_player(hass, eid, "paused", uri=BOOK2_URI, queue="q", position=70.0)
        await settle(hass)
    assert [c.args for c in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 100_000),
        (BOOK2_ASIN, 60_000),
        (BOOK2_ASIN, 70_000),
    ]
    sync = entry.runtime_data.sync
    assert sync._sessions == {}
    assert sync._by_player == {}


async def test_group_book_switch_then_next_day_resume_reads_and_seeks(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After the switch and a pause, the next start reads again (no stale session)."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, leader, queue="q", position=100.0)
    play(hass, member, queue="q", position=100.0)
    await settle(hass)
    for eid in (leader, member):
        set_player(hass, eid, "playing", uri=BOOK2_URI, queue="q", position=0.0)
    await settle(hass)
    for eid in (member, leader):
        set_player(hass, eid, "paused", uri=BOOK2_URI, queue="q", position=30.0)
    await settle(hass)
    seeks.clear()
    client.async_get_last_heard.return_value = 900_000  # read on the Kindle meanwhile
    reads = client.async_get_last_heard.await_count
    freezer.tick(timedelta(hours=10))
    for eid in (member, leader):
        set_player(hass, eid, "playing", uri=BOOK2_URI, queue="q", position=30.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == reads + 1
    assert [s.data["seek_position"] for s in seeks] == [900.0]


async def test_group_member_pauses_while_other_already_plays_the_next_book(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The last player of book one pauses: book one ends, book two starts normally."""
    leader = ma.add_player("wohnzimmer")
    member = ma.add_player("kueche")
    client = await setup(hass, entry, remote=100_000)
    play(hass, leader, queue="q", position=100.0)
    play(hass, member, queue="q", position=100.0)
    await settle(hass)
    set_player(hass, leader, "playing", uri=BOOK2_URI, queue="q", position=0.0)
    await settle(hass)  # the member still plays book one: nothing changes
    assert client.async_get_last_heard.await_count == 1
    set_player(hass, member, "paused", queue="q", position=120.0)
    await settle(hass)
    assert [c.args for c in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 120_000)
    ]
    assert [c.args[0] for c in client.async_get_last_heard.await_args_list] == [
        BOOK_ASIN,
        BOOK2_ASIN,
    ]
    assert [s.data["entity_id"] for s in seeks] == [leader]


async def test_adoption_survives_a_failed_item_lookup(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A lookup error during adoption is retried as adoption, not as a normal start."""
    eid = ma.add_player("wohnzimmer")
    set_player(hass, eid, "playing", position=500.0)
    original = ma.lookup.side_effect
    calls = {"n": 0}

    async def flaky(uri):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Music Assistant busy")
        return await original(uri)

    ma.lookup.side_effect = flaky
    client = await setup(hass, entry, remote=100_000)
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    entry.runtime_data.sync._own[BOOK_ASIN] = 100_000  # Kindle holds our last write
    freezer.tick(timedelta(seconds=60))  # events retry a failed lookup once a minute
    set_player(hass, eid, "playing", position=560.0)  # next event, from playing
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)
    assert seeks == []


async def test_adoption_survives_music_assistant_still_loading(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """MA is not loaded when the playing player appears: adoption goes on once it is."""
    eid = await _write_once_then_stop_ha(hass, entry, ma, freezer)  # own = 160 000

    def meanwhile() -> None:
        freezer.tick(timedelta(seconds=15))
        ma.entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
        set_player(hass, eid, "unavailable")

    client = await restart(hass, entry, remote=160_000, meanwhile=meanwhile)
    set_player(hass, eid, "playing", position=175.0)
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    ma.entry.mock_state(hass, ConfigEntryState.LOADED)
    freezer.tick(timedelta(seconds=5))
    set_player(hass, eid, "playing", position=180.0)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)
    assert seeks == []


async def test_unresolved_item_is_retried_by_the_tick(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A failed lookup of a normal start is retried at the next minute tick."""
    eid = ma.add_player("wohnzimmer")
    original = ma.lookup.side_effect
    calls = {"n": 0}

    async def flaky(uri):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Music Assistant busy")
        return await original(uri)

    ma.lookup.side_effect = flaky
    client = await setup(hass, entry, remote=500_000)
    play(hass, eid, position=100.0)
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    assert [s.data["seek_position"] for s in seeks] == [500.0]
    client.async_set_last_heard.assert_not_awaited()


async def test_read_that_works_while_nobody_plays_does_not_make_the_session_ready(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """No player plays when the read comes back: read and seek again on the next play."""
    gate = asyncio.Event()
    calls = {"n": 0}

    async def slow(asin):
        calls["n"] += 1
        if calls["n"] == 1:
            await gate.wait()
        return 500_000

    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, read=slow)
    play(hass, eid, position=100.0)
    await hass.async_block_till_done()  # the read waits at the gate
    set_player(hass, eid, "unavailable")
    gate.set()
    await settle(hass)
    assert seeks == []
    await tick(hass, freezer)
    assert calls["n"] == 1  # nobody plays: no read
    client.async_set_last_heard.assert_not_awaited()
    set_player(hass, eid, "playing", position=175.0)
    await settle(hass)
    assert calls["n"] == 2
    assert [s.data["seek_position"] for s in seeks] == [500.0]
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once()


async def test_failed_read_then_dropout_reads_only_when_playing_again(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After a failed start read the player drops out: no read at all until it plays."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    client.async_get_last_heard.side_effect = [
        KindleSyncConnectionError("timeout"),
        500_000,
    ]
    play(hass, eid, position=100.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    set_player(hass, eid, "unavailable")
    await settle(hass)
    for _ in range(3):
        await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 1
    set_player(hass, eid, "playing", position=175.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 2
    assert [s.data["seek_position"] for s in seeks] == [500.0]
    client.async_set_last_heard.assert_not_awaited()
    await tick(hass, freezer)
    client.async_set_last_heard.assert_awaited_once()


async def test_normal_start_seeks_even_if_kindle_holds_our_own_last_write(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """Decision 2: only adoption compares with the own write; a new start always seeks."""
    eid = ma.add_player("wohnzimmer")
    await setup(hass, entry, remote=100_000)
    entry.runtime_data.sync._own[BOOK_ASIN] = 100_000
    play(hass, eid, position=500.0)
    await settle(hass)
    assert [s.data["seek_position"] for s in seeks] == [100.0]


async def test_unexpected_write_error_is_logged_once_and_writing_goes_on(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    ma: FakeMA,
    seeks: list,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A non-Kindle Sync exception in the worker is caught and logged once."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=100_000)
    client.async_set_last_heard.side_effect = [
        RuntimeError("boom"),
        RuntimeError("boom"),
        None,
    ]
    play(hass, eid, position=100.0)
    await settle(hass)
    await tick(hass, freezer)
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert client.async_set_last_heard.await_count == 3
    assert caplog.text.count("Writing the Kindle position failed") == 1
    assert "never retrieved" not in caplog.text
    assert all(not s.running for s in entry.runtime_data.sync._slots.values())


async def test_state_events_after_a_failed_read_do_not_read_again(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """After a failed start read only the minute tick retries, not every state event."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, read=KindleSyncNotFoundError("404"))
    play(hass, eid, position=100.0)
    await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    for i in range(6):
        freezer.tick(timedelta(seconds=5))
        set_player(hass, eid, "playing", position=105.0 + 5 * i)
        await settle(hass)
    assert client.async_get_last_heard.await_count == 1
    await tick(hass, freezer)
    assert client.async_get_last_heard.await_count == 2
    client.async_set_last_heard.assert_not_awaited()


async def test_three_players_two_switch_the_book_third_pauses_on_the_old_one(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """A and B switch to book two, C (last on book one) pauses, then A and B pause.

    One final write for book one, one normal start for book two, one final write
    for book two, no session left.
    """
    a = ma.add_player("a")
    b = ma.add_player("b")
    c = ma.add_player("c")
    client = await setup(hass, entry, remote=100_000)
    for eid in (a, b, c):
        play(hass, eid, queue="q", position=100.0)
    await settle(hass)
    set_player(hass, a, "playing", uri=BOOK2_URI, queue="q", position=0.0)
    set_player(hass, b, "playing", uri=BOOK2_URI, queue="q", position=0.0)
    await settle(hass)
    set_player(hass, c, "paused", queue="q", position=110.0)
    await settle(hass)
    for eid in (a, b):
        set_player(hass, eid, "paused", uri=BOOK2_URI, queue="q", position=50.0)
        await settle(hass)
    assert [c_.args for c_ in client.async_set_last_heard.await_args_list] == [
        (BOOK_ASIN, 110_000),
        (BOOK2_ASIN, 50_000),
    ]
    assert [c_.args[0] for c_ in client.async_get_last_heard.await_args_list] == [
        BOOK_ASIN,
        BOOK2_ASIN,
    ]
    sync = entry.runtime_data.sync
    assert sync._sessions == {}
    assert sync._by_player == {}


async def test_failing_lookup_is_not_repeated_by_every_state_event(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The first lookup is immediate; events retry at most once a minute, the tick always."""
    eid = ma.add_player("wohnzimmer")

    async def broken(uri):
        raise RuntimeError("Music Assistant busy")

    ma.lookup.side_effect = broken
    await setup(hass, entry)
    play(hass, eid, position=100.0)
    await settle(hass)
    assert ma.lookup.await_count == 1  # first attempt at once
    for i in range(10):
        freezer.tick(timedelta(seconds=5))
        set_player(hass, eid, "playing", position=105.0 + 5 * i)
        await settle(hass)
    assert ma.lookup.await_count == 1  # 50 s: no event looks up again
    await tick(hass, freezer, 10)  # 60 s after the failure: the tick retries
    assert ma.lookup.await_count == 2
    freezer.tick(timedelta(seconds=5))
    set_player(hass, eid, "playing", position=200.0)
    await settle(hass)
    assert ma.lookup.await_count == 2  # a minute is counted from the last failure
    freezer.tick(timedelta(seconds=60))
    set_player(hass, eid, "playing", position=260.0)
    await settle(hass)
    assert ma.lookup.await_count == 3  # a state event after a minute may retry


async def test_no_read_when_the_player_drops_out_while_the_item_is_resolved(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """The lookup returns when no player of the queue plays: no read happens."""
    eid = ma.add_player("wohnzimmer")
    gate = asyncio.Event()
    original = ma.lookup.side_effect

    async def slow(uri):
        await gate.wait()
        return await original(uri)

    ma.lookup.side_effect = slow
    client = await setup(hass, entry)
    play(hass, eid, position=100.0)
    await hass.async_block_till_done()  # the lookup waits at the gate
    set_player(hass, eid, "unavailable")
    gate.set()
    await settle(hass)
    client.async_get_last_heard.assert_not_awaited()
    set_player(hass, eid, "playing", position=175.0)
    await settle(hass)
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)


# -- the client comes from Music Assistant's helper --------------------------

MA_HELPERS = "homeassistant.components.music_assistant.helpers"
MA_HELPER = f"{MA_HELPERS}.get_music_assistant_client"


async def test_the_client_comes_from_the_music_assistant_helper(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """The lookup uses what the helper returns, not the MA entry's data."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=500_000)
    lookup = AsyncMock(return_value=audiobook(ASIN, "From the helper"))
    mass = SimpleNamespace(music=SimpleNamespace(get_item_by_uri=lookup))
    with patch(MA_HELPER, return_value=mass) as helper:
        play(hass, eid)
        await settle(hass)
    helper.assert_called_with(hass, ma.entry.entry_id)
    lookup.assert_awaited_once_with(BOOK_URI)
    ma.lookup.assert_not_awaited()
    client.async_get_last_heard.assert_awaited_once_with(ASIN)


async def test_an_entry_that_is_not_loaded_is_unresolved(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list
) -> None:
    """Not loaded: the helper is not asked and the item stays unresolved."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry)
    ma.entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with patch(MA_HELPER) as helper:
        assert await entry.runtime_data.sync._async_resolve(eid, BOOK_URI) is (
            _UNRESOLVED
        )
        play(hass, eid)
        await settle(hass)
    helper.assert_not_called()
    client.async_get_last_heard.assert_not_awaited()


async def test_a_validation_error_of_the_helper_is_unresolved(
    hass: HomeAssistant, entry: MockConfigEntry, ma: FakeMA, seeks: list, freezer
) -> None:
    """``ServiceValidationError`` counts as "no client": retried, never a crash."""
    eid = ma.add_player("wohnzimmer")
    client = await setup(hass, entry, remote=500_000)
    with patch(MA_HELPER, side_effect=ServiceValidationError("Entry not loaded")):
        assert await entry.runtime_data.sync._async_resolve(eid, BOOK_URI) is (
            _UNRESOLVED
        )
        play(hass, eid)
        await settle(hass)
        assert _issue(hass, entry) is not None
    ma.lookup.assert_not_awaited()
    client.async_get_last_heard.assert_not_awaited()
    await tick(hass, freezer)  # the helper answers again: the session goes on
    client.async_get_last_heard.assert_awaited_once_with(BOOK_ASIN)


@pytest.mark.parametrize("ma_entry", [False, True], ids=["no_entry", "not_loaded"])
async def test_without_music_assistant_the_helper_is_never_imported(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    ma_entry: bool,
) -> None:
    """Any import of the helper would raise here; the entry loads and stays idle."""
    monkeypatch.setitem(sys.modules, MA_HELPERS, None)
    eid = "media_player.x"
    if ma_entry:
        eid = FakeMA(hass).add_player("wohnzimmer")
    client = await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    play(hass, eid)
    await settle(hass)
    assert _issue(hass, entry) is not None
    client.async_get_last_heard.assert_not_awaited()
    if ma_entry:
        sync = entry.runtime_data.sync
        assert await sync._async_resolve(eid, BOOK_URI) is _UNRESOLVED


def test_the_modules_import_without_the_music_assistant_packages() -> None:
    """A fresh interpreter without MA's packages can import every module."""
    code = """
import sys
for name in (
    "music_assistant_client",
    "music_assistant_models",
    "homeassistant.components.music_assistant",
):
    sys.modules[name] = None
from custom_components.kindle_sync import config_flow, diagnostics, sensor, sync
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
