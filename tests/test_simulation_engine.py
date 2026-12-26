"""Offline tests for the daily synthetic data engine (scripts/simulation_engine.py)."""

from __future__ import annotations

import copy
import datetime
import statistics
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import generate_synthetic_game_data as gen
from scripts import simulation_engine as engine

CONFIG = engine.SimulationConfig(
    game_id="chrono_quest",
    enabled=True,
    seed=42,
    daily_new_users=9.0,
    stages=gen.STAGE_IDS,
    hard_stages=frozenset(gen.HARD_STAGES),
)
STATUS_ORDER = ["open", "in_progress", "resolved", "closed"]


def _parse_utc(value: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _bootstrap(
    config: engine.SimulationConfig, days: int, users: int, end_date: str
) -> tuple[list[Any], list[engine.Ticket], float]:
    """Infer state from a generated history and return its trailing 28-day average DAU."""
    tables = gen.generate_synthetic_game_data(days=days, users=users, seed=42, end_date=end_date)[
        "tables"
    ]
    as_of = datetime.date.fromisoformat(end_date)
    tickets = [
        engine.Ticket(t["ticket_id"], t["user_id"], t["category"], t["status"])
        for t in tables["raw_cs_tickets"]
        if t["status"] != "closed"
    ]
    events = [
        {**e, "event_timestamp_utc": _parse_utc(e["event_timestamp_utc"])}
        for e in tables["raw_events"]
    ]
    players = engine.infer_player_states(
        users=[
            {**u, "created_at_utc": _parse_utc(u["created_at_utc"])} for u in tables["raw_users"]
        ],
        events=events,
        payments=tables["raw_payments"],
        open_tickets=tickets,
        config=config,
        as_of_date=as_of,
    )
    regular = {p.user_id for p in players if engine._is_regular_player(p)}
    active: dict[datetime.date, set[str]] = {}
    for event in events:
        if event["user_id"] in regular:
            day = event["event_timestamp_utc"].astimezone(gen.JST).date()
            active.setdefault(day, set()).add(event["user_id"])
    baseline = statistics.mean(len(active[day]) for day in sorted(active)[-28:])
    return players, tickets, baseline


@pytest.fixture(scope="module")
def small_world() -> tuple[list[Any], list[engine.Ticket]]:
    players, tickets, _ = _bootstrap(CONFIG, days=45, users=300, end_date="2026-12-04")
    return players, tickets


def _write_game(tmp_path: Path, block: Any, *, registered: bool = True, **registry: Any) -> Path:
    games = tmp_path / "games"
    (games / "demo_game").mkdir(parents=True)
    entry = {"game_id": "demo_game", "enabled": True, **registry}
    (games / "registry.yaml").write_text(
        yaml.safe_dump({"games": [entry] if registered else []}), encoding="utf-8"
    )
    config: dict[str, Any] = {"game_id": "demo_game"}
    if block is not None:
        config["simulation"] = block
    (games / "demo_game" / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return games


def _block(**overrides: Any) -> dict[str, Any]:
    return {
        "enabled": True,
        "seed": 1,
        "daily_new_users": 5,
        "stages": [f"STAGE_{i:02d}" for i in range(1, 13)],
        "hard_stages": ["STAGE_08"],
        **overrides,
    }


# ------------------------------------------------------------------------------
# Configuration
# ------------------------------------------------------------------------------
def test_simulation_is_off_unless_explicitly_enabled(tmp_path: Path) -> None:
    assert not engine.load_simulation_config("demo_game", _write_game(tmp_path, None)).enabled
    off = _write_game(tmp_path / "off", {"enabled": False})
    assert not engine.load_simulation_config("demo_game", off).enabled
    with pytest.raises(ValueError, match="not enabled"):
        engine.simulate_day(
            engine.SimulationConfig("demo_game"), datetime.date(2026, 12, 5), [], []
        )


def test_valid_config_is_loaded(tmp_path: Path) -> None:
    config = engine.load_simulation_config("demo_game", _write_game(tmp_path, _block()))
    assert config.enabled and config.daily_new_users == 5.0
    assert config.hard_stages == frozenset({"STAGE_08"})


@pytest.mark.parametrize(
    "block",
    [
        "yes",
        _block(enabled="true"),
        _block(seed="42"),
        _block(daily_new_users=0),
        _block(daily_new_users=True),
        _block(stages=["STAGE_01"] * 12),
        _block(stages=["STAGE_08", "STAGE_09"]),
        _block(stages=["bad stage'"] * 12),
        _block(hard_stages=["BOSS_99"]),
        _block(hard_stages=[]),
        _block(typo_setting=1),
    ],
)
def test_invalid_config_is_rejected(tmp_path: Path, block: Any) -> None:
    with pytest.raises(ValueError):
        engine.load_simulation_config("demo_game", _write_game(tmp_path, block))


def test_unregistered_disabled_or_unsafe_games_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="registry"):
        engine.load_simulation_config(
            "demo_game", _write_game(tmp_path / "a", _block(), registered=False)
        )
    with pytest.raises(ValueError, match="disabled"):
        engine.load_simulation_config(
            "demo_game", _write_game(tmp_path / "b", _block(), enabled=False)
        )
    with pytest.raises(ValueError, match="Invalid game_id"):
        engine.load_simulation_config("../demo_game", tmp_path)


# ------------------------------------------------------------------------------
# State inference
# ------------------------------------------------------------------------------
def test_infer_player_states_from_raw_rows() -> None:
    as_of = datetime.date(2026, 12, 4)

    def at(day: int, hour: int = 3) -> datetime.datetime:
        return datetime.datetime(2026, 12, day, hour, tzinfo=datetime.UTC)

    def user(user_id: str, **extra: Any) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "platform": "iOS",
            "country": "JP",
            "is_test_account": False,
            "created_at_utc": datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC),
            **extra,
        }

    def event(user_id: str, kind: str, stage: str | None, ts: datetime.datetime) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "event_type": kind,
            "stage_id": stage,
            "event_timestamp_utc": ts,
        }

    states = {
        p.user_id: p
        for p in engine.infer_player_states(
            users=[user("U00001"), user("U00002"), user("U00003", is_test_account=True)],
            events=[
                # 15:30 UTC on the 3rd is already the 4th in JST.
                event("U00001", "login", None, at(3, 15) + datetime.timedelta(minutes=30)),
                event("U00001", "stage_clear", "STG_05", at(3)),
                event("U00001", "stage_fail", "STG_08", at(4)),
                event("U00003", "stage_clear", "STG_99", at(4)),
                event("U99999", "login", None, at(4)),
            ],
            payments=[
                {"user_id": "U00001", "amount": "10", "currency": "USD"},
                {"user_id": "U00001", "amount": "-10", "currency": "USD"},
            ],
            open_tickets=[
                engine.Ticket("T1", "U00001", "bug_report", "open"),
                engine.Ticket("T2", "U00001", "account", "open"),
                engine.Ticket("T3", "U00001", "billing", "resolved"),
            ],
            config=CONFIG,
            as_of_date=as_of,
        )
    }
    assert set(states) == {"U00001", "U00002", "U00003"}
    paying = states["U00001"]
    assert paying.consecutive_missed_days == 0 and not paying.is_churned
    assert paying.current_stage_idx == gen.STAGE_IDS.index("STG_08")
    assert paying.recent_stage_fails == pytest.approx(1.0 - 0.4 * engine.FAIL_DECAY)
    assert paying.ltv_jpy == pytest.approx(1500.0)
    assert paying.segment == "Whale"
    assert paying.unresolved_friction_tickets == 1
    assert states["U00002"].is_churned and states["U00002"].segment == "F2P"
    assert states["U00003"].current_stage_idx == 0


