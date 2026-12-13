# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照

- **主干最新基线**：`main` @ `4ccd1ae`（已合入 P0~P4 全部阶段、Phase 1 PR #29 与 Phase 2 PR #30；当前在 `feat/p2-token-telemetry-and-eval-grounding` 分支推进 Phase 3）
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
- `[已验证]` **Phase 1 P0 稳定性、鉴权与安全底座加固（PR #29 `fix/p0-resilience-security-hardening`，已合入 `main` @ `dfdf9eb`）**：
  - SQL 校验错误分级拆分（`SqlSecurityError` 立即触发 `SecurityViolationError` 熔断，`SqlValidationError` 允许模型自愈重试最多 2 次）与 `LiveOpsToolkit.dispatch()` 统一脱敏异常兜底；
  - 全链路 `AgentBudget.deadline_seconds`（45s）硬超时与 BigQuery `job_timeout_ms` / `result(timeout=...)`、确定性日文超时降级摘要、`<untrusted_tool_data>` 间接 Prompt 注入隔离与闭合标签中和、跨境 Fallback 开关（`allow_external_llm_fallback` + `ALLOW_EXTERNAL_LLM_FALLBACK`）；
  - `McpToolAdapter` Cloud Run OIDC ID Token / `MCP_AUTH_TOKEN` Bearer 鉴权与 `read_timeout_seconds` 剩余预算封顶；`mcp_server` LRU+TTL 会话淘汰、进程级 1 小时全局字节上限、BigQuery 超时与可选 HTTP Bearer 鉴权中间件；
  - `mask_pii_data` 新增 Luhn 校验支付卡号（PAN -> `[MASKED_CARD]`）掩码；Streamlit UI `_resolve_authenticated_actor()`（IAP `X-Goog-Authenticated-User-Email` + `ACTOR_ROLE_MAP` + `REQUIRE_AUTH_HEADER`）及 Terraform 原生 Cloud Run IAP 可选资源（`enable_iap = false` 默认关闭）。
- `[已验证]` **Phase 2 P1 成本、延迟、上下文瘦身与 Phase 1 遗留加固（PR #30 `feat/p1-context-trimming-and-routing`，已合入 `main` @ `4ccd1ae`）**：
  - **`get_dbt_schema` 按表裁剪**：`LiveOpsToolkit`、`TOOL_DEFINITIONS` 与 `mcp_server` 均新增可选 `table_names`（上限 8，过 `_VALID_IDENT_RE` 校验），空参数返回 <25% 体积的精简表目录（表名 + 双语描述 + 主键 + JST 时间列），传入表名仅返回目标表完整列定义与 `unknown_tables`/`available_tables`；
  - **`search_internal_knowledge` 禁止全文倾倒**：空查询或 0 命中时仅返回可用文档标题列表与提示，命中时返回 Top-3 段并设单段/记忆 4000 字符上限，MCP 服务端与本地共用同一核心逻辑；
  - **LLM SDK 客户端复用与 Token 预算保护**：`_step_gemini` / `_step_deepseek` 模块级线程安全缓存（按 key/base_url 键控并支持 `_reset_llm_client_cache()`）配合每请求 timeout 覆盖；`AgentBudget` 新增 `input_tokens_used` / `output_tokens_used` / `max_input_tokens`（默认 `80_000`，`AGENT_MAX_INPUT_TOKENS` 可调），超限停止工具循环并进入最终合成；
  - **确定性语义指标轻量路由**：新增 `_try_route_deterministic_metric()`（受 `ENABLE_DETERMINISTIC_ROUTING` 控制），对无多跳关键词/无附件的单一指标查询注入 `### Deterministic Metric Route` 并将 `max_steps` 收紧至 `min(max_steps, 3)`，同时保留全部 `validate_read_only_sql` 与安全护栏；
  - **Phase 1 遗留小修**：`BearerTokenAuthMiddleware` 使用 UTF-8 bytes 执行 `hmac.compare_digest` 防止非 ASCII 头 500；`ai_demo/app.py` 与 Terraform `enable_iap` 新增 `TRUST_IAP_HEADERS` 开关防止非 IAP 反代伪造身份头。已通过全量离线门禁与 PR #30 合入；真实在线 LLM Token/Cloud Run IAP 行为待部署实测。
