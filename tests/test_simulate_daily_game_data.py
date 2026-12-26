"""Offline tests for the BigQuery side of the daily simulator."""

from __future__ import annotations

import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound

from scripts import generate_synthetic_game_data as gen
from scripts import simulate_daily_game_data as sim
from scripts import simulation_engine as engine

PROJECT = "test-gcp-project"
LAST_DAY = datetime.date(2026, 12, 4)
CONFIG = engine.SimulationConfig(
    "chrono_quest", True, 42, 9.0, gen.STAGE_IDS, frozenset(gen.HARD_STAGES)
)


def _player(number: int) -> gen._PlayerState:
    created = datetime.datetime(2026, 11, 1, 12, tzinfo=gen.JST)
    return gen._PlayerState(
        user_id=f"U{number:05d}",
        username="",
        platform="iOS",
        country="JP",
        is_test_account=False,
        segment="Dolphin",
        created_at_jst=created,
        reg_day_idx=created.toordinal(),
        frustration_prone=False,
        current_stage_idx=3,
        last_active_day_idx=LAST_DAY.toordinal(),
    )


class FakeStore:
    """In-memory stand-in for GameDataStore."""

    def __init__(
        self,
        last_event: datetime.date | None = LAST_DAY,
        last_simulated: datetime.date | None = None,
        fail_on: datetime.date | None = None,
    ) -> None:
        self.last_event = last_event
        self.last_simulated = last_simulated
        self.fail_on = fail_on
        self.committed: list[tuple[datetime.date, datetime.date]] = []
        self.calls: list[str] = []
        self.bytes_processed = 0

    def last_event_date(self) -> datetime.date | None:
        return self.last_event

    def last_simulated_date(self) -> datetime.date | None:
        return self.last_simulated

    def load_active_tickets(self) -> list[engine.Ticket]:
        return []

    def infer_state(self, *_: Any) -> list[gen._PlayerState]:
        self.calls.append("infer_state")
        return [_player(i) for i in range(1, 31)]

    def load_state(self, expected_date: datetime.date) -> list[gen._PlayerState]:
        self.calls.append(f"load_state:{expected_date}")
        return [_player(i) for i in range(1, 31)]

    def ensure_simulation_tables(self) -> None:
        self.calls.append("ensure_tables")

    def commit_day(self, result: engine.DayResult, previous_date: datetime.date) -> None:
        if result.day == self.fail_on:
            raise RuntimeError("commit failed")
        self.committed.append((previous_date, result.day))


def _days(start: int, stop: int) -> list[datetime.date]:
    return [datetime.date(2026, 12, d) for d in range(start, stop + 1)]


def test_first_run_backfills_every_missing_day_in_order() -> None:
    store = FakeStore()
    results = sim.run_daily_simulation(store, CONFIG, datetime.date(2026, 12, 8))
    assert [r.day for r in results] == _days(5, 8)
    assert store.committed == list(zip(_days(4, 7), _days(5, 8), strict=True))
    assert store.calls == ["infer_state", "ensure_tables"]


def test_later_runs_continue_from_saved_state() -> None:
    store = FakeStore(last_simulated=LAST_DAY)
    sim.run_daily_simulation(store, CONFIG, datetime.date(2026, 12, 5))
    assert store.calls == [f"load_state:{LAST_DAY}", "ensure_tables"]
    assert [day for _, day in store.committed] == _days(5, 5)


@pytest.mark.parametrize("through", [LAST_DAY, datetime.date(2026, 12, 1)])
def test_up_to_date_data_is_a_no_op(through: datetime.date) -> None:
    store = FakeStore(last_simulated=LAST_DAY)
    assert sim.run_daily_simulation(store, CONFIG, through) == []
    assert not store.committed and not store.calls


def test_dry_run_never_writes() -> None:
    store = FakeStore()
    assert len(sim.run_daily_simulation(store, CONFIG, datetime.date(2026, 12, 6), dry_run=True))
    assert not store.committed and "ensure_tables" not in store.calls


@pytest.mark.parametrize(
    ("store", "message"),
    [
        (FakeStore(last_event=None), "empty"),
        (FakeStore(last_simulated=datetime.date(2026, 12, 3)), "raw_events ends on"),
        (FakeStore(last_simulated=datetime.date(2026, 12, 9)), "raw_events ends on"),
        (FakeStore(last_event=datetime.date(2026, 10, 1)), "more than --max-days"),
    ],
)
def test_unsafe_starting_points_write_nothing(store: FakeStore, message: str) -> None:
    with pytest.raises(sim.SimulationError, match=message):
        sim.run_daily_simulation(store, CONFIG, datetime.date(2026, 12, 8))
    assert not store.committed and not store.calls


