"""Deterministic synthetic game operations data generator for Chrono Quest.

Generates realistic multi-table gameplay history (`raw_users`, `raw_events`,
`raw_payments`, `raw_cs_tickets`) supporting both local CSV export and
idempotent BigQuery loading into `raw_game_ops`.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import math
import os
import random
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google.cloud import bigquery

JST = datetime.timezone(datetime.timedelta(hours=9))
DEFAULT_DATASET = "raw_game_ops"
DEFAULT_LOCATION = "asia-northeast1"
DEFAULT_OUTPUT_DIR = "tmp_synthetic_data"

TABLE_ORDER = (
    "raw_users",
    "raw_events",
    "raw_payments",
    "raw_cs_tickets",
)

TABLE_SCHEMAS: dict[str, list[bigquery.SchemaField]] = {
    "raw_users": [
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("username", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("platform", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("country", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("is_test_account", "BOOL", mode="REQUIRED"),
        bigquery.SchemaField("created_at_utc", "TIMESTAMP", mode="REQUIRED"),
    ],
    "raw_events": [
        bigquery.SchemaField("event_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("event_type", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("stage_id", "STRING", mode="NULLABLE"),
        bigquery.SchemaField("duration_sec", "INT64", mode="REQUIRED"),
        bigquery.SchemaField("event_timestamp_utc", "TIMESTAMP", mode="REQUIRED"),
    ],
    "raw_payments": [
        bigquery.SchemaField("payment_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("item_name", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("amount", "NUMERIC", mode="REQUIRED"),
        bigquery.SchemaField("currency", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("paid_at_utc", "TIMESTAMP", mode="REQUIRED"),
    ],
    "raw_cs_tickets": [
        bigquery.SchemaField("ticket_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("category", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("status", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("message", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("created_at_utc", "TIMESTAMP", mode="REQUIRED"),
    ],
}

VALID_PLATFORMS = ("iOS", "Android", "PC")
PLATFORM_WEIGHTS = (0.55, 0.35, 0.10)

COUNTRIES = ("JP", "US", "KR", "TW")
COUNTRY_WEIGHTS = (0.65, 0.15, 0.12, 0.08)

SEGMENTS = ("Whale", "Dolphin", "Minnow", "F2P")
SEGMENT_WEIGHTS = (0.03, 0.12, 0.25, 0.60)

STAGE_IDS = tuple(f"STG_{i:02d}" for i in range(1, 16))
HARD_STAGES = {"STG_08", "STG_10", "STG_12"}

USERNAME_PREFIXES = (
    "Kaito",
    "Sakura",
    "Ren",
    "Hina",
    "Sora",
    "Yuki",
    "Haru",
    "Aoi",
    "Takumi",
    "Mio",
    "Dragon",
    "Chrono",
    "Astra",
    "Valkyrie",
    "Shadow",
    "Nova",
    "Blade",
    "Phoenix",
)
USERNAME_SUFFIXES = (
    "JP",
    "Knight",
    "Slayer",
    "99",
    "Quest",
    "Zero",
    "Ace",
    "Star",
    "EX",
    "Pro",
    "77",
    "Neo",
)

# Item catalog: item_name -> (jpy_amount_str, usd_amount_str)
ITEM_CATALOG: dict[str, tuple[str, str]] = {
    "Starter_Bundle": ("480", "4.99"),
    "Gem_Pack_Small": ("600", "4.99"),
    "Monthly_Pass": ("1200", "9.99"),
    "Gem_Pack_Medium": ("3000", "19.99"),
    "Gacha_10_Pull_Bundle": ("3000", "19.99"),
    "Limited_Banner_Pack": ("4900", "34.99"),
    "Gem_Pack_Large": ("10000", "69.99"),
}

SEGMENT_ITEMS: dict[str, tuple[tuple[str, ...], tuple[float, ...]]] = {
    "Whale": (
        ("Gem_Pack_Large", "Limited_Banner_Pack", "Gacha_10_Pull_Bundle", "Monthly_Pass"),
        (0.42, 0.30, 0.18, 0.10),
    ),
    "Dolphin": (
        ("Monthly_Pass", "Gem_Pack_Medium", "Gacha_10_Pull_Bundle", "Limited_Banner_Pack"),
        (0.30, 0.28, 0.27, 0.15),
    ),
    "Minnow": (
        ("Starter_Bundle", "Monthly_Pass", "Gem_Pack_Small"),
        (0.40, 0.35, 0.25),
    ),
}

SEGMENT_CONFIG: dict[str, dict[str, float]] = {
    "Whale": {
        "base_login": 0.84,
        "base_buy": 0.30,
        "churn_offset": -0.95,
    },
    "Dolphin": {
        "base_login": 0.72,
        "base_buy": 0.12,
        "churn_offset": -0.55,
    },
    "Minnow": {
        "base_login": 0.56,
        "base_buy": 0.04,
        "churn_offset": -0.20,
    },
    "F2P": {
        "base_login": 0.43,
        "base_buy": 0.00,
        "churn_offset": 0.15,
    },
}

BUG_TICKET_TEMPLATES_JP = (
    "{stage}の戦闘中にスキル演出でフレームレートが急低下して進行できなくなります。",
    "{stage}でボス戦に入る直前にロード画面のまま固まってしまいます。確認をお願いします。",
    "{stage}の攻略中にアプリが強制終了しました。スタミナだけ消費されており困っています。",
    "{stage}で報酬受取ボタンを押しても反応せず、再起動が必要になる不具合が発生しています。",
)
BUG_TICKET_TEMPLATES_EN = (
    "Game stutters heavily and freezes during the wave transition in {stage}.",
    "Encountered a sudden crash right before clearing {stage} after the latest patch.",
    "Stamina was consumed in {stage} when the client disconnected before the result screen.",
)

BILLING_TICKET_TEMPLATES_JP = (
    "{item}を購入しましたが、アイテムの反映まで数分かかり確認したいです。",
    "ショップで{item}を決済した後にエラー表示が出ましたが、重複請求になっていませんか？",
    "{item}の購入特典ボーナスがプレゼントボックスに届いていないように見えます。",
)
BILLING_TICKET_TEMPLATES_EN = (
    "Purchased {item} in the in-game shop and waiting for the gems to arrive in my mailbox.",
    "Shop UI showed a timeout after purchasing {item}; please verify the transaction status.",
)

ACCOUNT_TICKET_TEMPLATES_JP = (
    "機種変更に向けてアカウント連携手順を確認したいです。",
    "PC版とモバイル版で進行データを同期する方法を教えてください。",
    "ログインボーナスの受け取り通知設定を変更したいのですが項目が見つかりません。",
)
ACCOUNT_TICKET_TEMPLATES_EN = (
    "Cannot find the cross-platform data link option between PC and mobile clients.",
    "Need assistance transferring my game progress to a new tablet device.",
)

STG12_INCIDENT_MESSAGES = (
    "STG_12のボス戦で必殺技演出の直後にアプリが強制終了します。課金アイテムを使ったのにクリアできません。",
    "STG_12のボス戦Phase2に入ると画面が暗転して必ず落ちます。イベント期間中なので至急修正をお願いします。",
    "STG_12 Boss Phase 2 keeps crashing right after the ultimate animation on my device.",
    (
        "Game freezes and force-closes during the STG_12 boss encounter "
        "even after restarting the client."
    ),
    "STG_12ボス戦で毎回通信エラー後に強制終了になります。周回できず非常に困っています。",
)


@dataclass
class _PlayerState:
    user_id: str
    username: str
    platform: str
    country: str
    is_test_account: bool
    segment: str
    created_at_jst: datetime.datetime
    reg_day_idx: int
    frustration_prone: bool
    current_stage_idx: int
    is_churned: bool = False
    consecutive_missed_days: int = 0
    recent_stage_fails: float = 0.0
    unresolved_friction_tickets: int = 0
    ltv_jpy: float = 0.0
    last_active_day_idx: int = -1


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _format_utc_iso(dt_jst: datetime.datetime) -> str:
    return dt_jst.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_end_date(end_date: datetime.date | str | None) -> datetime.date:
    if end_date is None:
        return datetime.datetime.now(JST).date() - datetime.timedelta(days=1)
    if isinstance(end_date, datetime.date):
        return end_date
    return datetime.date.fromisoformat(end_date)


def _compute_banner_starts(days: int) -> list[int]:
    """Place 3 four-day Limited Gacha banner windows at ~20%, ~53%, and ~87%."""
    starts: list[int] = []
    for frac in (0.20, 0.53, 0.87):
        start_idx = max(0, min(days - 4, round(days * frac)))
        starts.append(start_idx)
    return starts


def _day_multipliers(
    day_idx: int,
    day_date: datetime.date,
    banner_starts: list[int],
) -> tuple[float, float, bool]:
    """Return (activity_multiplier, revenue_multiplier, is_gacha_day)."""
    activity_mult = 1.0
    revenue_mult = 1.0
    is_gacha_day = False

    # Weekend lift (Fri, Sat, Sun JST)
    if day_date.weekday() in (4, 5, 6):
        activity_mult *= 1.25
        revenue_mult *= 1.35

    # Japan payday lift (25th-27th JST)
    if day_date.day in (25, 26, 27):
        revenue_mult *= 1.25

    # 3 Limited Gacha 4-day pulses + gentle 2-day cooldown
    gacha_rev_curve = (2.30, 2.10, 1.95, 2.05)
    gacha_act_curve = (1.18, 1.15, 1.12, 1.15)
    for start_idx in banner_starts:
        offset = day_idx - start_idx
        if 0 <= offset < 4:
            activity_mult *= gacha_act_curve[offset]
            revenue_mult *= gacha_rev_curve[offset]
            is_gacha_day = True
            break
        if 4 <= offset <= 5:
            activity_mult *= 0.96
            revenue_mult *= 0.88
            break

    return activity_mult, revenue_mult, is_gacha_day


def _random_jst_dt(
    rng: random.Random,
    day_date: datetime.date,
    min_seconds: int = 300,
    max_seconds: int = 85800,
) -> datetime.datetime:
    """Sample a JST datetime on `day_date` biased toward evening play hours."""
    lo = max(0, min_seconds)
    hi = max(lo + 60, min(86340, max_seconds))
    # Blend uniform and peak-evening (19:00-23:00 JST) play times
    if lo <= 68400 <= hi and rng.random() < 0.55:
        evening_lo = max(lo, 64800)
        evening_hi = min(hi, 84600)
        sec = rng.randint(evening_lo, max(evening_lo, evening_hi))
    else:
        sec = rng.randint(lo, hi)
    base = datetime.datetime(day_date.year, day_date.month, day_date.day, tzinfo=JST)
    return base + datetime.timedelta(seconds=sec)


def _pick_ticket_status(
    rng: random.Random,
    days_before_end: int,
    frustration_prone: bool,
) -> str:
    if days_before_end <= 2:
        weights = (0.55, 0.25, 0.15, 0.05)
    elif days_before_end <= 6:
        weights = (0.25, 0.25, 0.30, 0.20)
    elif frustration_prone:
        weights = (0.28, 0.22, 0.28, 0.22)
    else:
        weights = (0.08, 0.07, 0.45, 0.40)
    return rng.choices(("open", "in_progress", "resolved", "closed"), weights=weights, k=1)[0]


def _pick_currency(rng: random.Random, country: str) -> str:
    if country == "JP":
        return "JPY"
    if country == "US":
        return "USD" if rng.random() < 0.90 else "JPY"
    return "JPY" if rng.random() < 0.75 else "USD"


def _format_ticket_message(
    rng: random.Random,
    category: str,
    country: str,
    stage_id: str,
    item_name: str,
) -> str:
    use_jp = country == "JP" or (country in ("KR", "TW") and rng.random() < 0.5)
    if category == "bug_report":
        pool = BUG_TICKET_TEMPLATES_JP if use_jp else BUG_TICKET_TEMPLATES_EN
        return rng.choice(pool).format(stage=stage_id)
    if category == "billing":
        pool = BILLING_TICKET_TEMPLATES_JP if use_jp else BILLING_TICKET_TEMPLATES_EN
        return rng.choice(pool).format(item=item_name)
    pool = ACCOUNT_TICKET_TEMPLATES_JP if use_jp else ACCOUNT_TICKET_TEMPLATES_EN
    return rng.choice(pool)


def simulate_player_day(
    rng: random.Random,
    player: _PlayerState,
    *,
    day_idx: int,
    day_date: datetime.date,
    days_before_end: int,
    activity_mult: float,
    revenue_mult: float,
    is_gacha_day: bool,
    emit_event: Callable[[str, str, str | None, int, datetime.datetime], None],
    emit_payment: Callable[[_PlayerState, str, str, str, datetime.datetime], None],
    emit_ticket: Callable[[str, str, str, str, datetime.datetime], None],
    stage_ids: Sequence[str] = STAGE_IDS,
    hard_stages: Collection[str] = frozenset(HARD_STAGES),
) -> None:
    """Simulate one JST day for one registered player, updating `player` in place.

    The order of `rng` calls is part of the contract: changing it rewrites generated history.
    """
    seg_cfg = SEGMENT_CONFIG[player.segment]
    player.recent_stage_fails *= 0.78

    # Determine whether player logs in today
    if player.reg_day_idx == day_idx:
        logs_in = True
    else:
        login_prob = seg_cfg["base_login"] * activity_mult
        login_prob *= max(0.35, 1.0 - 0.08 * min(player.consecutive_missed_days, 6))
        login_prob *= max(0.40, 1.0 - 0.07 * min(player.recent_stage_fails, 5))
        if player.unresolved_friction_tickets > 0:
            login_prob *= 0.72
        login_prob = min(0.96, max(0.05, login_prob))
        logs_in = rng.random() < login_prob

    today_clears = 0
    today_fails = 0

    if logs_in:
        player.consecutive_missed_days = 0
        player.last_active_day_idx = day_idx

        if player.reg_day_idx == day_idx:
            min_sec = (
                player.created_at_jst.hour * 3600
                + player.created_at_jst.minute * 60
                + player.created_at_jst.second
                + 60
            )
        else:
            min_sec = 300
        min_sec = min(min_sec, 82800)

        login_dt = _random_jst_dt(rng, day_date, min_seconds=min_sec, max_seconds=83400)
        emit_event(player.user_id, "login", None, 0, login_dt)

        # Stage gameplay session
        n_stages = (
            rng.randint(2, 4) if player.segment in ("Whale", "Dolphin") else rng.randint(1, 3)
        )
        cursor_dt = login_dt
        last_stage_id = stage_ids[player.current_stage_idx]

        for _ in range(n_stages):
            cursor_dt = min(
                cursor_dt + datetime.timedelta(minutes=rng.randint(3, 14)),
                datetime.datetime(day_date.year, day_date.month, day_date.day, 23, 55, tzinfo=JST),
            )
            stage_id = stage_ids[player.current_stage_idx]
            last_stage_id = stage_id
            clear_prob = 0.46 if stage_id in hard_stages else 0.80
            if player.frustration_prone:
                clear_prob -= 0.16
            if player.segment == "Whale":
                clear_prob += 0.10
            elif player.segment == "Dolphin":
                clear_prob += 0.05
            clear_prob = min(0.95, max(0.20, clear_prob))

            dur = rng.randint(90, 420)
            if rng.random() < clear_prob:
                emit_event(player.user_id, "stage_clear", stage_id, dur, cursor_dt)
                today_clears += 1
                player.recent_stage_fails = max(0.0, player.recent_stage_fails - 0.4)
                if player.current_stage_idx < len(stage_ids) - 1 and rng.random() < 0.45:
                    player.current_stage_idx += 1
            else:
                emit_event(player.user_id, "stage_fail", stage_id, dur, cursor_dt)
                today_fails += 1
                player.recent_stage_fails += 1.0

        # Purchases (Whale / Dolphin / Minnow)
        purchased_item: str | None = None
        if player.segment != "F2P":
            buy_prob = seg_cfg["base_buy"] * revenue_mult
            if player.unresolved_friction_tickets > 0:
                buy_prob *= 0.45
            buy_prob = min(0.88, buy_prob)
            if rng.random() < buy_prob:
                n_tx = (
                    2 if (player.segment == "Whale" and is_gacha_day and rng.random() < 0.35) else 1
                )
                items_pool, item_weights = SEGMENT_ITEMS[player.segment]
                for tx_offset in range(n_tx):
                    item_name = rng.choices(items_pool, weights=item_weights, k=1)[0]
                    currency = _pick_currency(rng, player.country)
                    jpy_amt, usd_amt = ITEM_CATALOG[item_name]
                    amount_str = jpy_amt if currency == "JPY" else usd_amt
                    pay_dt = min(
                        login_dt + datetime.timedelta(minutes=6 + tx_offset * 12),
                        datetime.datetime(
                            day_date.year, day_date.month, day_date.day, 23, 56, tzinfo=JST
                        ),
                    )
                    emit_payment(player, item_name, amount_str, currency, pay_dt)
                    purchased_item = item_name

        # Customer support tickets driven by gameplay/billing friction
        ticket_cat: str | None = None
        if today_fails >= 2 or (player.recent_stage_fails >= 3.0 and rng.random() < 0.22):
            if rng.random() < (0.45 if player.frustration_prone else 0.16):
                ticket_cat = "bug_report"
        elif purchased_item and rng.random() < 0.035:
            ticket_cat = "billing"
        elif rng.random() < 0.004:
            ticket_cat = "account"

        if ticket_cat is not None:
            status = _pick_ticket_status(rng, days_before_end, player.frustration_prone)
            msg = _format_ticket_message(
                rng=rng,
                category=ticket_cat,
                country=player.country,
                stage_id=last_stage_id,
                item_name=purchased_item or "Monthly_Pass",
            )
            ticket_dt = min(
                cursor_dt + datetime.timedelta(minutes=rng.randint(4, 20)),
                datetime.datetime(day_date.year, day_date.month, day_date.day, 23, 58, tzinfo=JST),
            )
            emit_ticket(player.user_id, ticket_cat, status, msg, ticket_dt)
            if ticket_cat in ("bug_report", "billing") and status in (
                "open",
                "in_progress",
            ):
                player.unresolved_friction_tickets += 1
    else:
        player.consecutive_missed_days += 1

    # Daily logistic churn hazard after onboarding day
    if day_idx > player.reg_day_idx:
        logit = (
            -5.20
            + seg_cfg["churn_offset"]
            + 0.42 * min(player.recent_stage_fails, 6.0)
            + 1.30 * min(player.unresolved_friction_tickets, 2)
            + 0.28 * min(player.consecutive_missed_days, 7)
            - 0.35 * min(today_clears, 2)
            - (0.40 if is_gacha_day else 0.0)
        )
        churn_prob = _sigmoid(logit)
        if rng.random() < churn_prob:
            player.is_churned = True


def generate_synthetic_game_data(
    days: int = 90,
    users: int = 1500,
    seed: int = 42,
    end_date: datetime.date | str | None = None,
) -> dict[str, Any]:
    """Generate deterministic, realistic Chrono Quest game operations datasets.

    Returns a dictionary containing:
      - `tables`: mapping of table name -> list of row dicts ready for CSV or BigQuery JSON.
      - `metadata`: summary statistics (`start_date_jst`, `end_date_jst`, counts, revenue).
    """
    if days < 30:
        raise ValueError(f"--days must be >= 30, got {days}")
    if users < 50:
        raise ValueError(f"--users must be >= 50, got {users}")

    resolved_end_date = _parse_end_date(end_date)
    start_date = resolved_end_date - datetime.timedelta(days=days - 1)
    rng = random.Random(seed)
    banner_starts = _compute_banner_starts(days)

    # Reserve controlled dirty-governance counts
    n_test_users = max(1, round(users * 0.008))
    n_switch_users = max(1, round(users * 0.007))
    n_valid_users = users - n_test_users - n_switch_users

    # Assign segments across valid players
    n_whale = max(1, round(n_valid_users * SEGMENT_WEIGHTS[0]))
    n_dolphin = max(2, round(n_valid_users * SEGMENT_WEIGHTS[1]))
    n_minnow = max(4, round(n_valid_users * SEGMENT_WEIGHTS[2]))
    n_f2p = max(1, n_valid_users - n_whale - n_dolphin - n_minnow)
    valid_segments = (
        ["Whale"] * n_whale + ["Dolphin"] * n_dolphin + ["Minnow"] * n_minnow + ["F2P"] * n_f2p
    )
    rng.shuffle(valid_segments)

    # Weight in-window onboarding slightly toward banner launches & steady growth
    in_window_day_weights = []
    for d in range(days):
        w = 1.0 + 0.15 * (d / max(1, days - 1))
        for b in banner_starts:
            if b <= d < b + 4:
                w *= 1.35
                break
        in_window_day_weights.append(w)

    players: list[_PlayerState] = []
    raw_users: list[dict[str, Any]] = []

    user_indices = list(range(1, users + 1))
    # Build user profiles
    for idx in user_indices:
        user_id = f"U{idx:05d}"
        if idx <= n_test_users:
            username = f"QA_Tester_{idx:03d}"
            platform = rng.choices(VALID_PLATFORMS, weights=PLATFORM_WEIGHTS, k=1)[0]
            country = "JP"
            is_test = True
            segment = "F2P"
            reg_day_idx = rng.randint(-30, max(0, days // 3))
        elif idx <= n_test_users + n_switch_users:
            sw_idx = idx - n_test_users
            username = f"SwitchGuest_{sw_idx:03d}"
            platform = "Switch"
            country = rng.choices(COUNTRIES, weights=COUNTRY_WEIGHTS, k=1)[0]
            is_test = False
            segment = "F2P"
            reg_day_idx = rng.randint(0, max(0, days - 5))
        else:
            valid_pos = idx - n_test_users - n_switch_users - 1
            segment = valid_segments[valid_pos]
            prefix = rng.choice(USERNAME_PREFIXES)
            suffix = rng.choice(USERNAME_SUFFIXES)
            username = f"{prefix}_{suffix}_{idx:04d}"
            platform = rng.choices(VALID_PLATFORMS, weights=PLATFORM_WEIGHTS, k=1)[0]
            country = rng.choices(COUNTRIES, weights=COUNTRY_WEIGHTS, k=1)[0]
            is_test = False
            # ~45% veteran pre-window cohort, ~55% in-window cohort
            if rng.random() < 0.45:
                reg_day_idx = -rng.randint(1, 90)
            else:
                reg_day_idx = rng.choices(range(days), weights=in_window_day_weights, k=1)[0]

        reg_date = start_date + datetime.timedelta(days=reg_day_idx)
        # In-window signups occur early enough on reg_date to allow same-day gameplay
        max_reg_sec = 43200 if reg_day_idx >= 0 else 82800
        created_at_jst = _random_jst_dt(rng, reg_date, min_seconds=300, max_seconds=max_reg_sec)

        initial_stage = rng.randint(2, 9) if reg_day_idx < 0 else 0
        player = _PlayerState(
            user_id=user_id,
            username=username,
            platform=platform,
            country=country,
            is_test_account=is_test,
            segment=segment,
            created_at_jst=created_at_jst,
            reg_day_idx=reg_day_idx,
            frustration_prone=(rng.random() < 0.20),
            current_stage_idx=initial_stage,
        )
        players.append(player)
        raw_users.append(
            {
                "user_id": user_id,
                "username": username,
                "platform": platform,
                "country": country,
                "is_test_account": is_test,
                "created_at_utc": _format_utc_iso(created_at_jst),
            }
        )

    raw_events: list[dict[str, Any]] = []
    raw_payments: list[dict[str, Any]] = []
    raw_cs_tickets: list[dict[str, Any]] = []

    event_seq = 1
    payment_seq = 1
    ticket_seq = 1

    def _emit_event(
        user_id: str,
        event_type: str,
        stage_id: str | None,
        duration_sec: int,
        ts_jst: datetime.datetime,
    ) -> None:
        nonlocal event_seq
        raw_events.append(
            {
                "event_id": f"E{event_seq:07d}",
                "user_id": user_id,
                "event_type": event_type,
                "stage_id": stage_id,
                "duration_sec": duration_sec,
                "event_timestamp_utc": _format_utc_iso(ts_jst),
            }
        )
        event_seq += 1

    def _emit_payment(
        player: _PlayerState,
        item_name: str,
        amount_str: str,
        currency: str,
        ts_jst: datetime.datetime,
    ) -> None:
        nonlocal payment_seq
        raw_payments.append(
            {
                "payment_id": f"P{payment_seq:07d}",
                "user_id": player.user_id,
                "item_name": item_name,
                "amount": amount_str,
                "currency": currency,
                "paid_at_utc": _format_utc_iso(ts_jst),
            }
        )
        payment_seq += 1
        numeric_val = float(amount_str)
        if numeric_val > 0:
            player.ltv_jpy += numeric_val * 150.0 if currency == "USD" else numeric_val

    def _emit_ticket(
        user_id: str,
        category: str,
        status: str,
        message: str,
        ts_jst: datetime.datetime,
    ) -> None:
        nonlocal ticket_seq
        raw_cs_tickets.append(
            {
                "ticket_id": f"T{ticket_seq:07d}",
                "user_id": user_id,
                "category": category,
                "status": status,
                "message": message,
                "created_at_utc": _format_utc_iso(ts_jst),
            }
        )
        ticket_seq += 1

    # Emit small realistic QA/Switch dirty telemetry so staging filters are exercised
    for player in players:
        if player.is_test_account or player.platform == "Switch":
            sample_day_idx = max(0, min(days - 1, max(0, player.reg_day_idx) + 1))
            sample_date = start_date + datetime.timedelta(days=sample_day_idx)
            min_sec = 300
            if player.reg_day_idx == sample_day_idx:
                min_sec = (
                    player.created_at_jst.hour * 3600
                    + player.created_at_jst.minute * 60
                    + player.created_at_jst.second
                    + 120
                )
            ts = _random_jst_dt(rng, sample_date, min_seconds=min_sec, max_seconds=84000)
            _emit_event(player.user_id, "login", None, 0, ts)
            _emit_event(
                player.user_id,
                "stage_clear",
                "STG_99" if player.is_test_account else "STG_01",
                rng.randint(30, 120),
                ts + datetime.timedelta(minutes=5),
            )

    # Simulate day-by-day gameplay for valid non-test players
    valid_players = [p for p in players if not p.is_test_account and p.platform in VALID_PLATFORMS]

    for day_idx in range(days):
        day_date = start_date + datetime.timedelta(days=day_idx)
        days_before_end = (resolved_end_date - day_date).days
        activity_mult, revenue_mult, is_gacha_day = _day_multipliers(
            day_idx, day_date, banner_starts
        )

        for player in valid_players:
            if player.reg_day_idx > day_idx or player.is_churned:
                continue

            simulate_player_day(
                rng,
                player,
                day_idx=day_idx,
                day_date=day_date,
                days_before_end=days_before_end,
                activity_mult=activity_mult,
                revenue_mult=revenue_mult,
                is_gacha_day=is_gacha_day,
                emit_event=_emit_event,
                emit_payment=_emit_payment,
                emit_ticket=_emit_ticket,
            )

    # Last 2 days localized STG_12 Boss crash incident among active mid/high-LTV players
    incident_candidates = [
        p
        for p in valid_players
        if not p.is_churned
        and p.reg_day_idx <= days - 2
        and (p.segment in ("Whale", "Dolphin") or p.ltv_jpy > 0)
    ]
    incident_candidates.sort(key=lambda p: (p.ltv_jpy, p.user_id), reverse=True)
    if len(incident_candidates) < max(3, min(15, users // 100)):
        fallback = [
            p
            for p in valid_players
            if not p.is_churned and p.reg_day_idx <= days - 2 and p not in incident_candidates
        ]
        incident_candidates.extend(fallback)

    n_incident = max(3, min(15, users // 100))
    incident_players = incident_candidates[:n_incident]
    incident_days = (resolved_end_date - datetime.timedelta(days=1), resolved_end_date)

    for idx_inc, player in enumerate(incident_players):
        # Spread across both incident days so both end_date-1 and end_date exhibit the incident
        target_date = incident_days[idx_inc % 2]
        base_dt = _random_jst_dt(rng, target_date, min_seconds=43500, max_seconds=79200)
        _emit_event(player.user_id, "login", None, 0, base_dt)
        fail_count = rng.randint(2, 4)
        for fail_step in range(fail_count):
            fail_dt = base_dt + datetime.timedelta(minutes=4 + fail_step * 5)
            _emit_event(
                player.user_id,
                "stage_fail",
                "STG_12",
                rng.randint(110, 240),
                fail_dt,
            )
        ticket_dt = base_dt + datetime.timedelta(minutes=4 + fail_count * 5 + 4)
        _emit_ticket(
            player.user_id,
            "bug_report",
            "open",
            STG12_INCIDENT_MESSAGES[idx_inc % len(STG12_INCIDENT_MESSAGES)],
            ticket_dt,
        )

    # Inject ~0.5% duplicate event_id rows for stg_events QUALIFY ROW_NUMBER() validation
    if raw_events:
        n_dups = max(1, round(len(raw_events) * 0.005))
        dup_indices = rng.sample(range(len(raw_events)), min(n_dups, len(raw_events)))
        for dup_idx in dup_indices:
            raw_events.append(dict(raw_events[dup_idx]))

    # Inject small percentage of negative-amount refund anomalies in raw_payments
    positive_payments = [p for p in raw_payments if float(p["amount"]) > 0]
    if positive_payments:
        n_refunds = max(1, round(len(positive_payments) * 0.008))
        refund_samples = rng.sample(positive_payments, min(n_refunds, len(positive_payments)))
        end_cap_jst = datetime.datetime(
            resolved_end_date.year,
            resolved_end_date.month,
            resolved_end_date.day,
            23,
            58,
            tzinfo=JST,
        )
        for orig in refund_samples:
            orig_dt = datetime.datetime.fromisoformat(
                orig["paid_at_utc"].replace("Z", "+00:00")
            ).astimezone(JST)
            refund_dt = min(orig_dt + datetime.timedelta(minutes=rng.randint(15, 180)), end_cap_jst)
            raw_payments.append(
                {
                    "payment_id": f"P{payment_seq:07d}",
                    "user_id": orig["user_id"],
                    "item_name": orig["item_name"],
                    "amount": f"-{orig['amount']}",
                    "currency": orig["currency"],
                    "paid_at_utc": _format_utc_iso(refund_dt),
                }
            )
            payment_seq += 1

    # Deterministic ordering across all 4 tables
    raw_users.sort(key=lambda r: r["user_id"])
    raw_events.sort(key=lambda r: (r["event_timestamp_utc"], r["event_id"]))
    raw_payments.sort(key=lambda r: (r["paid_at_utc"], r["payment_id"]))
    raw_cs_tickets.sort(key=lambda r: (r["created_at_utc"], r["ticket_id"]))

    gross_revenue_jpy = sum(
        (float(p["amount"]) * 150.0 if p["currency"] == "USD" else float(p["amount"]))
        for p in raw_payments
        if float(p["amount"]) > 0
    )

    return {
        "tables": {
            "raw_users": raw_users,
            "raw_events": raw_events,
            "raw_payments": raw_payments,
            "raw_cs_tickets": raw_cs_tickets,
        },
        "metadata": {
            "start_date_jst": start_date.isoformat(),
            "end_date_jst": resolved_end_date.isoformat(),
            "days": days,
            "users": users,
            "seed": seed,
            "gross_revenue_jpy": round(gross_revenue_jpy, 2),
            "row_counts": {
                "raw_users": len(raw_users),
                "raw_events": len(raw_events),
                "raw_payments": len(raw_payments),
                "raw_cs_tickets": len(raw_cs_tickets),
            },
        },
    }


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def write_tables_to_csv(
    tables: dict[str, list[dict[str, Any]]],
    output_dir: str | Path,
) -> dict[str, Path]:
    """Write all 4 raw tables as UTF-8 CSV files matching dbt seed headers."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    for table_name in TABLE_ORDER:
        field_names = [field.name for field in TABLE_SCHEMAS[table_name]]
        csv_path = out_path / f"{table_name}.csv"
        rows = tables[table_name]
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(field_names)
            for row in rows:
                writer.writerow([_csv_cell(row.get(col)) for col in field_names])
        written[table_name] = csv_path

    return written


