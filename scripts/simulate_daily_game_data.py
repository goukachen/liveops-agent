"""Append the missing days of synthetic game data to BigQuery `raw_game_ops`.

Runs daily before the dbt build. Each JST day is committed in its own transaction together
with the player state and a run-log row, so a failed or repeated run never leaves partial
or duplicate days. Only games with `simulation.enabled: true` in their config are touched.

Usage:
    uv run python -m scripts.simulate_daily_game_data --game-id chrono_quest --dry-run
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from scripts import generate_synthetic_game_data as gen
from scripts import simulation_engine as engine

DEFAULT_MAX_DAYS = 45
MAX_BYTES_BILLED = 1024**3
STAGE_TABLE_TTL = datetime.timedelta(days=1)
ENGINE_VERSION = "1"

STATE_TABLE = "sim_player_state"
RUN_LOG_TABLE = "sim_run_log"

STATE_SCHEMA = [
    bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("platform", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("country", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("is_test_account", "BOOL", mode="REQUIRED"),
    bigquery.SchemaField("segment", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("created_at_utc", "TIMESTAMP", mode="REQUIRED"),
    bigquery.SchemaField("frustration_prone", "BOOL", mode="REQUIRED"),
    bigquery.SchemaField("current_stage_idx", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("is_churned", "BOOL", mode="REQUIRED"),
    bigquery.SchemaField("consecutive_missed_days", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("recent_stage_fails", "FLOAT64", mode="REQUIRED"),
    bigquery.SchemaField("unresolved_friction_tickets", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("ltv_jpy", "FLOAT64", mode="REQUIRED"),
    bigquery.SchemaField("last_active_date_jst", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("state_date_jst", "DATE", mode="REQUIRED"),
]
RUN_LOG_SCHEMA = [
    bigquery.SchemaField("sim_date_jst", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("game_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("engine_version", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("user_rows", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("event_rows", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("payment_rows", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("ticket_rows", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("created_at_utc", "TIMESTAMP", mode="REQUIRED"),
]
TICKET_UPDATE_SCHEMA = [
    bigquery.SchemaField("ticket_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("status", "STRING", mode="REQUIRED"),
]


class SimulationError(RuntimeError):
    """The simulation cannot continue safely; nothing was written for the failing day."""


class GameDataStore:
    """Reads and transactionally extends one game's raw dataset."""

    def __init__(
        self,
        client: bigquery.Client,
        project_id: str,
        game_id: str,
        dataset: str = gen.DEFAULT_DATASET,
        location: str = gen.DEFAULT_LOCATION,
    ) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project_id):
            raise SimulationError("Invalid project ID.")
        if not re.fullmatch(r"[A-Za-z0-9_]+", dataset):
            raise SimulationError("Invalid dataset name.")
        self.client = client
        self.game_id = game_id
        self.location = location
        self.prefix = f"{project_id}.{dataset}"
        self.bytes_processed = 0

    # -- reads -----------------------------------------------------------------
    def last_simulated_date(self) -> datetime.date | None:
        """Return the newest committed simulation date, or None before the first run."""
        try:
            self.client.get_table(f"{self.prefix}.{RUN_LOG_TABLE}")
        except NotFound:
            return None
        rows = self._query(
            f"select max(sim_date_jst) as last_date from `{self.prefix}.{RUN_LOG_TABLE}`"
        )
        return rows[0]["last_date"]

    def last_event_date(self) -> datetime.date | None:
        rows = self._query(
            "select max(date(event_timestamp_utc, 'Asia/Tokyo')) as last_date "
            f"from `{self.prefix}.raw_events`"
        )
        return rows[0]["last_date"]

    def load_active_tickets(self) -> list[engine.Ticket]:
        rows = self._query(
            "select ticket_id, user_id, category, status "
            f"from `{self.prefix}.raw_cs_tickets` where status != 'closed' order by ticket_id"
        )
        return [
            engine.Ticket(r["ticket_id"], r["user_id"], r["category"], r["status"]) for r in rows
        ]

    def load_state(self, expected_date: datetime.date) -> list[gen._PlayerState]:
        columns = ", ".join(field.name for field in STATE_SCHEMA)
        rows = self._query(f"select {columns} from `{self.prefix}.{STATE_TABLE}` order by user_id")
        if not rows or any(r["state_date_jst"] != expected_date for r in rows):
            raise SimulationError(f"{STATE_TABLE} does not match the run log ({expected_date}).")
        return [_player_from_row(r) for r in rows]

    def infer_state(
        self,
        config: engine.SimulationConfig,
        as_of_date: datetime.date,
        tickets: list[engine.Ticket],
    ) -> list[gen._PlayerState]:
        return engine.infer_player_states(
            users=self._query(
                "select user_id, platform, country, is_test_account, created_at_utc "
                f"from `{self.prefix}.raw_users`"
            ),
            events=self._query(
                "select user_id, event_type, stage_id, event_timestamp_utc "
                f"from `{self.prefix}.raw_events`"
            ),
            payments=self._query(
                f"select user_id, amount, currency from `{self.prefix}.raw_payments`"
            ),
            open_tickets=tickets,
            config=config,
            as_of_date=as_of_date,
        )

    def _query(self, sql: str) -> list[Any]:
        job = self.client.query(
            sql,
            location=self.location,
            job_config=bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES_BILLED),
        )
        rows = list(job.result())
        self.bytes_processed += job.total_bytes_processed or 0
        return rows

    # -- writes ----------------------------------------------------------------
    def ensure_simulation_tables(self) -> None:
        for name, schema in ((STATE_TABLE, STATE_SCHEMA), (RUN_LOG_TABLE, RUN_LOG_SCHEMA)):
            table = bigquery.Table(f"{self.prefix}.{name}", schema=schema)
            table.description = "Synthetic data simulator bookkeeping; not used by dbt or AI."
            self.client.create_table(table, exists_ok=True)

    def commit_day(self, result: engine.DayResult, previous_date: datetime.date) -> None:
        """Stage the day's rows, then publish everything in one transaction."""
        stage_prefix = f"{self.prefix}.sim_stage_{result.day:%Y%m%d}_{uuid.uuid4().hex[:8]}"
        staged: dict[str, tuple[list[bigquery.SchemaField], list[dict[str, Any]]]] = {
            name: (gen.TABLE_SCHEMAS[name], result.tables[name]) for name in gen.TABLE_ORDER
        }
        staged["ticket_updates"] = (TICKET_UPDATE_SCHEMA, result.ticket_updates)
        staged[STATE_TABLE] = (
            STATE_SCHEMA,
            [_player_to_row(p, result.day) for p in result.players],
        )
        try:
            with ThreadPoolExecutor(max_workers=len(staged)) as pool:
                loads = [
                    pool.submit(self._load_stage, f"{stage_prefix}_{name}", schema, rows)
                    for name, (schema, rows) in staged.items()
                    if rows
                ]
                for load in loads:
                    load.result()
            present = {name for name, (_, rows) in staged.items() if rows}
            job = self.client.query(
                build_commit_sql(self.prefix, stage_prefix, present),
                location=self.location,
                job_config=bigquery.QueryJobConfig(
                    maximum_bytes_billed=MAX_BYTES_BILLED,
                    query_parameters=[
                        bigquery.ScalarQueryParameter("sim_date", "DATE", result.day),
                        bigquery.ScalarQueryParameter("previous_date", "DATE", previous_date),
                        bigquery.ScalarQueryParameter("game_id", "STRING", self.game_id),
                        bigquery.ScalarQueryParameter("engine_version", "STRING", ENGINE_VERSION),
                        *(
                            bigquery.ScalarQueryParameter(param, "INT64", len(result.tables[name]))
                            for param, name in (
                                ("user_rows", "raw_users"),
                                ("event_rows", "raw_events"),
                                ("payment_rows", "raw_payments"),
                                ("ticket_rows", "raw_cs_tickets"),
                            )
                        ),
                    ],
                ),
            )
            job.result()
            self.bytes_processed += job.total_bytes_processed or 0
        finally:
            for name in staged:
                self.client.delete_table(f"{stage_prefix}_{name}", not_found_ok=True)

    def _load_stage(
        self, table_id: str, schema: list[bigquery.SchemaField], rows: list[dict[str, Any]]
    ) -> None:
        table = bigquery.Table(table_id, schema=schema)
        # Safety net: staging tables disappear even if this process is killed.
        table.expires = datetime.datetime.now(datetime.UTC) + STAGE_TABLE_TTL
        self.client.create_table(table)
        self.client.load_table_from_json(
            rows,
            table_id,
            location=self.location,
            job_config=bigquery.LoadJobConfig(
                schema=schema, write_disposition=bigquery.WriteDisposition.WRITE_APPEND
            ),
        ).result()