def test_a_failed_commit_stops_the_run() -> None:
    store = FakeStore(fail_on=datetime.date(2026, 12, 6))
    with pytest.raises(RuntimeError, match="commit failed"):
        sim.run_daily_simulation(store, CONFIG, datetime.date(2026, 12, 8))
    assert [day for _, day in store.committed] == _days(5, 5)


def test_state_survives_a_round_trip() -> None:
    player = _player(1)
    player.recent_stage_fails, player.ltv_jpy = 1.25, 4900.0
    row = sim._player_to_row(player, LAST_DAY)
    assert list(row) == [f.name for f in sim.STATE_SCHEMA]
    row["created_at_utc"] = datetime.datetime.fromisoformat(
        row["created_at_utc"].replace("Z", "+00:00")
    )
    row["last_active_date_jst"] = datetime.date.fromisoformat(row["last_active_date_jst"])
    assert sim._player_from_row(row) == player


def test_commit_sql_is_transactional_and_only_updates_ticket_status() -> None:
    present = {*gen.TABLE_ORDER, "ticket_updates", sim.STATE_TABLE}
    sql = sim.build_commit_sql("p.raw", "p.raw.sim_stage_x", present)
    begin, guard = sql.index("begin transaction;"), sql.index("raise using message = 'Simulation")
    commit, rollback = sql.index("commit transaction;"), sql.index("rollback transaction;")
    writes = [sql.index(f"insert into `p.raw.{name}`") for name in gen.TABLE_ORDER]
    assert begin < guard < min(writes) < max(writes) < commit < rollback
    assert sql.count("update ") == 1 and "set status = u.status" in sql
    assert sql.count("delete from") == 1 and f"delete from `p.raw.{sim.STATE_TABLE}`" in sql

    without_payments = sim.build_commit_sql("p.raw", "s", present - {"raw_payments"})
    assert "raw_payments" not in without_payments


def _day_result() -> engine.DayResult:
    return engine.simulate_day(
        CONFIG, datetime.date(2026, 12, 5), [_player(i) for i in range(1, 31)], []
    )


@pytest.mark.parametrize("failing", ["load", "commit"])
def test_staging_tables_are_removed_when_a_step_fails(failing: str) -> None:
    client = MagicMock()
    client.query.return_value.total_bytes_processed = 0
    target = client.load_table_from_json if failing == "load" else client.query
    target.return_value.result.side_effect = RuntimeError("boom")
    store = sim.GameDataStore(client, PROJECT, "chrono_quest")
    with pytest.raises(RuntimeError, match="boom"):
        store.commit_day(_day_result(), LAST_DAY)
    if failing == "load":
        client.query.assert_not_called()
    created = {str(call.args[0].reference) for call in client.create_table.call_args_list}
    deleted = {call.args[0] for call in client.delete_table.call_args_list}
    assert created and created <= deleted
    assert all(".sim_stage_20261205_" in table_id for table_id in deleted)


def test_missing_run_log_means_first_run() -> None:
    client = MagicMock()
    client.get_table.side_effect = NotFound("no table")
    store = sim.GameDataStore(client, PROJECT, "chrono_quest")
    assert store.last_simulated_date() is None
    client.query.assert_not_called()


def test_load_state_rejects_a_mismatched_date() -> None:
    client = MagicMock()
    client.query.return_value.total_bytes_processed = 0
    client.query.return_value.result.return_value = [{"state_date_jst": LAST_DAY}]
    store = sim.GameDataStore(client, PROJECT, "chrono_quest")
    with pytest.raises(sim.SimulationError, match="does not match"):
        store.load_state(datetime.date(2026, 12, 9))


@pytest.mark.parametrize("project", ["Bad`Project", "x", ""])
def test_unsafe_project_ids_are_rejected(project: str) -> None:
    with pytest.raises(sim.SimulationError):
        sim.GameDataStore(MagicMock(), project, "chrono_quest")


def test_cli_skips_disabled_games_without_a_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = MagicMock()
    monkeypatch.setattr(sim.bigquery, "Client", client)
    monkeypatch.setattr(
        sim.engine, "load_simulation_config", lambda game_id: engine.SimulationConfig(game_id)
    )
    assert sim.main(["--game-id", "chrono_quest", "--project-id", PROJECT]) == 0
    assert "[SKIP]" in capsys.readouterr().out
    client.assert_not_called()


def test_cli_rejects_future_dates_and_missing_project(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = MagicMock()
    monkeypatch.setattr(sim.bigquery, "Client", client)
    monkeypatch.setattr(sim.engine, "load_simulation_config", lambda _: CONFIG)
    today = datetime.datetime.now(gen.JST).date().isoformat()
    args = ["--game-id", "chrono_quest", "--project-id", PROJECT, "--through-date", today]
    assert sim.main(args) == 1
    assert "before today" in capsys.readouterr().err
    assert sim.main(["--game-id", "chrono_quest", "--project-id", " "]) == 1
    assert "GCP_PROJECT_ID" in capsys.readouterr().err
    client.assert_not_called()