# ------------------------------------------------------------------------------
# One day
# ------------------------------------------------------------------------------
def test_simulate_day_is_deterministic_and_leaves_inputs_untouched(small_world: Any) -> None:
    players, tickets = small_world
    before = copy.deepcopy((players, tickets))
    day = datetime.date(2026, 12, 5)
    first = engine.simulate_day(CONFIG, day, players, tickets)
    second = engine.simulate_day(CONFIG, day, players, tickets)
    assert first == second
    assert (players, tickets) == before
    other_game = engine.SimulationConfig(**{**CONFIG.__dict__, "game_id": "other_game"})
    assert engine.simulate_day(other_game, day, players, tickets).tables != first.tables


def test_forty_days_of_rows_are_consistent(small_world: Any) -> None:
    players, tickets = small_world
    known_users = {p.user_id: p.created_at_jst for p in players}
    status = {t.ticket_id: t.status for t in tickets}
    ids: dict[str, set[str]] = {"raw_events": set(), "raw_payments": set(), "raw_cs_tickets": set()}
    duplicates = refunds = incidents = 0

    for offset in range(1, 41):
        day = datetime.date(2026, 12, 4) + datetime.timedelta(days=offset)
        result = engine.simulate_day(CONFIG, day, players, tickets)
        players, tickets = result.players, result.active_tickets
        for name, rows in result.tables.items():
            expected = [f.name for f in gen.TABLE_SCHEMAS[name]]
            assert all(list(row) == expected for row in rows)

        assert result.tables["raw_users"], "Source freshness needs at least one sign-up per day."
        for row in result.tables["raw_users"]:
            assert row["user_id"] not in known_users
            known_users[row["user_id"]] = _parse_utc(row["created_at_utc"])
        for name, key, ts in (
            ("raw_events", "event_id", "event_timestamp_utc"),
            ("raw_payments", "payment_id", "paid_at_utc"),
            ("raw_cs_tickets", "ticket_id", "created_at_utc"),
        ):
            day_ids: set[str] = set()
            for row in result.tables[name]:
                happened_at = _parse_utc(row[ts])
                assert happened_at.astimezone(gen.JST).date() == day
                assert happened_at >= known_users[row["user_id"]]
                if row[key] in day_ids:
                    assert name == "raw_events", f"Duplicate {key}"
                    duplicates += 1
                day_ids.add(row[key])
            assert not day_ids & ids[name], "IDs must never repeat across days."
            ids[name] |= day_ids

        refunds += sum(float(p["amount"]) < 0 for p in result.tables["raw_payments"])
        incidents += result.metrics["incident_stage"] is not None
        for update in result.ticket_updates:
            old = status[update["ticket_id"]]
            assert STATUS_ORDER.index(update["status"]) > STATUS_ORDER.index(old)
            status[update["ticket_id"]] = update["status"]
        status.update({t["ticket_id"]: t["status"] for t in result.tables["raw_cs_tickets"]})
        assert {t.ticket_id for t in tickets} == {k for k, v in status.items() if v != "closed"}
        assert all(p.unresolved_friction_tickets >= 0 for p in players)

    assert duplicates and refunds and incidents >= 2