def build_commit_sql(prefix: str, stage_prefix: str, present: set[str]) -> str:
    """Build the all-or-nothing script that publishes one staged day."""
    statements: list[str] = []
    for name in gen.TABLE_ORDER:
        if name in present:
            columns = ", ".join(field.name for field in gen.TABLE_SCHEMAS[name])
            statements.append(
                f"insert into `{prefix}.{name}` ({columns})\n"
                f"  select {columns} from `{stage_prefix}_{name}`;"
            )
    if "ticket_updates" in present:
        statements.append(
            f"update `{prefix}.raw_cs_tickets` as t set status = u.status\n"
            f"  from `{stage_prefix}_ticket_updates` as u where t.ticket_id = u.ticket_id;"
        )
    state_columns = ", ".join(field.name for field in STATE_SCHEMA)
    statements.append(f"delete from `{prefix}.{STATE_TABLE}` where true;")
    statements.append(
        f"insert into `{prefix}.{STATE_TABLE}` ({state_columns})\n"
        f"  select {state_columns} from `{stage_prefix}_{STATE_TABLE}`;"
    )
    log_columns = ", ".join(field.name for field in RUN_LOG_SCHEMA)
    statements.append(
        f"insert into `{prefix}.{RUN_LOG_TABLE}` ({log_columns})\n"
        "  values (@sim_date, @game_id, @engine_version, @user_rows, @event_rows, "
        "@payment_rows, @ticket_rows, current_timestamp());"
    )
    body = "\n".join(statements)
    # The date check runs inside the transaction, so of two concurrent runs only one can commit.
    return f"""begin
begin transaction;
if (
  select coalesce(max(sim_date_jst), @previous_date) from `{prefix}.{RUN_LOG_TABLE}`
) != @previous_date then
  raise using message = 'Simulation date already committed or out of order.';
end if;
{body}
commit transaction;
exception when error then
  rollback transaction;
  raise using message = @@error.message;
end;"""


