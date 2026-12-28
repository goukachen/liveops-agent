# 每日模拟数据 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 日报每天为已开启模拟的游戏追加前一天的数据，并刷新预测。

**Architecture:** 纯逻辑放在 `scripts/simulation_engine.py`（配置、状态推算、单日模拟），BigQuery 读写和命令行放在 `scripts/simulate_daily_game_data.py`。玩家单日行为从 `generate_synthetic_game_data.py` 抽成共用函数。每个日期用一个 BigQuery 事务提交。

**Tech Stack:** Python 3.11、google-cloud-bigquery、PyYAML、pytest、GitHub Actions。

**Spec:** `docs/superpowers/specs/2026-12-26-daily-synthetic-data-design.md`

## Global Constraints

- 代码和提交文件不得出现真实 GCP 项目 ID；项目 ID 只来自 `--project-id` 或 `GCP_PROJECT_ID`。
- 未配置 `simulation` 或 `enabled` 不为 `true` 时，不写任何数据并正常退出。
- 原生成脚本在相同参数下输出不变（35 天 / 120 人 / seed 42 / 2026-12-02 的 SHA-256 为 `7cf6558222f4fc2176d1dfcc9a922bc2b0e2477aec72eef76ebd0bdf2af145c2`）。
- `--max-days` 默认 45；缺失超限时报错且不写入。
- 已有数据中只允许修改 `raw_cs_tickets.status`。
- 不在 `main` 上修改；不放宽现有测试。

## Review Focus

- 原始表被重新导入、与状态表日期不一致：报错，不继续追加。
- 同一天被并发或重复运行：只写入一次。
- 写到一半失败：当天数据、状态、日志都不写入，下次可续跑。
- `enabled: "true"`、重复关卡、难关不在关卡列表等错误配置：报错，不写入。
- `--through-date` 为今天或将来：拒绝，避免写入未发生的日期。

## Tasks

### Task 1: 抽出共用的单日玩家逻辑
**Files:** Modify `scripts/generate_synthetic_game_data.py`；Test `tests/test_generate_synthetic_game_data.py`

**Produces:** `simulate_player_day(rng, player, *, day_idx, day_date, days_before_end, activity_mult, revenue_mult, is_gacha_day, emit_event, emit_payment, emit_ticket, stage_ids=STAGE_IDS, hard_stages=HARD_STAGES) -> None`

- [ ] 加测试 `test_bulk_output_is_unchanged`，断言上面的 SHA-256，先确认在重构前通过。
- [ ] 抽出函数，保持随机数调用顺序；测试仍通过。

### Task 2: 单日模拟引擎
**Files:** Create `scripts/simulation_engine.py`；Test `tests/test_simulation_engine.py`

**Produces:**
- `SimulationConfig(game_id, enabled, seed, daily_new_users, stages, hard_stages)`
- `load_simulation_config(game_id, games_dir=GAMES_DIR) -> SimulationConfig`
- `infer_player_states(users, events, payments, open_tickets, config, as_of_date) -> list[_PlayerState]`
- `simulate_day(config, day, players, active_tickets) -> DayResult(day, tables, ticket_updates, players, active_tickets)`，不修改传入的参数。

- [ ] 测试：配置校验、结果可重复、编号唯一、时间在目标日内且不早于注册、外键完整、工单只向前流转、故障间隔 21–35 天、连续 120 天日活 28 天均值在基线 ±25% 内。
- [ ] 实现并校准回流概率。

### Task 3: BigQuery 提交与命令行
**Files:** Create `scripts/simulate_daily_game_data.py`；Test `tests/test_simulate_daily_game_data.py`

**Produces:** `run_daily_simulation(client, project_id, config, through_date, max_days=45, dry_run=False, dataset="raw_game_ops") -> list[DayResult]`、`main(argv) -> int`

- [ ] 测试：未开启不建客户端；日期缺口、超限、日期不一致；dry-run 不写；事务包含防重复检查和回滚；失败时停止后续日期并清理临时表。
- [ ] 实现。
- [ ] 在 `dev_*` 隔离数据集里用真实 BigQuery 验证提交、重复运行和失败回滚，完成后删除该数据集。

### Task 4: 配置、日报流程与文档
**Files:** Modify `games/*/config.yaml`、`.github/workflows/daily_liveops_report.yml`、`tests/test_dbt_env_isolation_and_ci.py`、`README.md`、`AGENTS.md`、`docs/multi_game_onboarding.md`、`handover.md`

- [ ] 工作流测试：新增 `simulate-game-data` 和 `refresh-ml-forecasts`；上游失败时采集和日报仍运行；有并发限制；两个任务都用 Writer SA。
- [ ] 修改工作流和配置，更新文档。

### Task 5: 验证
- [ ] `uv run python scripts/pre_review_check.py`、`ruff format --check`、`pre-commit`、离线评测、`dbt parse`。
- [ ] 独立审阅（最多 2 轮修复）。
- [ ] 对两个真实项目执行 `--dry-run`，汇总给用户。
