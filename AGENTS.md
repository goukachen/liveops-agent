# AGENTS.md - LiveOps Agent 多游戏云原生 ELT 与 AI 数据治理平台

## 0. L0 不可变红线（Highest Priority）
以下规则具有最高优先级，在任何长对话、重构或紧急修复中均**不可绕过、不可降级**：
1. **严禁直推主干**：严禁在 `main` 或 `master` 分支直接修改、提交或执行 `git push`；所有变更必须在独立语义化功能分支推进。
2. **代码变更必经审阅**：凡涉及 `dbt_project/models/`、`dbt_project/snapshots/`、`dbt_project/tests/`、`infra/terraform/`、`ai_demo/`、`mcp_server/`、`scripts/`、`evals/`、`src/` 等代码或配置逻辑变更，必须走独立分支与 `@reviewer` 独立审阅闭环。
3. **2 轮 Review-Fix 熔断**：`@reviewer` 打回 → `@coder` 修复 → 复审循环**最多重试 2 轮**；超过 2 轮仍未通过必须立即停止，向用户汇报完整卡点与分支状态。
4. **推送权限与前置门禁**：`@reviewer` 严禁执行 `git push`，仅负责审阅通过后的本地 Conventional Commits 提交；功能分支推送由主控在审阅通过且前置门禁脚本（`scripts/pre_review_check.py`）`exit_code == 0` 后执行（本仓库已授权主控在审阅通过后自动推送**功能分支**，但仍严禁直推 `main`/`master`）。

## 1. 项目背景与目标
本项目（`liveops-agent`）为面向多游戏运营（LiveOps）的端到端云原生 ELT 与生成式 AI（受控 ReAct Agent / RAG / Text-to-SQL）数据治理平台，由 v1 单游戏版本 `chrono-quest-data-platform` 演进而来。架构面向日本区（`asia-northeast1`）采用「每游戏独立 GCP 项目」隔离模式，首款接入租户为跨平台手游《Chrono Quest》（`chrono_quest`）。
- **核心技术栈**: Terraform (GCP), BigQuery, BigQuery ML, dbt-bigquery, uv (`pyproject.toml` + `uv.lock`), pre-commit (`ruff` / `sqlfluff` / `tflint` / `checkov` / `gitleaks`), Docker Compose, GitHub Actions
- **业务目标**: 清洗多源游戏埋点、支付流水与客服工单，实施自动化数据质量门禁（Data Quality Gate），并产出面向 BI 看板、BigQuery ML 预测与 LLM 流失预警/客诉分析的语义宽表。