def _player_to_row(player: gen._PlayerState, state_date: datetime.date) -> dict[str, Any]:
    last_active = datetime.date.fromordinal(
        player.last_active_day_idx
        if player.last_active_day_idx > 0
        else player.created_at_jst.toordinal()
    )
    return {
        "user_id": player.user_id,
        "platform": player.platform,
        "country": player.country,
        "is_test_account": player.is_test_account,
        "segment": player.segment,
        "created_at_utc": gen._format_utc_iso(player.created_at_jst),
        "frustration_prone": player.frustration_prone,
        "current_stage_idx": player.current_stage_idx,
        "is_churned": player.is_churned,
        "consecutive_missed_days": player.consecutive_missed_days,
        "recent_stage_fails": player.recent_stage_fails,
        "unresolved_friction_tickets": player.unresolved_friction_tickets,
        "ltv_jpy": player.ltv_jpy,
        "last_active_date_jst": last_active.isoformat(),
        "state_date_jst": state_date.isoformat(),
    }


def _player_from_row(row: Any) -> gen._PlayerState:
    created_at_jst = row["created_at_utc"].astimezone(gen.JST)
    return gen._PlayerState(
        user_id=row["user_id"],
        username="",
        platform=row["platform"],
        country=row["country"],
        is_test_account=row["is_test_account"],
        segment=row["segment"],
        created_at_jst=created_at_jst,
        reg_day_idx=created_at_jst.toordinal(),
        frustration_prone=row["frustration_prone"],
        current_stage_idx=row["current_stage_idx"],
        is_churned=row["is_churned"],
        consecutive_missed_days=row["consecutive_missed_days"],
        recent_stage_fails=row["recent_stage_fails"],
        unresolved_friction_tickets=row["unresolved_friction_tickets"],
        ltv_jpy=row["ltv_jpy"],
        last_active_day_idx=row["last_active_date_jst"].toordinal(),
    )