def test_new_events_use_only_the_configured_stages(small_world: Any) -> None:
    stages = tuple(f"RAID_{i:02d}" for i in range(1, 13))
    config = engine.SimulationConfig("other_game", True, 7, 5.0, stages, frozenset({"RAID_08"}))
    players = [copy.copy(p) for p in small_world[0]]
    for player in players:
        player.current_stage_idx = min(player.current_stage_idx, len(stages) - 1)
    result = engine.simulate_day(config, datetime.date(2026, 12, 5), players, [])
    seen = {e["stage_id"] for e in result.tables["raw_events"] if e["stage_id"]}
    assert seen and seen <= {*stages, "STG_99"}


def test_calendar_has_one_banner_and_one_incident_per_cycle() -> None:
    start = engine.CYCLE_ANCHOR
    days = [start + datetime.timedelta(days=i) for i in range(engine.CYCLE_DAYS * 12)]
    assert sum(engine.calendar_multipliers(d)[2] for d in days) == 4 * 12
    incident_days = [d for d in days if engine.is_incident_day(CONFIG, d)]
    assert len(incident_days) == 2 * 12
    gaps = [(b - a).days for a, b in zip(incident_days[::2], incident_days[2::2], strict=False)]
    assert all(21 <= gap <= 35 for gap in gaps)


@pytest.mark.parametrize(
    ("game_id", "new_users", "days", "users", "end_date"),
    [
        ("chrono_quest", 9.0, 90, 1500, "2026-12-04"),
        ("aether_chronicle", 5.0, 45, 500, "2026-12-14"),
    ],
)
def test_dau_stays_near_the_baseline_for_120_days(
    game_id: str, new_users: float, days: int, users: int, end_date: str
) -> None:
    config = engine.SimulationConfig(
        game_id, True, 42, new_users, gen.STAGE_IDS, frozenset(gen.HARD_STAGES)
    )
    players, tickets, baseline = _bootstrap(config, days, users, end_date)
    day = datetime.date.fromisoformat(end_date)
    dau: list[int] = []
    for _ in range(120):
        day += datetime.timedelta(days=1)
        result = engine.simulate_day(config, day, players, tickets)
        players, tickets = result.players, result.active_tickets
        dau.append(result.metrics["dau"])
    for start in range(0, 120 - 28 + 1):
        average = statistics.mean(dau[start : start + 28])
        assert 0.75 * baseline <= average <= 1.25 * baseline


@pytest.mark.parametrize("game_id", ["chrono_quest", "aether_chronicle"])
def test_committed_game_configs_simulate_their_focus_stages(game_id: str) -> None:
    config = engine.load_simulation_config(game_id)
    game_config = yaml.safe_load(
        (engine.GAMES_DIR / game_id / "config.yaml").read_text(encoding="utf-8")
    )
    assert config.enabled
    assert config.hard_stages == frozenset(game_config["focus_stages"])