## 2. 目录结构规范
- `games/`: 多租户游戏注册与隔离配置目录，包含非敏感游戏注册表 `games/registry.yaml` 与各游戏租户专属目录 `games/<game_id>/`（存放非敏感业务配置 `games/<game_id>/config.yaml` 与租户隔离知识库 `games/<game_id>/knowledge_base/`，如 `games/chrono_quest/`）。
- `infra/terraform/modules/game_project/`: 可复用的单游戏 GCP 基础设施 Terraform 模块（3 个 GCS Bucket、BigQuery 4 层数据集、最小权限 SA 与 GitHub OIDC WIF，以及默认关闭 `enable_cloud_run = false` 的可选 Cloud Run v2 双服务、Artifact Registry、日本区 Secret Manager 密钥槽位与最小权限 `cloud-run-deployer` SA）。
- `infra/terraform/games/<game_id>/`: 各游戏租户独立的 Terraform 根配置目录（如 `infra/terraform/games/chrono_quest/`，使用远端 GCS state backend）。
- `infra/scripts/`: 基础设施冷启动与运维辅助脚本（如 `bootstrap_state_bucket.sh` / `.ps1`）。
- `dbt_project/profiles/profiles.yml`: dbt BigQuery 环境隔离配置文件（通过 ADC / OIDC 环境变量驱动 `dev` / `ci` / `prod`）。
- `dbt_project/seeds/`: 存放原始模拟数据（`raw_*.csv`，标记 `tag:raw_mock_seed`）与静态参考维表种子（`dim_games_seed.csv`、`dim_fx_rates_seed.csv`，标记 `tag:reference_seed`）。
- `dbt_project/models/staging/`: 1:1 源表清洗层（前缀 `stg_`），仅做字段重命名、时区转换（统一转为 JST `Asia/Tokyo`）、测试账号过滤与基于 `dim_fx_rates` 的动态货币汇率换算。
- `dbt_project/models/intermediate/`: 业务领域聚合层（前缀 `int_`），处理玩家日活、LTV 累计与多表粒度对齐。
- `dbt_project/models/marts/`: 最终交付层（维表 `dim_games` / `dim_fx_rates`、统一增量事件表 `fct_game_events` 与 `fct_*` 面向 BI，`mart_ai_*` 面向生成式 AI / RAG，`mart_ml_*` 面向 BigQuery ML 预测输出；并包含 dbt 语义指标层 `metricflow_time_spine.sql`、`semantic_models.yml` 与 `metrics.yml`；核心 Mart 与时间维表启用 `contract: {enforced: true}`）。
- `dbt_project/snapshots/`: SCD Type 2 历史慢变维快照层（`snap_users`、`snap_cs_tickets`，采用 `check` 策略追踪状态/属性变更）。
- `dbt_project/tests/`: 自定义单测 SQL（如金额非负校验、汇率正值校验、排名与概率范围校验）。
- `ai_demo/`: 多租户配置与知识库解析器（`tenant_config.py`，由 `GAME_ID` 驱动）、轻量级语义指标目录加载器（`semantic_layer.py`）、MCP 客户端适配器（`mcp_client.py`，支持 `TOOL_BACKEND=local|mcp`）、多渠道脱敏告警通知引擎（`notifier.py`，支持 Slack/Discord/Teams/Generic）、线程安全可观测性遥测存储（`observability.py`，兼容本地与 GCS `ai_workspace`）、Streamlit UI（含租户/后端状态与 FinOps 监控面板）、受控 ReAct Agent、Text-to-SQL、日次巡检代理与安全护栏模块。
- `mcp_server/`: 独立只读受控 MCP Server 层（`server.py`、`audit.py`、`__main__.py`），暴露 6 个只读工具与 3 个非敏感资源，支持 `stdio` / `streamable-http` 传输、每会话 100 MB 预算隔离、PII 脱敏与 `stderr` 结构化审计。
- `evals/`: AI 质量与安全红队评测套件（多语言黄金评测集 `evals/datasets/liveops_eval_cases.yaml` 与离线/在线双模评测引擎 `evals/run_eval.py`）。
- `scripts/`: 外部市场幂等采集、模拟数据生成与每日续写（`generate_synthetic_game_data.py`、`simulate_daily_game_data.py`、`simulation_engine.py`，仅限 `games/<game_id>/config.yaml` 中 `simulation.enabled: true` 的演示游戏）、BigQuery ML 训练打分、CI 临时数据集清理与本地审阅前置门禁脚本（`pre_review_check.py`）。
- `docs/`: 工程文档与运维 Runbook 目录（包含日本区新游戏零代码侵入接入 Runbook `docs/multi_game_onboarding.md`、Cloud Run 生产托管与告警接入 Runbook `docs/cloud_run_deployment.md` 与质量验证截图 `docs/images/`）。
- `handover.md`: 跨会话工程交接记录（显式标注产物验证状态与可执行 `Next Step`）。
- `tests/`: 离线 `pytest` 单元测试与跨租户隔离验证套件。
- `docker-compose.yml`: 本地容器化编排配置（`agent-ui`、按需执行的 `--profile mcp` 独立 MCP 服务与 `--profile dbt` 服务）。
- `.github/workflows/`: CI/CD 自动化工作流（静态检查/单测/离线 AI Eval 门禁 `ci_lint_and_unit.yml`、手动触发在线 LLM 评测 `eval_live_manual.yml`、dbt Slim CI + LLM SQL 治理审查 `ci_dbt_slim.yml`、CI 临时数据集清理 `ci_dbt_cleanup.yml`、日次自主巡检与主动告警推送 `daily_liveops_report.yml`、手动无密钥 OIDC Cloud Run 部署 `deploy_cloud_run.yml`）。

