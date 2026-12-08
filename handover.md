# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照

- **主干最新基线**：`main` @ `3f218fa`（已合入 P0、P1 PR-1A~1D、P2 PR-2A~2D、多 Agent 工作流加固 PR #14 以及 P3 PR-3A/3B/3C；当前在 `test/multi-tenant-mcp-isolation-and-p3-docs` 分支推进 P3 收官 PR-3D）
- **生产 GCP 项目**：`<CHRONO_QUEST_PROD_GCP_PROJECT_ID>`（`asia-northeast1`，仅首款租户 `chrono_quest` 已上线，运行时通过 `GCP_PROJECT_ID` / GitHub Environment Secret 注入；第二款演练游戏 `aether_chronicle` 当前处于 `enabled: false` 离线演练状态，尚未创建真实独立 GCP 项目）

## 阶段产物清单与验证状态

- `[已验证]` **P1 数仓生产化与多租户隔离（PR-1A ~ PR-1D）**：`dim_games`、`dim_fx_rates`、`fct_game_events`、`insert_overwrite` 增量分区、SCD Type 2 快照、6 张 Mart 强契约、`games/chrono_quest/config.yaml` 与知识库迁移，已合入 `main` 并在生产环境实测 `dbt build --target prod` 220/220 PASS。
- `[已验证]` **P2 语义指标层、Agent/UI 集成、AI Eval 与 CI 门禁（PR-2A ~ PR-2D 及 PR #14 工作流加固）**：
  - `dbt_project/models/marts/metricflow_time_spine.sql`、`semantic_models.yml`、`metrics.yml`、`ai_demo/semantic_layer.py`（PR #11）、Agent/UI 语义与租户联动（PR #12）、24 条黄金评测集与 `evals/run_eval.py`（PR #13）、多 Agent 审阅与 `scripts/pre_review_check.py` 加固（PR #14）、以及 **PR-2D**（`ci_lint_and_unit.yml` 离线 Eval 门禁与 `eval_live_manual.yml` 手动在线评测），均已合入 `main`。
- `[已验证]` **P3 PR-3A 独立受控 MCP Server 核心（PR #16 `feat/mcp-server-core`）**：
  - 新增 `mcp_server/`（`__init__.py`、`__main__.py`、`server.py`、`audit.py`），暴露 6 个只读受控工具与 3 个非敏感资源（`liveops://tenant/config`、`liveops://semantic/metrics`、`liveops://dbt/schema`），支持 `stdio` / `streamable-http` 传输、`StderrAuditLogger`（仅写 `stderr`）、每会话 100 MB 预算隔离、`[SECURITY_VIOLATION]` 硬拦截与 PII 脱敏；扩展 `scripts/pre_review_check.py` 覆盖 `mcp_server/` 并通过 `tests/test_mcp_server.py`（含真实 `stdio` 子进程握手）。
- `[已验证]` **P3 PR-3B Agent MCP 适配器、Backend 切换与容器模板（PR #18 `feat/mcp-agent-adapter-and-docker`）**：
  - 新增 `ai_demo/mcp_client.py`（`McpToolAdapter`、`ToolExecutorProtocol`、`resolve_tool_backend`），在 `ai_demo/react_liveops_agent.py` 集成 `TOOL_BACKEND=local|mcp` 无缝切换与硬拦截，更新 `Dockerfile` 与 `docker-compose.yml`（新增 `--profile mcp` 独立 `mcp-server` 容器服务），提供 `.mcp.json.example` 客户端配置模板，并通过 `tests/test_mcp_agent_adapter.py` 离线全量测试。
- `[已验证]` **P3 PR-3C 多游戏变量透传与第二款游戏离线演练（PR #17 `feat/multi-tenant-onboarding-drill`）**：
  - `stg_events.sql`、`int_user_daily_summary.sql`、`mart_ai_player_churn_context.sql` 支持 `var('game_id', 'chrono_quest')`；`.github/workflows/ci_dbt_slim.yml`、`daily_liveops_report.yml`、`ci_lint_and_unit.yml` 完成跨游戏矩阵与多根目录校验；`infra/scripts/bootstrap_state_bucket.{ps1,sh}` 支持 `GAME_ID`；新增第二款演练游戏 `aether_chronicle`（`games/registry.yaml` `enabled: false`、`dbt_project/seeds/dim_games_seed.csv`、`games/aether_chronicle/`、`infra/terraform/games/aether_chronicle/`），已通过 `dbt parse --target ci --vars '{"game_id": "aether_chronicle"}'` 与离线单测。