def load_tables_to_bigquery(
    client: bigquery.Client,
    project_id: str,
    tables: dict[str, list[dict[str, Any]]],
    dataset: str = DEFAULT_DATASET,
    location: str = DEFAULT_LOCATION,
) -> dict[str, dict[str, Any]]:
    """Idempotently load all 4 raw tables to BigQuery using WRITE_TRUNCATE."""
    summary: dict[str, dict[str, Any]] = {}
    for table_name in TABLE_ORDER:
        rows = tables[table_name]
        destination = f"{project_id}.{dataset}.{table_name}"
        job_config = bigquery.LoadJobConfig(
            schema=TABLE_SCHEMAS[table_name],
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            create_disposition=bigquery.CreateDisposition.CREATE_IF_NEEDED,
        )
        load_job = client.load_table_from_json(
            rows,
            destination,
            location=location,
            job_config=job_config,
        )
        load_job.result()
        summary[table_name] = {
            "destination": destination,
            "row_count": len(rows),
        }
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for synthetic game data generation."""
    parser = argparse.ArgumentParser(
        description="Generate deterministic synthetic Chrono Quest game operations data."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Number of historical days in JST window (must be >= 30, default: 90).",
    )
    parser.add_argument(
        "--users",
        type=int,
        default=1500,
        help="Total number of user accounts to generate (must be >= 50, default: 1500).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for deterministic generation (default: 42).",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="Optional JST end date in YYYY-MM-DD format (default: yesterday JST).",
    )
    parser.add_argument(
        "--mode",
        choices=("local", "bigquery"),
        default="local",
        help="Output target mode: 'local' CSV files or 'bigquery' load (default: local).",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory for local CSV export (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--project-id",
        type=str,
        default=None,
        help="GCP project ID (falls back to GCP_PROJECT_ID env var; required in bigquery mode).",
    )
    parser.add_argument(
        "--dataset",
        type=str,
        default=DEFAULT_DATASET,
        help=f"Target BigQuery dataset (default: {DEFAULT_DATASET}).",
    )
    parser.add_argument(
        "--location",
        type=str,
        default=DEFAULT_LOCATION,
        help=f"BigQuery dataset/job location (default: {DEFAULT_LOCATION}).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for generating and exporting/loading synthetic game data."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.days < 30:
        print("Error: --days must be >= 30.", file=sys.stderr)
        sys.exit(1)
    if args.users < 50:
        print("Error: --users must be >= 50.", file=sys.stderr)
        sys.exit(1)

    parsed_end_date: datetime.date | None = None
    if args.end_date is not None:
        try:
            parsed_end_date = datetime.date.fromisoformat(args.end_date)
        except ValueError as exc:
            print(f"Error: Invalid --end-date '{args.end_date}': {exc}", file=sys.stderr)
            sys.exit(1)

    project_id = (args.project_id or os.environ.get("GCP_PROJECT_ID", "")).strip()
    if args.mode == "bigquery" and not project_id:
        print(
            "Error: --project-id or GCP_PROJECT_ID environment variable "
            "is required in 'bigquery' mode.",
            file=sys.stderr,
        )
        sys.exit(1)

    result = generate_synthetic_game_data(
        days=args.days,
        users=args.users,
        seed=args.seed,
        end_date=parsed_end_date,
    )
    tables = result["tables"]
    meta = result["metadata"]

    if args.mode == "local":
        written = write_tables_to_csv(tables, args.output_dir)
        print(
            f"[OK] Generated local synthetic CSVs for "
            f"{meta['start_date_jst']} .. {meta['end_date_jst']} "
            f"(days={meta['days']}, users={meta['users']}, seed={meta['seed']}, "
            f"gross_revenue_jpy={meta['gross_revenue_jpy']:,.2f}):"
        )
        for table_name in TABLE_ORDER:
            print(
                f"  - {table_name}: {meta['row_counts'][table_name]} rows -> {written[table_name]}"
            )
    else:
        client = bigquery.Client(project=project_id, location=args.location)
        summary = load_tables_to_bigquery(
            client=client,
            project_id=project_id,
            tables=tables,
            dataset=args.dataset,
            location=args.location,
        )
        print(
            f"[OK] Loaded synthetic data to BigQuery for "
            f"{meta['start_date_jst']} .. {meta['end_date_jst']} "
            f"(days={meta['days']}, users={meta['users']}, seed={meta['seed']}, "
            f"gross_revenue_jpy={meta['gross_revenue_jpy']:,.2f}):"
        )
        for table_name in TABLE_ORDER:
            info = summary[table_name]
            print(f"  - {info['destination']}: {info['row_count']} rows")


if __name__ == "__main__":
    main()