## 3. 环境隔离约定（dev / ci / prod）
- **`dev`（本地开发）**: 游戏项目内隔离数据集为 `dev_<DBT_USER>_staging` / `dev_<DBT_USER>_analytics_marts`（由 `DBT_USER` 环境变量区分，默认 `local`），身份为开发者本地 ADC（Application Default Credentials），`maximum_bytes_billed` = `5 GB`（`5368709120` 字节）。
- **`ci`（PR Slim CI）**: 游戏项目内临时数据集为 `ci_pr_<PR号>_staging` / `ci_pr_<PR号>_analytics_marts`（由 `DBT_PR_NUMBER` 环境变量区分），身份为 `dbt-ci` SA（通过 GitHub OIDC WIF 无密钥认证），`maximum_bytes_billed` = `1 GB`（`1073741824` 字节）；PR 关闭即删，并每日定时清理超过 `72h` 的残留数据集。
- **`prod`（生产环境）**: 游戏项目内生产数据集为 `staging` / `analytics_marts`，身份为 `dbt-runner` SA（通过 GitHub OIDC WIF 无密钥认证）。
- **`raw` 与 `seeds` 权限边界**: `raw_game_ops` / `raw_market` 只存在于 `prod`；`dev` 和 `ci` 只读 `prod` 的 `raw` 数据，且原始模拟种子（`tag:raw_mock_seed`）仅在 `dev` 或新项目冷启动时按需加载（CI 默认使用 `--exclude tag:raw_mock_seed`，跳过模拟原始种子但保留 `dim_games_seed` / `dim_fx_rates_seed` 等 `reference_seed` 构建）。
- **`generate_schema_name` 路由规则**: `dbt_project/macros/generate_schema_name.sql` 在 `target.name == 'prod'` 时直接使用自定义 schema（`snapshots/` 在 `prod` 指向 `staging`）；其他 target（`dev` / `ci`）统一使用 `<target.schema>_<custom_schema_name>`（未配置自定义 schema 时回退为 `target.schema`，如 `snapshots/` 路由至 `<target.schema>_snapshots`）。

## 4. 强制数据治理规则 (Data Governance Rules)
1. **命名与 SQL 规范**:
   - 全部使用小写蛇形命名法（`snake_case`）；CTE 结构清晰，禁止使用 `SELECT *`（Staging 层源表引入除外）。
   - 时间戳字段统一命名为 `*_at_jst`（转换为 `DATETIME` 或 `TIMESTAMP` 的日本标准时间）。
2. **数据质量门禁 (dbt tests)**:
   - 每个 `schema.yml` 必须为所有主键配置 `unique` 和 `not_null` 测试。
   - 枚举字段（如 `platform`, `currency`, `ticket_category`）必须配置 `accepted_values` 测试。
3. **面向 AI/LLM 的元数据规范**:
   - 所有 `models/marts/` 下的模型与字段，必须在 `schema.yml` 中提供**日英双语 `description`**，明确定义业务计算口径（供 Text-to-SQL 和数据目录检索）。
4. **安全与合规 (Security & Privacy)**:
   - 禁止在代码中硬编码 GCP Project ID 或密钥 JSON，统一使用环境变量或 ADC（Application Default Credentials）。
   - `mart_ai_*` 表严禁暴露玩家真实邮箱或支付卡号等 PII（个人敏感信息），必须做脱敏或仅保留 `user_id`。
   - `games/registry.yaml` 与 `games/<game_id>/config.yaml` 等配置文件严禁包含 GCP Project ID、WIF Provider、Service Account 或任何密钥（环境敏感信息统一由 GitHub Environment / Secret Manager 注入）。
