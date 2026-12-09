# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照

- **主干最新基线**：`main` @ `3cddf96`（已合入 P0、P1 PR-1A~1D、P2 PR-2A~2D、多 Agent 工作流加固 PR #14、P3 PR-3A~3D，以及 P4 PR-4A / `fix/llm-report-timeout` / PR-4B / PR-4C；当前在 `docs/p4-production-runbook-and-showcase` 分支推进 P4 收官 PR-4D）
- **生产 GCP 项目**：`<CHRONO_QUEST_PROD_GCP_PROJECT_ID>`（`asia-northeast1`，首款租户 `chrono_quest` 已上线且每日巡检 + Discord 告警 + HITL KB PR 闭环实测跑通，运行时通过 `GCP_PROJECT_ID` / GitHub Environment Secret 注入；第二款演练游戏 `aether_chronicle` 当前处于 `enabled: false` 离线演练状态，尚未创建真实独立 GCP 项目）

## 阶段产物清单与验证状态

- `[已验证]` **P1 数仓生产化与多租户隔离（PR-1A ~ PR-1D）**：`dim_games`、`dim_fx_rates`、`fct_game_events`、`insert_overwrite` 增量分区、SCD Type 2 快照、6 张 Mart 强契约、`games/chrono_quest/config.yaml` 与知识库迁移，已合入 `main` 并在生产环境实测 `dbt build --target prod` 220/220 PASS。
- `[已验证]` **P2 语义指标层、Agent/UI 集成、AI Eval 与 CI 门禁（PR-2A ~ PR-2D 及 PR #14 工作流加固）**：
  - `dbt_project/models/marts/metricflow_time_spine.sql`、`semantic_models.yml`、`metrics.yml`、`ai_demo/semantic_layer.py`（PR #11）、Agent/UI 语义与租户联动（PR #12）、24 条黄金评测集与 `evals/run_eval.py`（PR #13）、多 Agent 审阅与 `scripts/pre_review_check.py` 加固（PR #14）、以及 **PR-2D**（`ci_lint_and_unit.yml` 离线 Eval 门禁与 `eval_live_manual.yml` 手动在线评测），均已合入 `main`。
- `[已验证]` **P3 独立受控 MCP Server、跨租户隔离演练与文档收尾（PR-3A ~ PR-3D，PR #16 ~ #19）**：
  - `mcp_server/`（6 只读工具 + 3 非敏感资源、`stdio` / `streamable-http`、`StderrAuditLogger`、每会话 100 MB 预算隔离）、`ai_demo/mcp_client.py`（`TOOL_BACKEND=local|mcp`）与 Docker Compose `--profile mcp`；
  - dbt `var('game_id')` 透传、第二款演练游戏 `aether_chronicle`（`enabled: false`）、`tests/test_multi_tenant_isolation.py` 跨租户隔离套件与 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 5 步接入 Runbook，均已合入 `main`。
- `[已验证]` **P4 PR-4A 多渠道主动巡检告警推送与长日报超时修复（PR #20 `feat/liveops-alert-notifier` + PR #21 `fix/llm-report-timeout`）**：
  - 新增 `ai_demo/notifier.py`（零新增依赖，支持 Slack Block Kit / Discord Embed / Microsoft Teams Adaptive Card v1.4 / Generic JSON，全字段强制 `mask_pii_data()` 脱敏、HTTPS + 反 SSRF + 禁用 3xx 重定向、未配置静默跳过与异常脱敏降级）；在 `ai_demo/daily_report_agent.py` 的 `CRITICAL` 鲜度拦截与常规 `Step D` 后接入 `Step E` 推送，并在 `.github/workflows/daily_liveops_report.yml` 透传 `ALERT_WEBHOOK_URL` / `ALERT_CHANNEL`。
  - 在 `ai_demo/text_to_sql_demo.py` 与 `ai_demo/daily_report_agent.py` 支持可配置 LLM 超时（默认短查询 `20s`，日次长日报 `90s`，Drill-Down / KB 洞察 `45s`，支持 `LLM_TIMEOUT_SECONDS` / `DAILY_REPORT_LLM_TIMEOUT_SECONDS` 覆盖）。已在真实 `chrono_quest` GitHub Actions 环境跑通每日巡检、Discord 告警推送与 HITL KB PR（PR #22）。
- `[已验证]` **P4 PR-4B 日本区 Cloud Run 生产托管 IaC 与 OIDC 自动部署流（PR #23 `feat/cloud-run-terraform-deploy`）**：
  - 在 `infra/terraform/modules/game_project/` 与 `chrono_quest` / `aether_chronicle` 根目录新增默认 `enable_cloud_run = false` 的可选开关；开启后按需创建东京 Artifact Registry、东京 Secret Manager 密钥槽位（无明文值）、内网 `liveops-mcp-server`（`INGRESS_TRAFFIC_INTERNAL_ONLY`）、IAM 鉴权 `liveops-agent-ui`（严禁 `allUsers`、`min_instance_count = 0`）与最小权限 `cloud-run-deployer` SA；新增 `.github/workflows/deploy_cloud_run.yml` 与 `tests/test_cloud_run_terraform.py`，通过 `terraform fmt`/`validate` 与 Checkov（开关双态 0 failed）。
