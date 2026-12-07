# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照

- **主干最新基线**：`main` @ `360756d`（已合入 P0、P1 PR-1A~1D、P2 PR-2A~2C）
- **生产 GCP 项目**：`<CHRONO_QUEST_PROD_GCP_PROJECT_ID>`（`asia-northeast1`，运行时通过 `GCP_PROJECT_ID` / GitHub Environment Secret 注入；已全量物化 P1 基线 220/220 PASS 并刷新 `prod/manifest.json`）

## 阶段产物清单与验证状态

- `[已验证]` **P1 数仓生产化与多租户隔离（PR-1A ~ PR-1D）**：`dim_games`、`dim_fx_rates`、`fct_game_events`、`insert_overwrite` 增量分区、SCD Type 2 快照、6 张 Mart 强契约、`games/chrono_quest/config.yaml` 与知识库迁移，已合并 `main` 并在生产环境实测 `dbt build --target prod` 220/220 PASS。
- `[已验证]` **P2 PR-2A 语义指标层**：`dbt_project/models/marts/metricflow_time_spine.sql`、`semantic_models.yml`、`metrics.yml`、`ai_demo/semantic_layer.py`，已合入 `main`（PR #11）。
- `[已验证]` **P2 PR-2B Agent/UI 语义与租户集成**：`ai_demo/react_liveops_agent.py`、`text_to_sql_demo.py`、`daily_report_agent.py`、`security_guardrails.py`、`app.py`、`Dockerfile`，已合入 `main`（PR #12）。
- `[已验证]` **P2 PR-2C AI Eval 评测引擎**：`evals/datasets/liveops_eval_cases.yaml`（24 条用例）、`evals/run_eval.py`、`tests/test_ai_eval_suite.py`，已合入 `main`（PR #13）。
- `[已验证]` **多 Agent 工作流加固（`chore/harden-agent-workflow`）**：`AGENTS.md`、`.agents/rules/auto-dev-workflow.md`、`.agents/agents/coder.md`、`.agents/agents/reviewer.md`、`scripts/pre_review_check.py`、`tests/test_pre_review_check.py`、`handover.md`（已通过 `uv run python scripts/pre_review_check.py` 与 `pre-commit run --all-files` 全部检查）。
- `[草稿]` **P2 PR-2D CI Eval 门禁与文档收尾（`chore/ci-eval-gate-and-p2-docs`）**：待在 `chore/harden-agent-workflow` 合并后恢复业务开发推进。

---

## Next Step（下次开局直接执行）

1. 合入当前分支 `chore/harden-agent-workflow` 至 `main`，同步本地主分支：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. 启动 P2 收官 **PR-2D**（`chore/ci-eval-gate-and-p2-docs`）：
   - 修改 `.github/workflows/ci_lint_and_unit.yml`：接入 `uv run --no-sync python evals/run_eval.py --mode offline --output-dir reports` 离线评测门禁并上传评测报告 Artifact。
   - 新增 `.github/workflows/eval_live_manual.yml`：提供 `workflow_dispatch` 手动触发的在线 LLM 评测工作流。
   - 更新 `AGENTS.md` 与 `README.md` 补齐语义层与 AI Eval 运行说明。
3. 提交评审前必须执行前置门禁脚本并附带完整汇总输出：
   ```powershell
   uv run python scripts/pre_review_check.py
   ```
