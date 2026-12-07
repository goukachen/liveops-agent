# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照

- **主干最新基线**：`main` @ `e8fe827`（已合入 P0、P1 PR-1A~1D、P2 PR-2A~2C 及多 Agent 工作流加固 PR #14）
- **生产 GCP 项目**：`<CHRONO_QUEST_PROD_GCP_PROJECT_ID>`（`asia-northeast1`，运行时通过 `GCP_PROJECT_ID` / GitHub Environment Secret 注入；待 P2 PR-2D 合入后按 Next Step 刷新 `metricflow_time_spine` 与最新 `prod/manifest.json`）

## 阶段产物清单与验证状态

- `[已验证]` **P1 数仓生产化与多租户隔离（PR-1A ~ PR-1D）**：`dim_games`、`dim_fx_rates`、`fct_game_events`、`insert_overwrite` 增量分区、SCD Type 2 快照、6 张 Mart 强契约、`games/chrono_quest/config.yaml` 与知识库迁移，已合并 `main` 并在生产环境实测 `dbt build --target prod` 220/220 PASS。
- `[已验证]` **P2 PR-2A 语义指标层**：`dbt_project/models/marts/metricflow_time_spine.sql`、`semantic_models.yml`、`metrics.yml`、`ai_demo/semantic_layer.py`，已合入 `main`（PR #11）。
- `[已验证]` **P2 PR-2B Agent/UI 语义与租户集成**：`ai_demo/react_liveops_agent.py`、`text_to_sql_demo.py`、`daily_report_agent.py`、`security_guardrails.py`、`app.py`、`Dockerfile`，已合入 `main`（PR #12）。
- `[已验证]` **P2 PR-2C AI Eval 评测引擎**：`evals/datasets/liveops_eval_cases.yaml`（24 条用例）、`evals/run_eval.py`、`tests/test_ai_eval_suite.py`，已合入 `main`（PR #13）。
- `[已验证]` **多 Agent 工作流加固（PR #14 `chore/harden-agent-workflow`）**：`AGENTS.md`、`.agents/rules/auto-dev-workflow.md`、`.agents/agents/coder.md`、`.agents/agents/reviewer.md`、`scripts/pre_review_check.py`、`tests/test_pre_review_check.py`、`handover.md`，已合入 `main`。
- `[已验证]` **P2 PR-2D CI Eval 门禁、手动在线评测与文档收尾（`chore/ci-eval-gate-and-p2-docs`）**：
  - `.github/workflows/ci_lint_and_unit.yml`：接入 `Run Offline AI Eval Suite`（`evals/run_eval.py --mode offline --output-dir reports`）与 `Upload Offline AI Eval Report`（`actions/upload-artifact@v4`，`retention-days: 14`）。
  - `.github/workflows/eval_live_manual.yml`：新增仅 `workflow_dispatch` 触发、最小权限 `contents: read` 的手动在线评测工作流（支持 `gemini`/`deepseek` 与 `min_pass_rate` 输入、上传 `reports/eval_report.*` 并写入 `$GITHUB_STEP_SUMMARY`）。
  - `AGENTS.md`、`README.md`、`handover.md`、`tests/test_ci_eval_workflows.py`：同步 P2 语义指标层、Agent/UI 集成及 AI Eval 门禁说明，已通过 `uv run python scripts/pre_review_check.py`、`uv run ruff format --check .`、`uv run pre-commit run --all-files` 与 `uv run python evals/run_eval.py --mode offline --output-dir reports`。

---

## Next Step（下次开局直接执行）

1. 合入当前 P2 收官分支 `chore/ci-eval-gate-and-p2-docs` 至 `main`，同步本地主分支：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. 刷新 `prod` 数仓以物化 `metricflow_time_spine` 并同步最新 `prod/manifest.json` 至 GCS `dbt_artifacts` 桶（需具备有效 GCP ADC 凭证及真实 `GCP_PROJECT_ID`）：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_GCP_PROJECT_ID>"
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude tag:raw_mock_seed
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   gcloud storage cp dbt_project/target/manifest.json "gs://$($env:GCP_PROJECT_ID)-chrono-quest-dbt-artifacts/prod/manifest.json"
   ```
   （可选）在 GitHub Actions 中手动触发 [`.github/workflows/eval_live_manual.yml`](.github/workflows/eval_live_manual.yml)（`provider=gemini` 或 `deepseek`，`min_pass_rate=0.85`）验证在线 LLM 回归基线。
3. 启动 **P3（MCP Server 分层与多游戏接入演练）**：基于最新 `main` 切出独立功能分支并遵循 `AGENTS.md` 与 `.agents/rules/auto-dev-workflow.md` 推进：
   ```powershell
   git checkout -b feat/mcp-server-and-multi-game-onboarding main
   ```