- `[已验证]` **P4 PR-4C 结构化可观测性与 Streamlit UI FinOps 面板（PR #25 `feat/observability-and-finops-dashboard`）**：
  - 新增 `ai_demo/observability.py`（线程安全、按 `game_id` 隔离的脱敏 JSONL 遥测存储，兼容本地 `local_ai_workspace/` 与 GCS `ai_workspace`，提供 24h 聚合指标）；在 `ai_demo/react_liveops_agent.py` 无副作用接入遥测与 `SecurityViolationError` 拦截计数；在 `ai_demo/app.py` 侧边栏显示激活租户与 `Tool Backend: local|mcp`，并在主页面新增「FinOps 与可观测性」折叠面板（预算进度条、24h 健康度指标与最近一次工具 Trace 摘要）；新增 `tests/test_observability.py`（含 32 并发写入与 Streamlit `AppTest`），全量离线 `pytest` 达 **388 passed**。
- `[已验证]` **P4 PR-4D 生产托管 Runbook 与 P4 文档收尾（`docs/p4-production-runbook-and-showcase`）**：
  - 新增 [`docs/cloud_run_deployment.md`](docs/cloud_run_deployment.md)（Terraform `enable_cloud_run = true`、Secret Manager 密钥写入、OIDC 部署流、`gcloud run services proxy` IAM 隧道访问与多渠道告警接入 Runbook）；同步更新 [`AGENTS.md`](AGENTS.md)、[`README.md`](README.md) 与 [`handover.md`](handover.md)，并通过 `scripts/pre_review_check.py`、`evals/run_eval.py --mode offline` 与 `pre-commit run --all-files`。
- `[已编写未验证]` **真实云端开启 `enable_cloud_run = true` 执行 `terraform apply` 与 `deploy_cloud_run.yml`、以及 `aether_chronicle` 真实云端 GCP 项目上线**：
  - Cloud Run v2 模块与 OIDC 部署流已完成全部离线 `terraform validate`、Checkov 双态扫描与单元测试，默认 `enable_cloud_run = false` 保证零破坏性，待按需在真实 `chrono_quest` GCP 项目中开启验证；`aether_chronicle` 同理维持 `enabled: false` 离线演练状态，待具备第二套真实 GCP 项目时按 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 激活。

---

## Next Step（下次开局直接执行）

1. 合入当前 P4 收官分支 `docs/p4-production-runbook-and-showcase` 至 `main`，并刷新本地主分支：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. （按需，在真实 `chrono_quest` GCP 项目中启用日本区 Cloud Run 生产托管）按 [`docs/cloud_run_deployment.md`](docs/cloud_run_deployment.md) 执行：
   ```powershell
   # 1. 在 infra/terraform/games/chrono_quest/terraform.tfvars 设置 enable_cloud_run = true 后应用
   $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
   terraform -chdir=infra/terraform/games/chrono_quest init -backend-config="bucket=$($env:GCP_PROJECT_ID)-tfstate" -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/chrono_quest apply

   # 2. 向 Secret Manager 写入 LLM Key 版本并配置 GitHub Environment Secret `GCP_DEPLOY_SERVICE_ACCOUNT`
   # 3. 手动触发 .github/workflows/deploy_cloud_run.yml，随后本地通过 IAM 代理访问 UI：
   gcloud run services proxy liveops-agent-ui --region=asia-northeast1 --project="$env:GCP_PROJECT_ID" --port=8080
   ```
3. （按需，在具备 `chrono_quest` 真实 GCP ADC 凭证时）刷新 `chrono_quest` 生产数仓并同步最新 `prod/manifest.json` 至 GCS `dbt_artifacts` 桶（供 Slim CI `--defer` 使用）：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude tag:raw_mock_seed
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   gcloud storage cp dbt_project/target/manifest.json "gs://$($env:GCP_PROJECT_ID)-chrono-quest-dbt-artifacts/prod/manifest.json"
   ```
4. （如需正式上线第二款游戏 `aether_chronicle` 或接入新游戏 `<game_id>`）严格按 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 执行 Step 1 & Step 5：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"
   .\infra\scripts\bootstrap_state_bucket.ps1 -ProjectId $env:GCP_PROJECT_ID -GameId "aether_chronicle"
   terraform -chdir=infra/terraform/games/aether_chronicle init -backend-config="bucket=$($env:GCP_PROJECT_ID)-tfstate" -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/aether_chronicle apply
   ```