- `[已编写未验证]` **Phase 3 P2 可观测性与评测门禁闭环（`feat/p2-token-telemetry-and-eval-grounding`）**：
  - **结构化 Token/Cost/Trace 遥测与 FinOps 看板**：`ai_demo/observability.py` 扩展 `AgentRunTelemetry`（`trace_id`、`input_tokens`、`output_tokens`、`llm_steps`、`failure_category`，全字段 PII 脱敏并保持历史 JSONL 100% 向后兼容 + `from_dict()` 拒绝负数）与 `ObservabilitySummary`（`total_input_tokens`、`total_output_tokens`、`estimated_llm_cost_usd`），新增纯参考单价估算函数 `estimate_llm_cost_usd()`；`run_react_agent()` 与 Streamlit Fast Mode 全面追踪 `trace_id`、`llm_steps` 及 `failure_category`（`""` / `timeout` / `security_violation` / `provider_error`），并在 UI FinOps 面板新增 24h Token/USD 估算指标卡与助手回答底部 `Trace ID` 排障标注；
  - **Numeric Grounding Scorer、故障注入与分级评测**：`evals/run_eval.py` 新增确定性 `score_numeric_grounding()`（支持千分位、货币、小数/百分比等价与舍入容差，跳过日期/关卡编号/步骤号/HTTP 状态码/天数窗口），`evals/datasets/liveops_eval_cases.yaml` 扩充至 **29 条**黄金用例（新增 SQL 漏前缀自愈、Deadline 超时降级与客服工单间接 Prompt 注入隔离），并支持 `--tier {full,smoke}`（精选 **15 条**全类别跨语言核心用例，同步接入 `.github/workflows/eval_live_manual.yml` 可选 `tier` 输入）与 `tests/test_p2_telemetry_and_eval.py`。
- `[已编写未验证]` **真实云端开启 `enable_cloud_run = true` / `enable_iap = true` 执行 `terraform apply` 与 `deploy_cloud_run.yml`、以及 `aether_chronicle` 真实云端 GCP 项目上线**：
  - Cloud Run v2 模块与 OIDC 部署流已完成全部离线 `terraform validate`、Checkov 双态扫描与单元测试，默认 `enable_cloud_run = false` 保证零破坏性，待按需在真实 `chrono_quest` GCP 项目中开启验证；`aether_chronicle` 同理维持 `enabled: false` 离线演练状态，待具备第二套真实 GCP 项目时按 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 激活。

---

## Next Step（下次开局直接执行）

1. 完成当前 Phase 3 分支 `feat/p2-token-telemetry-and-eval-grounding` 的 `@reviewer` 审阅与合入后，按需在真实环境执行低成本回归与部署验证：
   ```powershell
   $env:GCP_PROJECT_ID = "ci-dummy-project"
   $env:GEMINI_API_KEY = "<YOUR_GEMINI_API_KEY>"
   uv run python evals/run_eval.py --mode live --tier smoke --provider gemini --min-pass-rate 0.85
   ```
2. （按需，在真实 `chrono_quest` GCP 项目中启用日本区 Cloud Run + 原生 IAP 托管）按 [`docs/cloud_run_deployment.md`](docs/cloud_run_deployment.md) 在 `infra/terraform/games/chrono_quest/terraform.tfvars` 开启 `enable_cloud_run = true`、`enable_iap = true` 后执行 `terraform apply` 与 `.github/workflows/deploy_cloud_run.yml`。
3. （按需，在具备 `chrono_quest` 真实 GCP ADC 凭证时）刷新 `chrono_quest` 生产数仓并同步最新 `prod/manifest.json` 至 GCS `dbt_artifacts` 桶（供 Slim CI `--defer` 使用）：
   ```powershell
   $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude tag:raw_mock_seed
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   gcloud storage cp dbt_project/target/manifest.json "gs://$($env:GCP_PROJECT_ID)-chrono-quest-dbt-artifacts/prod/manifest.json"
   ```