- `[已验证]` **P3 PR-3D 跨租户隔离验证套件、接入手册与 P3 文档收尾（`test/multi-tenant-mcp-isolation-and-p3-docs`）**：
  - `tests/test_multi_tenant_isolation.py`：端到端离线验证 `chrono_quest` vs `aether_chronicle` 配置/阈值隔离、KB 零泄漏（覆盖 `LiveOpsToolkit` + `mcp_server` 内存会话 + `McpToolAdapter`）、`liveops://tenant/config` 资源隔离、System Prompt 注入、13.5% DAU 下跌阈值差异（`OK` vs `WARNING`）、`aether_chronicle` 安全护栏/100 MB 预算/PII 脱敏一致性、离线 AI Eval 回归与 CI/零敏感审计。
  - `docs/multi_game_onboarding.md`：落地日本区新游戏零代码侵入 5 步标准接入 Runbook 及 `aether_chronicle` 状态对照与精确激活命令。
  - `AGENTS.md`、`README.md`、`handover.md`：同步 P3 MCP 分层与多游戏接入演练文档，并通过 `uv run python scripts/pre_review_check.py`、`uv run ruff format --check .`、`uv run python evals/run_eval.py --mode offline --output-dir reports` 与 `uv run pre-commit run --all-files`。
- `[已编写未验证]` **`aether_chronicle` 真实云端 GCP 项目创建与在线 `terraform apply` / `dbt build --target prod`**：
  - `aether_chronicle` 已完成全部离线配置、Terraform `validate`、`dbt parse` 与跨租户隔离测试；因尚未创建第二套真实 GCP 项目，未执行在线 `terraform apply` 与生产 BigQuery 构建（故 `games/registry.yaml` 中保持 `enabled: false`）。同理，P2 `metricflow_time_spine` 在真实 `prod` BigQuery 的物化及在线 `eval_live_manual.yml` 需在具备真实云端凭证/API Key 时按需执行。

---

## Next Step（下次开局直接执行）

1. 合入当前 P3 收官分支 `test/multi-tenant-mcp-isolation-and-p3-docs` 至 `main`，并刷新本地主分支：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. （按需，在具备 `chrono_quest` 真实 GCP ADC 凭证与 `GCP_PROJECT_ID` 时）刷新 `chrono_quest` 生产数仓以物化 `metricflow_time_spine` 并同步最新 `prod/manifest.json` 至 GCS `dbt_artifacts` 桶：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude tag:raw_mock_seed
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   gcloud storage cp dbt_project/target/manifest.json "gs://$($env:GCP_PROJECT_ID)-chrono-quest-dbt-artifacts/prod/manifest.json"
   ```
   （可选）在 GitHub Actions 手动触发 [`.github/workflows/eval_live_manual.yml`](.github/workflows/eval_live_manual.yml)（`provider=gemini` 或 `deepseek`，`min_pass_rate=0.85`）验证在线 LLM 回归基线。
3. （如需正式上线第二款游戏 `aether_chronicle` 或接入新游戏 `<game_id>`）严格按 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 执行 Step 1 & Step 5：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"
   .\infra\scripts\bootstrap_state_bucket.ps1 -ProjectId $env:GCP_PROJECT_ID -GameId "aether_chronicle"
   terraform -chdir=infra/terraform/games/aether_chronicle init -backend-config="bucket=$($env:GCP_PROJECT_ID)-tfstate" -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/aether_chronicle apply
   # 配置 GitHub Environment `aether_chronicle` Secrets 并将 games/registry.yaml 与 dim_games_seed.csv 的 enabled 切换为 true 后执行首次 prod 构建：
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude resource_type:seed source:analytics_marts_ml+ --vars '{\"game_id\": \"aether_chronicle\"}'
   ```
