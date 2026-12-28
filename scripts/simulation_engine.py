"""Pure day-by-day continuation of the synthetic game history (no BigQuery access).

`generate_synthetic_game_data.py` writes the initial history in one batch. This module
continues it one JST day at a time: it carries every player's state forward, so existing
events and payments are never rewritten. All output is synthetic.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import math
import random
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scripts import generate_synthetic_game_data as gen

GAMES_DIR = Path(__file__).resolve().parent.parent / "games"

CHURN_INFERENCE_DAYS = 10
FRUSTRATION_SHARE = 0.20
FAIL_DECAY = 0.78
# The batch generator only spans about 90 days, where slow growth goes unnoticed. A small extra
# hazard balances daily sign-ups so that DAU stays level when the history runs for months.
DAILY_NATURAL_CHURN_PROBABILITY = 0.005
DAILY_RETURN_PROBABILITY = 0.001
DUPLICATE_EVENT_RATE = 0.005
REFUND_RATE = 0.008
DIRTY_ACCOUNT_DAILY_PROBABILITY = 0.30

CYCLE_DAYS = 28
CYCLE_ANCHOR = datetime.date(2026, 11, 23)  # First day of a four-day limited gacha banner.
INCIDENT_OFFSET_RANGE = (14, 21)  # Keeps consecutive incidents 21-35 days apart.
INCIDENT_LENGTH_DAYS = 2

FRICTION_CATEGORIES = frozenset({"bug_report", "billing"})
UNRESOLVED_STATUSES = frozenset({"open", "in_progress"})
# status -> ((next_status, daily probability), ...); tickets only ever move forward.
TICKET_TRANSITIONS: dict[str, tuple[tuple[str, float], ...]] = {
    "open": (("in_progress", 0.30), ("resolved", 0.05)),
    "in_progress": (("resolved", 0.25),),
    "resolved": (("closed", 0.15),),
}

_GAME_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_STAGE_ID_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,31}$")
_SIMULATION_KEYS = frozenset({"enabled", "seed", "daily_new_users", "stages", "hard_stages"})


@dataclass(frozen=True)
class SimulationConfig:
    game_id: str
    enabled: bool = False
    seed: int = 0
    daily_new_users: float = 0.0
    stages: tuple[str, ...] = ()
    hard_stages: frozenset[str] = frozenset()


@dataclass
class Ticket:
    """A support ticket that can still change status."""

    ticket_id: str
    user_id: str
    category: str
    status: str


@dataclass
class DayResult:
    day: datetime.date
    tables: dict[str, list[dict[str, Any]]]
    ticket_updates: list[dict[str, str]]
    players: list[gen._PlayerState]
    active_tickets: list[Ticket]
    metrics: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------------------
# Configuration
# ------------------------------------------------------------------------------
def load_simulation_config(game_id: str, games_dir: Path = GAMES_DIR) -> SimulationConfig:
    """Load the opt-in `simulation` block; a game without one is never simulated."""
    if not _GAME_ID_PATTERN.fullmatch(game_id):
        raise ValueError(f"Invalid game_id: {game_id!r}")

    registry = yaml.safe_load((games_dir / "registry.yaml").read_text(encoding="utf-8")) or {}
    entry = next((g for g in registry.get("games", []) if g.get("game_id") == game_id), None)
    if entry is None:
        raise ValueError(f"game_id {game_id!r} is not in games/registry.yaml.")

    config_text = (games_dir / game_id / "config.yaml").read_text(encoding="utf-8")
    game_config = yaml.safe_load(config_text) or {}
    if game_config.get("game_id") != game_id:
        raise ValueError(f"games/{game_id}/config.yaml declares a different game_id.")

    block = game_config.get("simulation")
    if block is None:
        return SimulationConfig(game_id=game_id)
    if not isinstance(block, dict):
        raise ValueError("simulation must be a mapping.")
    unknown = sorted(set(block) - _SIMULATION_KEYS)
    if unknown:
        raise ValueError(f"Unknown simulation settings: {unknown}")
    if not isinstance(block.get("enabled"), bool):
        raise ValueError("simulation.enabled must be true or false.")
    if not block["enabled"]:
        return SimulationConfig(game_id=game_id)
    if entry.get("enabled") is not True:
        raise ValueError(f"game_id {game_id!r} is disabled in games/registry.yaml.")

    seed = block.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("simulation.seed must be an integer.")
    new_users = block.get("daily_new_users")
    if (
        isinstance(new_users, bool)
        or not isinstance(new_users, (int, float))
        or not 1 <= new_users <= 1000
    ):
        raise ValueError("simulation.daily_new_users must be between 1 and 1000.")
    stages = _stage_list(block.get("stages"), "stages")
    if len(stages) < 10:
        raise ValueError("simulation.stages needs at least 10 stages.")
    hard_stages = _stage_list(block.get("hard_stages"), "hard_stages")
    missing = sorted(set(hard_stages) - set(stages))
    if missing:
        raise ValueError(f"simulation.hard_stages not listed in stages: {missing}")

    return SimulationConfig(
        game_id=game_id,
        enabled=True,
        seed=seed,
        daily_new_users=float(new_users),
        stages=stages,
        hard_stages=frozenset(hard_stages),
    )


def _stage_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"simulation.{name} must be a non-empty list.")
    if not all(isinstance(item, str) and _STAGE_ID_PATTERN.fullmatch(item) for item in value):
        raise ValueError(f"simulation.{name} must contain identifiers such as STG_01.")
    if len(set(value)) != len(value):
        raise ValueError(f"simulation.{name} contains duplicates.")
    return tuple(value)


# ------------------------------------------------------------------------------
# Deterministic randomness and calendar
# ------------------------------------------------------------------------------
def _rng(config: SimulationConfig, *parts: object) -> random.Random:
    key = "|".join(str(p) for p in (config.game_id, config.seed, *parts))
    return random.Random(int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big"))


def calendar_multipliers(day: datetime.date) -> tuple[float, float, bool]:
    """Return (activity, revenue, is_gacha_day), with one gacha banner per 28-day cycle."""
    offset = (day - CYCLE_ANCHOR).days % CYCLE_DAYS
    return gen._day_multipliers(offset, day, [0])


def is_incident_day(config: SimulationConfig, day: datetime.date) -> bool:
    """Return whether a stage outage affects `day` (one two-day outage per cycle)."""
    cycle, offset = divmod((day - CYCLE_ANCHOR).days, CYCLE_DAYS)
    start = _rng(config, "incident", cycle).randint(*INCIDENT_OFFSET_RANGE)
    return start <= offset < start + INCIDENT_LENGTH_DAYS


def _poisson(rng: random.Random, mean: float) -> int:
    """Sample a Poisson count, summing small chunks so exp() cannot underflow."""
    total = 0
    while mean > 0:
        chunk = min(mean, 30.0)
        mean -= chunk
        threshold, product = math.exp(-chunk), rng.random()
        while product > threshold:
            total += 1
            product *= rng.random()
    return total


# ------------------------------------------------------------------------------
# First run: infer player state from existing raw rows
# ------------------------------------------------------------------------------
def infer_player_states(
    users: Iterable[Mapping[str, Any]],
    events: Iterable[Mapping[str, Any]],
    payments: Iterable[Mapping[str, Any]],
    open_tickets: Iterable[Ticket],
    config: SimulationConfig,
    as_of_date: datetime.date,
) -> list[gen._PlayerState]:
    """Rebuild player state from raw rows; timestamps must be timezone-aware datetimes."""
    players: dict[str, gen._PlayerState] = {}
    for row in users:
        created_at_jst = row["created_at_utc"].astimezone(gen.JST)
        user_id = row["user_id"]
        players[user_id] = gen._PlayerState(
            user_id=user_id,
            username="",
            platform=row["platform"],
            country=row["country"],
            is_test_account=bool(row["is_test_account"]),
            segment="F2P",
            created_at_jst=created_at_jst,
            reg_day_idx=created_at_jst.toordinal(),
            frustration_prone=_rng(config, "frustration", user_id).random() < FRUSTRATION_SHARE,
            current_stage_idx=0,
        )

    last_login: dict[str, datetime.date] = {}
    stage_index = {stage: i for i, stage in enumerate(gen.STAGE_IDS)}
    stage_index.update({stage: i for i, stage in enumerate(config.stages)})
    last_stage_idx = len(config.stages) - 1
    for row in events:
        player = players.get(row["user_id"])
        if player is None:
            continue
        event_date = row["event_timestamp_utc"].astimezone(gen.JST).date()
        if row["event_type"] == "login":
            previous = last_login.get(player.user_id, event_date)
            last_login[player.user_id] = max(previous, event_date)
        elif row["stage_id"] in stage_index:
            reached = min(stage_index[row["stage_id"]], last_stage_idx)
            player.current_stage_idx = max(player.current_stage_idx, reached)
            weight = FAIL_DECAY ** (as_of_date - event_date).days
            player.recent_stage_fails += weight * (
                1.0 if row["event_type"] == "stage_fail" else -0.4
            )

    for row in payments:
        player = players.get(row["user_id"])
        amount = float(row["amount"])
        if player is not None and amount > 0:
            player.ltv_jpy += amount * 150.0 if row["currency"] == "USD" else amount

    for ticket in open_tickets:
        player = players.get(ticket.user_id)
        if player is not None and _is_unresolved_friction(ticket):
            player.unresolved_friction_tickets += 1

    for player in players.values():
        last_seen = last_login.get(player.user_id, player.created_at_jst.date())
        player.consecutive_missed_days = max(0, (as_of_date - last_seen).days)
        player.last_active_day_idx = last_seen.toordinal()
        player.is_churned = player.consecutive_missed_days >= CHURN_INFERENCE_DAYS
        player.recent_stage_fails = max(0.0, player.recent_stage_fails)

    _assign_segments_by_spend([p for p in players.values() if _is_regular_player(p)])
    return sorted(players.values(), key=lambda p: p.user_id)


def _assign_segments_by_spend(players: list[gen._PlayerState]) -> None:
    ranked = sorted(players, key=lambda p: (-p.ltv_jpy, p.user_id))
    whale, dolphin, minnow, _ = gen.SEGMENT_WEIGHTS
    n = len(ranked)
    for rank, player in enumerate(ranked):
        if player.ltv_jpy <= 0:
            player.segment = "F2P"
        elif rank < n * whale:
            player.segment = "Whale"
        elif rank < n * (whale + dolphin):
            player.segment = "Dolphin"
        elif rank < n * (whale + dolphin + minnow):
            player.segment = "Minnow"


def _is_regular_player(player: gen._PlayerState) -> bool:
    return not player.is_test_account and player.platform in gen.VALID_PLATFORMS


def _is_unresolved_friction(ticket: Ticket) -> bool:
    return ticket.category in FRICTION_CATEGORIES and ticket.status in UNRESOLVED_STATUSES


# ------------------------------------------------------------------------------
# One simulated day
# ------------------------------------------------------------------------------
def simulate_day(
    config: SimulationConfig,
    day: datetime.date,
    players: Sequence[gen._PlayerState],
    active_tickets: Sequence[Ticket],
) -> DayResult:
    """Simulate one JST day. Inputs are not modified; equal inputs give equal output."""
    if not config.enabled:
        raise ValueError(f"Simulation is not enabled for {config.game_id!r}.")

    rng = _rng(config, "day", day.isoformat())
    day_idx = day.toordinal()
    players = [copy.copy(p) for p in players]
    tickets = [copy.copy(t) for t in active_tickets]
    by_id = {p.user_id: p for p in players}
    id_prefix = day.strftime("%Y%m%d")

    raw_events: list[dict[str, Any]] = []
    raw_payments: list[dict[str, Any]] = []
    raw_tickets: list[dict[str, Any]] = []

    ticket_updates = _advance_tickets(rng, tickets, by_id)

    def emit_event(
        user_id: str,
        event_type: str,
        stage_id: str | None,
        duration_sec: int,
        ts_jst: datetime.datetime,
    ) -> None:
        raw_events.append(
            {
                "event_id": f"E{id_prefix}-{len(raw_events) + 1:06d}",
                "user_id": user_id,
                "event_type": event_type,
                "stage_id": stage_id,
                "duration_sec": duration_sec,
                "event_timestamp_utc": gen._format_utc_iso(ts_jst),
            }
        )

    def emit_payment(
        player: gen._PlayerState,
        item_name: str,
        amount: str,
        currency: str,
        ts_jst: datetime.datetime,
    ) -> None:
        raw_payments.append(
            {
                "payment_id": f"P{id_prefix}-{len(raw_payments) + 1:06d}",
                "user_id": player.user_id,
                "item_name": item_name,
                "amount": amount,
                "currency": currency,
                "paid_at_utc": gen._format_utc_iso(ts_jst),
            }
        )
        value = float(amount)
        if value > 0:
            player.ltv_jpy += value * 150.0 if currency == "USD" else value

    def emit_ticket(
        user_id: str, category: str, status: str, message: str, ts_jst: datetime.datetime
    ) -> None:
        ticket_id = f"T{id_prefix}-{len(raw_tickets) + 1:06d}"
        raw_tickets.append(
            {
                "ticket_id": ticket_id,
                "user_id": user_id,
                "category": category,
                "status": status,
                "message": message,
                "created_at_utc": gen._format_utc_iso(ts_jst),
            }
        )
        if status != "closed":
            tickets.append(Ticket(ticket_id, user_id, category, status))

    new_players, raw_users = _register_players(rng, config, day, players)
    players.extend(new_players)

    activity_mult, revenue_mult, is_gacha_day = calendar_multipliers(day)
    regular = [p for p in players if _is_regular_player(p)]
    for player in regular:
        if player.is_churned:
            if rng.random() >= DAILY_RETURN_PROBABILITY:
                continue
            player.is_churned = False
            player.consecutive_missed_days = 0
            player.recent_stage_fails = 0.0
        gen.simulate_player_day(
            rng,
            player,
            day_idx=day_idx,
            day_date=day,
            days_before_end=0,
            activity_mult=activity_mult,
            revenue_mult=revenue_mult,
            is_gacha_day=is_gacha_day,
            emit_event=emit_event,
            emit_payment=emit_payment,
            emit_ticket=emit_ticket,
            stage_ids=config.stages,
            hard_stages=config.hard_stages,
        )
        if player.reg_day_idx < day_idx and rng.random() < DAILY_NATURAL_CHURN_PROBABILITY:
            player.is_churned = True

    incident_stage: str | None = None
    if is_incident_day(config, day):
        incident_stage = _emit_incident(rng, config, day, regular, emit_event, emit_ticket)

    _emit_dirty_telemetry(rng, config, day, players, emit_event)
    _append_refunds(rng, day, raw_payments, by_id, emit_payment)
    n_duplicates = max(1, round(len(raw_events) * DUPLICATE_EVENT_RATE)) if raw_events else 0
    unique_events = len(raw_events)
    raw_events.extend(dict(row) for row in rng.sample(raw_events, n_duplicates))

    regular_ids = {p.user_id for p in regular}
    return DayResult(
        day=day,
        tables={
            "raw_users": raw_users,
            "raw_events": raw_events,
            "raw_payments": raw_payments,
            "raw_cs_tickets": raw_tickets,
        },
        ticket_updates=ticket_updates,
        players=players,
        active_tickets=[t for t in tickets if t.status != "closed"],
        metrics={
            "dau": len({e["user_id"] for e in raw_events if e["user_id"] in regular_ids}),
            "new_users": len(raw_users),
            "events": unique_events,
            "payments": len(raw_payments),
            "gross_revenue_jpy": round(
                sum(
                    float(p["amount"]) * (150.0 if p["currency"] == "USD" else 1.0)
                    for p in raw_payments
                    if float(p["amount"]) > 0
                )
            ),
            "tickets": len(raw_tickets),
            "is_gacha_day": is_gacha_day,
            "incident_stage": incident_stage,
        },
    )


def _advance_tickets(
    rng: random.Random, tickets: list[Ticket], by_id: Mapping[str, gen._PlayerState]
) -> list[dict[str, str]]:
    updates: list[dict[str, str]] = []
    for ticket in tickets:
        was_unresolved = _is_unresolved_friction(ticket)
        draw = rng.random()
        for next_status, probability in TICKET_TRANSITIONS.get(ticket.status, ()):
            if draw < probability:
                ticket.status = next_status
                updates.append({"ticket_id": ticket.ticket_id, "status": next_status})
                break
            draw -= probability
        player = by_id.get(ticket.user_id)
        if player is not None and was_unresolved and not _is_unresolved_friction(ticket):
            player.unresolved_friction_tickets = max(0, player.unresolved_friction_tickets - 1)
    return updates


def _register_players(
    rng: random.Random,
    config: SimulationConfig,
    day: datetime.date,
    players: Sequence[gen._PlayerState],
) -> tuple[list[gen._PlayerState], list[dict[str, Any]]]:
    last_number = max((int(p.user_id[1:]) for p in players), default=0)
    new_players: list[gen._PlayerState] = []
    rows: list[dict[str, Any]] = []
    for offset in range(1, max(1, _poisson(rng, config.daily_new_users)) + 1):
        number = last_number + offset
        kind = rng.random()
        is_test = kind < 0.008
        platform = rng.choices(gen.VALID_PLATFORMS, weights=gen.PLATFORM_WEIGHTS, k=1)[0]
        country = rng.choices(gen.COUNTRIES, weights=gen.COUNTRY_WEIGHTS, k=1)[0]
        segment = rng.choices(gen.SEGMENTS, weights=gen.SEGMENT_WEIGHTS, k=1)[0]
        name = f"{rng.choice(gen.USERNAME_PREFIXES)}_{rng.choice(gen.USERNAME_SUFFIXES)}"
        if is_test:
            name, segment = "QA_Tester", "F2P"
        elif kind < 0.015:
            name, platform, segment = "SwitchGuest", "Switch", "F2P"
        created_at_jst = gen._random_jst_dt(rng, day, min_seconds=300, max_seconds=43200)
        player = gen._PlayerState(
            user_id=f"U{number:05d}",
            username="",
            platform=platform,
            country=country,
            is_test_account=is_test,
            segment=segment,
            created_at_jst=created_at_jst,
            reg_day_idx=day.toordinal(),
            frustration_prone=rng.random() < FRUSTRATION_SHARE,
            current_stage_idx=0,
        )
        new_players.append(player)
        rows.append(
            {
                "user_id": player.user_id,
                "username": f"{name}_{number:04d}",
                "platform": platform,
                "country": country,
                "is_test_account": is_test,
                "created_at_utc": gen._format_utc_iso(created_at_jst),
            }
        )
    return new_players, rows


def _emit_incident(
    rng: random.Random,
    config: SimulationConfig,
    day: datetime.date,
    regular: Sequence[gen._PlayerState],
    emit_event: Any,
    emit_ticket: Any,
) -> str:
    """Make one hard stage crash for a group of active, mostly paying players."""
    cycle = (day - CYCLE_ANCHOR).days // CYCLE_DAYS
    stage = _rng(config, "incident_stage", cycle).choice(sorted(config.hard_stages))
    candidates = sorted(
        (p for p in regular if not p.is_churned and p.reg_day_idx < day.toordinal()),
        key=lambda p: (-p.ltv_jpy, p.user_id),
    )
    n_affected = max(3, min(15, len(regular) // 100))
    pool = candidates[: n_affected * 3]
    for player in rng.sample(pool, min(n_affected, len(pool))):
        start = gen._random_jst_dt(rng, day, min_seconds=43500, max_seconds=79200)
        emit_event(player.user_id, "login", None, 0, start)
        fails = rng.randint(2, 4)
        for step in range(fails):
            failed_at = start + datetime.timedelta(minutes=4 + step * 5)
            emit_event(player.user_id, "stage_fail", stage, rng.randint(110, 240), failed_at)
        message = rng.choice(gen.STG12_INCIDENT_MESSAGES).replace("STG_12", stage)
        reported_at = start + datetime.timedelta(minutes=8 + fails * 5)
        emit_ticket(player.user_id, "bug_report", "open", message, reported_at)
        player.recent_stage_fails += fails
        player.unresolved_friction_tickets += 1
        player.consecutive_missed_days = 0
        player.last_active_day_idx = day.toordinal()
    return stage


def _emit_dirty_telemetry(
    rng: random.Random,
    config: SimulationConfig,
    day: datetime.date,
    players: Sequence[gen._PlayerState],
    emit_event: Any,
) -> None:
    """Occasionally emit QA/Switch rows so the staging filters stay exercised."""
    dirty = [p for p in players if not _is_regular_player(p) and p.reg_day_idx < day.toordinal()]
    if not dirty or rng.random() >= DIRTY_ACCOUNT_DAILY_PROBABILITY:
        return
    player = rng.choice(dirty)
    start = gen._random_jst_dt(rng, day, min_seconds=300, max_seconds=84000)
    stage = "STG_99" if player.is_test_account else config.stages[0]
    emit_event(player.user_id, "login", None, 0, start)
    cleared_at = start + datetime.timedelta(minutes=5)
    emit_event(player.user_id, "stage_clear", stage, rng.randint(30, 120), cleared_at)


def _append_refunds(
    rng: random.Random,
    day: datetime.date,
    raw_payments: list[dict[str, Any]],
    by_id: Mapping[str, gen._PlayerState],
    emit_payment: Any,
) -> None:
    """Emit a few same-day negative-amount refunds, which staging filters out."""
    cap = datetime.datetime(day.year, day.month, day.day, 23, 58, tzinfo=gen.JST)
    for row in list(raw_payments):
        if rng.random() >= REFUND_RATE or row["user_id"] not in by_id:
            continue
        paid_at = datetime.datetime.fromisoformat(row["paid_at_utc"].replace("Z", "+00:00"))
        refunded_at = paid_at + datetime.timedelta(minutes=rng.randint(15, 180))
        emit_payment(
            by_id[row["user_id"]],
            row["item_name"],
            f"-{row['amount']}",
            row["currency"],
            min(refunded_at, cap),
        )
