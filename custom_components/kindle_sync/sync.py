"""Sync of Music Assistant audiobook positions with the Kindle position.

Rules (see README): at the start of an audiobook the Kindle position is read and
the player seeks to it when it differs by more than 3 s; only after that the
position is written once a minute while playing and at once when the last
player of the queue leaves ``playing``. One session (one writer) per MA queue;
it survives a hand-over between the players of a group.
``unavailable``/``unknown`` are no knowledge and never start or stop anything.
Playback that is already running (restart, reload, player back from
``unavailable``) is adopted: the Kindle position is read and the player jumps
only if somebody else changed it since the last write of this integration.
A failed read at the start is retried every minute while a player of the queue
plays; nothing is written until a read and its seek decision have worked
against a playing player (five 404 in a row count as "no record yet").
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .client import (
    KindleSyncAuthError,
    KindleSyncClient,
    KindleSyncConnectionError,
    KindleSyncError,
    KindleSyncNotFoundError,
)
from .const import (
    AUDIBLE_PROVIDER,
    DIRECTION_FROM_KINDLE,
    DIRECTION_TO_KINDLE,
    DOMAIN,
    ISSUE_MA_NOT_FOUND,
    MA_DOMAIN,
    NOT_FOUND_LIMIT,
    SEEK_TOLERANCE_MS,
    WRITE_INTERVAL_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

NOT_KNOWN = ("unavailable", "unknown")
PLAYING = "playing"
# Result of a failed item lookup (not cached, retried): unlike ``None``, which
# means "no Audible mapping".
_UNRESOLVED: Any = object()
# The lookup itself raised (MA loaded but failing): retried by state events at
# most once per ``WRITE_INTERVAL_SECONDS``, by the tick every time.
_LOOKUP_FAILED: Any = object()


def signal_name(entry_id: str) -> str:
    """Dispatcher signal for a new sync record."""
    return f"{DOMAIN}_sync_{entry_id}"


@dataclass(frozen=True)
class SyncRecord:
    """The last successful sync (for the diagnostic sensor)."""

    at: datetime
    asin: str
    title: str | None
    position_ms: int
    direction: str


@dataclass
class Session:
    """One writer for one MA queue (the players of a group share it)."""

    owner: str  # the player that drives seeks; changes on a hand-over
    queue: str
    uri: str
    adopt: bool  # running playback taken over (compare with our last write)
    asin: str | None = None
    title: str | None = None
    ready: bool = False  # a read and its seek decision worked: writing may begin
    blocked: bool = False
    not_found: int = 0  # consecutive 404 answers of the start read
    waiting: bool = False  # the read waits for a playing player (no read failed)
    # after a failed lookup: state events must not look up again before this time
    resolve_after: datetime | None = None
    last_written: int | None = None
    # last known position of a player before it dropped out (by entity_id)
    dropout: dict[str, int] = field(default_factory=dict)
    task: asyncio.Task | None = None  # start / read task
    unsub_timer: CALLBACK_TYPE | None = None


@dataclass
class WriteSlot:
    """Writes of one ASIN: one running worker, at most one pending write."""

    pending: tuple[str | None, int] | None = None
    running: bool = False
    task: asyncio.Task | None = None


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return dt_util.parse_datetime(value)
    return None


def position_ms(state: State, now: datetime) -> int | None:
    """Current position in ms: attribute plus time since it was updated."""
    pos = state.attributes.get("media_position")
    if pos is None:
        return None
    try:
        seconds = float(pos)
    except (TypeError, ValueError):
        return None
    updated = _as_datetime(state.attributes.get("media_position_updated_at"))
    if state.state == PLAYING and updated is not None:
        seconds += max(0.0, (now - updated).total_seconds())
    duration = state.attributes.get("media_duration")
    if isinstance(duration, int | float) and duration > 0:
        seconds = min(seconds, float(duration))
    return max(0, int(seconds * 1000))


def _is_audiobook_uri(uri: Any) -> bool:
    return isinstance(uri, str) and "://audiobook/" in uri


# MA entry states in which Music Assistant counts as gone. The transitional
# states (setup, retry, unload in progress) count as present: a reload of
# Music Assistant must not flash the repair issue.
_MA_GONE = (
    ConfigEntryState.NOT_LOADED,
    ConfigEntryState.SETUP_ERROR,
    ConfigEntryState.MIGRATION_ERROR,
    ConfigEntryState.FAILED_UNLOAD,
)


def _queue_of(state: State, entity_id: str) -> str:
    return state.attributes.get("active_queue") or entity_id


class SyncManager:
    """Watches Music Assistant players and syncs audiobook positions."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: KindleSyncClient,
        store: Store[dict[str, Any]],
    ) -> None:
        """Initialize; ``store`` keeps the last position this integration wrote."""
        self._hass = hass
        self._entry = entry
        self._client = client
        self._store = store
        self._sessions: dict[str, Session] = {}  # by queue
        self._by_player: dict[str, Session] = {}  # players seen playing in a session
        # uri -> (asin, title) or None (no Audible mapping); never caches errors
        self._cache: dict[str, tuple[str, str | None] | None] = {}
        self._slots: dict[str, WriteSlot] = {}  # by ASIN
        self._own: dict[str, int] = {}  # ASIN -> position this integration wrote
        self._write_failing = False
        self._issue_id = f"{ISSUE_MA_NOT_FOUND}_{entry.entry_id}"
        self._issue_raised = False
        self._unsub: CALLBACK_TYPE | None = None
        self.last_sync: SyncRecord | None = None

    async def async_load(self) -> None:
        """Load the positions this integration wrote before the last restart."""
        data = await self._store.async_load() or {}
        written = data.get("last_written")
        if isinstance(written, dict):
            for asin, pos in written.items():
                if isinstance(pos, int) and not isinstance(pos, bool):
                    self._own[asin] = pos

    # -- lifecycle ---------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Start watching; adopt players that already play."""
        self._unsub = self._hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._on_state_changed, event_filter=self._filter
        )
        self._update_issue()
        for state in self._hass.states.async_all("media_player"):
            if self._is_ma_player(state.entity_id):
                self._handle(state.entity_id, None, state)

    @callback
    def async_stop(self) -> None:
        """Stop watching, cancel timers and start tasks, clear the issue."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        for session in list(self._sessions.values()):
            self._drop(session)
        ir.async_delete_issue(self._hass, DOMAIN, self._issue_id)
        self._issue_raised = False

    # -- Music Assistant access -------------------------------------------

    def _is_ma_player(self, entity_id: str) -> bool:
        if not entity_id.startswith("media_player."):
            return False
        reg = er.async_get(self._hass).async_get(entity_id)
        return reg is not None and reg.platform == MA_DOMAIN

    @callback
    def _filter(self, event_data: Any) -> bool:
        return self._is_ma_player(event_data["entity_id"])

    def _mass_of(self, config_entry: ConfigEntry | None) -> Any | None:
        """The MA client of the HA ``music_assistant`` integration, or None.

        Comes from the integration's own helper (checked at both HA versions in
        tests/test_ma_contract.py); its entry data is never read directly.
        """
        if config_entry is None or config_entry.state is not ConfigEntryState.LOADED:
            return None
        # Imported here: music_assistant is only in ``after_dependencies``, so
        # without a set-up MA its packages are missing and Kindle Sync must load.
        # No ImportError handling: a removed helper has to fail loudly.
        from homeassistant.components.music_assistant.helpers import (
            get_music_assistant_client,
        )

        try:
            mass = get_music_assistant_client(self._hass, config_entry.entry_id)
        except ServiceValidationError:
            return None
        return mass if getattr(mass, "music", None) is not None else None

    def _ma_present(self, config_entry: ConfigEntry) -> bool:
        if config_entry.state is ConfigEntryState.LOADED:
            return self._mass_of(config_entry) is not None
        return config_entry.state not in _MA_GONE

    def _update_issue(self) -> None:
        found = any(
            self._ma_present(e)
            for e in self._hass.config_entries.async_entries(MA_DOMAIN)
        )
        if not found and not self._issue_raised:
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_MA_NOT_FOUND,
            )
            self._issue_raised = True
        elif found and self._issue_raised:
            ir.async_delete_issue(self._hass, DOMAIN, self._issue_id)
            self._issue_raised = False

    async def _async_resolve(
        self, entity_id: str, uri: str
    ) -> tuple[str, str | None] | None:
        """Map an MA item URI to (ASIN, title) via the Audible provider mapping.

        Returns ``None`` for "no Audible mapping", ``_UNRESOLVED`` when MA is not
        loaded and ``_LOOKUP_FAILED`` when the lookup raised: both are retried.
        """
        if uri in self._cache:
            return self._cache[uri]
        reg = er.async_get(self._hass).async_get(entity_id)
        config_entry = (
            self._hass.config_entries.async_get_entry(reg.config_entry_id)
            if reg is not None and reg.config_entry_id
            else None
        )
        mass = self._mass_of(config_entry)
        if mass is None:
            return _UNRESOLVED
        try:
            item = await mass.music.get_item_by_uri(uri)
        except Exception as err:  # noqa: BLE001 - MA errors must never break us
            _LOGGER.debug("Music Assistant item lookup failed for %s: %s", uri, err)
            return _LOOKUP_FAILED
        result: tuple[str, str | None] | None = None
        for mapping in getattr(item, "provider_mappings", None) or ():
            if mapping.provider_domain == AUDIBLE_PROVIDER and mapping.item_id:
                result = (mapping.item_id, getattr(item, "name", None))
                break
        self._cache[uri] = result
        return result

    # -- the players of a queue ----------------------------------------------

    def _players_of(self, queue: str, uri: str | None, owner: str | None) -> list[State]:
        """MA players in ``queue`` that play ``uri`` (any audiobook if None)."""
        found = [
            s
            for s in self._hass.states.async_all("media_player")
            if s.state == PLAYING
            and _queue_of(s, s.entity_id) == queue
            and (
                s.attributes.get("media_content_id") == uri
                if uri is not None
                else _is_audiobook_uri(s.attributes.get("media_content_id"))
            )
            and self._is_ma_player(s.entity_id)
        ]
        found.sort(key=lambda s: s.entity_id != owner)  # owner first
        return found

    def _playing_in_queue(self, session: Session) -> list[State]:
        """MA players that play the session's item in the session's queue."""
        return self._players_of(session.queue, session.uri, session.owner)

    # -- state handling ------------------------------------------------------

    @callback
    def _on_state_changed(self, event: Event) -> None:
        self._update_issue()
        self._handle(
            event.data["entity_id"],
            event.data.get("old_state"),
            event.data.get("new_state"),
        )

    @callback
    def _handle(self, entity_id: str, old: State | None, new: State | None) -> None:
        session = self._by_player.get(entity_id)
        if new is None or new.state in NOT_KNOWN:
            # No knowledge: never a start or stop event. Remember the last known
            # position (a later stop writes it) and let the group play on.
            if session is not None and old is not None and old.state == PLAYING:
                at = new.last_updated if new is not None else dt_util.utcnow()
                pos = position_ms(old, at)
                if pos is not None:
                    session.dropout[entity_id] = pos
            if session is not None and not session.ready:
                self._note_idle(session)
            return
        origin_known = old is not None and old.state not in NOT_KNOWN
        old_playing = origin_known and old is not None and old.state == PLAYING

        if new.state != PLAYING:
            if session is not None:
                self._leave(session, entity_id, new, old if old_playing else None)
            return

        uri = new.attributes.get("media_content_id")
        if session is not None:
            if session.uri == uri:
                session.dropout.pop(entity_id, None)
                self._kick(session, event=True)  # unfinished resolve or read
                return  # still the same item (also after a dropout)
            self._leave(session, entity_id, new, old if old_playing else None)
        if not _is_audiobook_uri(uri):
            return
        queue = _queue_of(new, entity_id)
        existing = self._sessions.get(queue)
        if existing is not None:
            if existing.uri == uri:
                # Group member: the queue already has its session and writer.
                self._by_player[entity_id] = existing
                owner = self._hass.states.get(existing.owner)
                if owner is None or owner.state != PLAYING:
                    existing.owner = entity_id
                self._kick(existing, event=True)
            return
        # A known origin is a normal start. Not knowing the origin (restart,
        # reload, back from unavailable) means running playback: adopt it.
        self._begin(entity_id, queue, uri, adopt=not origin_known)

    def _begin(self, entity_id: str, queue: str, uri: str, *, adopt: bool) -> None:
        session = Session(owner=entity_id, queue=queue, uri=uri, adopt=adopt)
        self._sessions[queue] = session
        self._by_player[entity_id] = session
        # Every player of the queue that already plays this item belongs to it
        # (a group that switched the book player by player).
        for state in self._players_of(queue, uri, entity_id):
            self._by_player.setdefault(state.entity_id, session)

        @callback
        def _tick(now: datetime) -> None:
            self._on_tick(session)

        session.unsub_timer = async_track_time_interval(
            self._hass, _tick, timedelta(seconds=WRITE_INTERVAL_SECONDS)
        )
        self._kick(session)

    def _note_idle(self, session: Session) -> None:
        """No player of the queue plays: a read that is due waits for one."""
        if session.asin is not None and not self._playing_in_queue(session):
            session.waiting = True

    def _kick(self, session: Session, *, event: bool = False) -> None:
        """Start the resolve (if not done) or the read (if not ready), unless busy.

        A state event restarts a read only if it waited for a playing player;
        a failed read is retried by the minute tick, not by every event.
        """
        if session.task is not None and not session.task.done():
            return
        if not session.ready:
            self._note_idle(session)
        if session.asin is None:
            if (
                event
                and session.resolve_after is not None
                and dt_util.utcnow() < session.resolve_after
            ):
                return  # a lookup failed lately: only the tick retries it
            coro = self._async_run_start(session)
            name = f"{DOMAIN}_start"
        elif (
            not session.ready
            and (session.waiting or not event)
            and self._playing_in_queue(session)
        ):
            coro = self._async_read_step(session)
            name = f"{DOMAIN}_read"
        else:
            return
        session.task = self._entry.async_create_background_task(
            self._hass, coro, name
        )

    def _drop(self, session: Session) -> None:
        if session.unsub_timer is not None:
            session.unsub_timer()
            session.unsub_timer = None
        if session.task is not None and not session.task.done():
            session.task.cancel()
        if self._sessions.get(session.queue) is session:
            del self._sessions[session.queue]
        for entity_id, mapped in list(self._by_player.items()):
            if mapped is session:
                del self._by_player[entity_id]

    def _leave(
        self, session: Session, entity_id: str, new: State, old: State | None
    ) -> None:
        """A player left ``playing`` (or changed the item).

        While another player of the queue still plays, the session simply goes
        on (hand-over, no write, no read). The last one writes the final position.
        """
        self._by_player.pop(entity_id, None)
        others = [
            s.entity_id
            for s in self._playing_in_queue(session)
            if s.entity_id != entity_id
        ]
        if others:
            if session.owner == entity_id:
                session.owner = others[0]
            return
        final: int | None = None
        if session.ready and not session.blocked:
            if new.state != PLAYING:
                final = position_ms(new, dt_util.utcnow())
            if final is None and old is not None:
                final = position_ms(old, new.last_updated)
            if final is None:
                final = session.dropout.get(entity_id)  # known stop after a dropout
        asin = session.asin
        title = session.title
        last = session.last_written
        self._drop(session)
        if final is not None and asin is not None and final != last:
            self._queue_write(asin, title, final)
        # Players of the queue that already play another audiobook (a group
        # that switches the book player by player) start a session now.
        for state in self._players_of(session.queue, None, None):
            if state.entity_id != entity_id and state.entity_id not in self._by_player:
                self._begin(
                    state.entity_id,
                    session.queue,
                    state.attributes["media_content_id"],
                    adopt=False,
                )
                break

    # -- async work ------------------------------------------------------------

    async def _async_run_start(self, session: Session) -> None:
        resolved = await self._async_resolve(session.owner, session.uri)
        if resolved is _UNRESOLVED or resolved is _LOOKUP_FAILED:
            # Not known yet (Music Assistant busy): keep the session, with its
            # adoption mark, and try again at the next tick (after a failed
            # lookup: state events retry once per minute at most).
            if resolved is _LOOKUP_FAILED:
                session.resolve_after = dt_util.utcnow() + timedelta(
                    seconds=WRITE_INTERVAL_SECONDS
                )
            return
        if resolved is None:
            self._drop(session)  # no Audible mapping: stay inactive for this item
            return
        session.asin, session.title = resolved
        await self._async_read_step(session)

    async def _async_read_step(self, session: Session) -> None:
        """Read the Kindle position, seek if due; then writing may begin."""
        asin = session.asin
        if asin is None:
            return
        if not self._playing_in_queue(session):
            session.waiting = True  # read when a player of the queue plays
            return
        session.waiting = False
        # A final write of this book must land before the read (quick restart).
        await self._async_wait_write(asin)
        remote: int | None = None
        try:
            remote = await self._client.async_get_last_heard(asin)
        except KindleSyncAuthError:
            _LOGGER.debug("Kindle sync needs reauthentication; item not synced")
            self._drop(session)
            return
        except KindleSyncNotFoundError as err:
            session.not_found += 1
            if session.not_found < NOT_FOUND_LIMIT:
                _LOGGER.debug("Reading the Kindle position failed (%s); retry", err)
                return
            _LOGGER.debug("Repeated 404: the book has no Kindle position yet")
        except KindleSyncConnectionError as err:
            session.not_found = 0
            _LOGGER.debug("Reading the Kindle position failed (%s); retry", err)
            return
        if not self._playing_in_queue(session):
            session.waiting = True  # nobody plays any more: read again later
            return
        if remote is not None:
            await self._async_seek_if_due(session, asin, remote)
        session.ready = True

    async def _async_seek_if_due(
        self, session: Session, asin: str, remote: int
    ) -> None:
        sources = self._playing_in_queue(session)
        if not sources:
            return
        state = sources[0]
        local = position_ms(state, dt_util.utcnow())
        if local is None or abs(remote - local) <= SEEK_TOLERANCE_MS:
            return
        if session.adopt and remote == self._own.get(asin):
            return  # still our own last write: nobody else changed it
        try:
            await self._hass.services.async_call(
                "media_player",
                "media_seek",
                {"entity_id": state.entity_id, "seek_position": remote / 1000},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            # Writing now would overwrite the Kindle position.
            _LOGGER.warning("Seek to the Kindle position failed: %s", err)
            session.blocked = True
        else:
            self._record(session.asin, session.title, remote, DIRECTION_FROM_KINDLE)

    @callback
    def _on_tick(self, session: Session) -> None:
        if session.asin is None:
            self._kick(session)  # the item is not resolved yet
            return
        if self._client.auth_failed:
            return  # no Amazon request until reauthentication
        if not session.ready:
            # The start read has not worked yet: try again, write nothing.
            self._kick(session)
            return
        if session.blocked:
            return
        sources = self._playing_in_queue(session)
        if not sources:
            return
        pos = position_ms(sources[0], dt_util.utcnow())
        if pos is None or pos == session.last_written:
            return
        session.last_written = pos
        self._queue_write(session.asin, session.title, pos)

    # -- writing: one worker and one pending slot per ASIN ---------------------

    @callback
    def _queue_write(self, asin: str, title: str | None, pos: int) -> None:
        """Write ``pos``; a write that waits is replaced by the newest position."""
        slot = self._slots.setdefault(asin, WriteSlot())
        slot.pending = (title, pos)
        if not slot.running:
            slot.running = True
            task = self._entry.async_create_background_task(
                self._hass, self._async_write_worker(asin, slot), f"{DOMAIN}_write"
            )
            # HA starts tasks eagerly: the worker may be finished already.
            if not task.done():
                slot.task = task

    async def _async_wait_write(self, asin: str) -> None:
        """Wait until no write of this ASIN is running or pending."""
        while (slot := self._slots.get(asin)) is not None and slot.running:
            if slot.task is None:
                return
            await asyncio.wait([slot.task])

    async def _async_write_worker(self, asin: str, slot: WriteSlot) -> None:
        try:
            while slot.pending is not None:
                title, pos = slot.pending
                slot.pending = None
                try:
                    await self._client.async_set_last_heard(asin, pos)
                except KindleSyncAuthError:
                    _LOGGER.debug("Kindle sync needs reauthentication; not written")
                    continue
                except KindleSyncError as err:
                    if not self._write_failing:
                        _LOGGER.warning("Writing the Kindle position failed: %s", err)
                    self._write_failing = True
                    continue
                except Exception:  # noqa: BLE001 - an unexpected error must not kill the worker
                    if not self._write_failing:
                        _LOGGER.exception("Writing the Kindle position failed")
                    self._write_failing = True
                    continue
                self._write_failing = False
                self._own[asin] = pos
                self._record(asin, title, pos, DIRECTION_TO_KINDLE)
                try:
                    await self._store.async_save({"last_written": dict(self._own)})
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("Saving the last written position failed: %s", err)
        finally:
            slot.running = False
            slot.task = None

    @callback
    def _record(self, asin: str, title: str | None, pos: int, direction: str) -> None:
        self.last_sync = SyncRecord(dt_util.utcnow(), asin, title, pos, direction)
        async_dispatcher_send(self._hass, signal_name(self._entry.entry_id))