def run_daily_simulation(
    store: GameDataStore,
    config: engine.SimulationConfig,
    through_date: datetime.date,
    max_days: int = DEFAULT_MAX_DAYS,
    dry_run: bool = False,
) -> list[engine.DayResult]:
    """Simulate every missing day up to `through_date`, committing each one separately."""
    if not config.enabled:
        raise SimulationError(f"Simulation is not enabled for {config.game_id!r}.")

    last_event = store.last_event_date()
    if last_event is None:
        raise SimulationError("raw_events is empty; load the initial synthetic history first.")
    last_simulated = store.last_simulated_date()
    if last_simulated is not None and last_simulated != last_event:
        raise SimulationError(
            f"raw_events ends on {last_event} but the last simulated day is {last_simulated}. "
            f"If the raw tables were reloaded on purpose, drop {STATE_TABLE} and {RUN_LOG_TABLE}."
        )

    missing_days = (through_date - last_event).days
    if missing_days <= 0:
        return []
    if missing_days > max_days:
        raise SimulationError(f"{missing_days} days are missing, more than --max-days {max_days}.")

    tickets = store.load_active_tickets()
    if last_simulated is None:
        players = store.infer_state(config, last_event, tickets)
    else:
        players = store.load_state(last_simulated)
    if not dry_run:
        store.ensure_simulation_tables()

    results: list[engine.DayResult] = []
    previous = last_event
    for _ in range(missing_days):
        result = engine.simulate_day(
            config, previous + datetime.timedelta(days=1), players, tickets
        )
        if not dry_run:
            store.commit_day(result, previous_date=previous)
        print(_format_day(result, dry_run), flush=True)
        players, tickets, previous = result.players, result.active_tickets, result.day
        results.append(result)
    return results


def _format_day(result: engine.DayResult, dry_run: bool) -> str:
    m = result.metrics
    notes = [
        *(["gacha banner"] if m["is_gacha_day"] else []),
        *([f"incident {m['incident_stage']}"] if m["incident_stage"] else []),
    ]
    return (
        f"[{'DRY-RUN' if dry_run else 'OK'}] {result.day} dau={m['dau']} "
        f"revenue_jpy={m['gross_revenue_jpy']:,} new_users={m['new_users']} "
        f"events={m['events']} payments={m['payments']} tickets={m['tickets']} "
        f"ticket_updates={len(result.ticket_updates)}" + (f" ({', '.join(notes)})" if notes else "")
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Append missing days of synthetic game data.")
    parser.add_argument("--game-id", default=os.environ.get("GAME_ID", ""))
    parser.add_argument("--project-id", default=os.environ.get("GCP_PROJECT_ID", ""))
    parser.add_argument("--dataset", default=gen.DEFAULT_DATASET)
    parser.add_argument(
        "--through-date",
        type=datetime.date.fromisoformat,
        default=None,
        help="Last JST date to generate (YYYY-MM-DD, default: yesterday).",
    )
    parser.add_argument("--max-days", type=int, default=DEFAULT_MAX_DAYS)
    parser.add_argument("--dry-run", action="store_true", help="Simulate without writing.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    yesterday = datetime.datetime.now(gen.JST).date() - datetime.timedelta(days=1)
    through_date = args.through_date or yesterday
    try:
        if through_date > yesterday:
            raise SimulationError("--through-date must be before today (JST).")
        config = engine.load_simulation_config(args.game_id.strip())
        if not config.enabled:
            print(f"[SKIP] Simulation is not enabled for {config.game_id}.")
            return 0
        project_id = args.project_id.strip()
        if not project_id:
            raise SimulationError("--project-id or GCP_PROJECT_ID is required.")
        client = bigquery.Client(project=project_id, location=gen.DEFAULT_LOCATION)
        store = GameDataStore(client, project_id, config.game_id, dataset=args.dataset)
        results = run_daily_simulation(
            store, config, through_date, max_days=args.max_days, dry_run=args.dry_run
        )
    except (SimulationError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(
        f"[{'DRY-RUN' if args.dry_run else 'OK'}] {config.game_id}: {len(results)} day(s) "
        f"through {through_date}, {store.bytes_processed / 1024**2:.1f} MiB processed."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
