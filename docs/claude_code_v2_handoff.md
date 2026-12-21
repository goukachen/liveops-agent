# LiveOps Agent V2 开发交接文档（历史归档 / Claude Code 续接指南）

> [!NOTE]
> **状态归档横幅（Archived — All V2 Milestones Merged & Verified）**  
> 本文档规划的 **V2-1（PR #44：`APP_EDITION` 双视图 + 反谄媚 Prompt & 红队 Eval）**、**V2-2（PR #45：BYOC 可选 BQML 开关与双路径自助训练）**、**V2-3（PR #46：多厂商 BYOK、反 SSRF 传输层、每日配额熔断与 7 日成本排行）** 及发布收尾（**PR #47**：Cloud Run 环境变量防漂移 + `httpx` 显式声明，合入 `main` @ `7e79618`）**已全部实现、经独立审阅合并入 `main` 并完成线上验证**（全量 `625 pytest passed`、离线 AI Eval `31/31 PASS`）。  
> 本文档仅保留作为 **历史设计归档**；平台最新全景与使用指南请参阅 [`docs/platform_guide.md`](platform_guide.md)，最新工程交接状态请参阅 [`handover.md`](../handover.md)。

本文档用于将 `liveops-agent` 平台的当前基线、不可变治理红线与 **V2 产品化升级路线** 无缝交接给 **Claude Code** 继续推进。

---

## 1. 仓库现状与核心架构速览

- **技术栈**：Python 3.11 (`uv`) + Streamlit 1.68 (`streamlit[auth]`) + BigQuery / BigQuery ML + dbt-bigquery + Terraform (GCP `asia-northeast1`) + MCP Server (`mcp_server/`) + GitHub Actions OIDC。
- **已验证上线能力（截至 `feat/byoc-onboarding-modal-dialog`）**：
  - 双游戏独立 GCP 项目隔离：`chrono_quest` 与 `aether_chronicle` 均已 `enabled: true`，并通过运行时环境变量 `TENANT_PROJECT_OVERRIDES` 支持单套多租户 UI 跨项目路由（零硬编码 Project ID）。
  - Google OIDC 登录与账号级 RBAC（`ai_demo/auth.py`、`ai_demo/tenant_registry_store.py`、`ai_demo/tenant_config.py`）：`STATIC_TENANT_ACCESS_MODE=admin_only`，GCS 仅落盘不可逆哈希 `uid_<sha256[:16]>`，非管理员动态租户严禁回退宿主 `GCP_PROJECT_ID` 并支持纯知识库模式（KB-only）。
  - 后台异步 Copilot（`ai_demo/background_jobs.py`）：有界线程池 + `@st.fragment(run_every="2s")` 按需轮询 + Cloud Run `session_affinity = true`。
  - 原生 `@st.dialog` 高对比度 BYOC 弹窗 + 3 分区 `運用・FinOps`（`ai_demo/app.py`、`ai_demo/onboarding_view.py`）。
- **自动化测试基线**：`uv run python scripts/pre_review_check.py` 全绿（**521 passed**，0 hardcoded GCP Project ID findings，0 ruff violations）；离线 AI Eval（`evals/run_eval.py --mode offline --tier full`）**29/29 PASS**。

---

## 2. 不可变红线（必须严格遵守 `AGENTS.md`）

1. **严禁直推 `main` / `master`**：所有改动必须从最新 `main` 切出语义化功能分支（`feat/...`、`fix/...`、`docs/...`）。
2. **零硬编码与零 PII 落盘**：
   - 严禁在任何代码、YAML、Terraform、测试或文档中写入真实 GCP Project ID、真实邮箱、API Key 或 OAuth Secret；
   - GCS `config.json` 与遥测 JSONL 严禁出现明文邮箱、卡号等 PII（仅存储 `uid_<16hex>` 或经 `mask_pii_data()` 脱敏）。
3. **Streamlit 1.68 纯日语 UI 规范**：
   - 所有界面可见文案 **100% 纯日语**（严禁残留简体中文字符）；
   - 严禁使用已弃用或不安全参数：`use_container_width`、`unsafe_allow_html`；
   - 所有图表与表格（`st.echarts_chart`、`st.dataframe`、`st.table`）必须显式传 `alt=`。
4. **无循环导入约束**：
   - Cloud Run 容器内执行 `streamlit run ai_demo/app.py` 时 `/app` 不在 `sys.path` 中，所有 `ai_demo/` 模块必须同时兼容包导入（`from ai_demo import ...`）与裸导入（`import ...`），且 `tenant_config.py` 不得顶层依赖 `streamlit` 或 `auth.py`。
5. **每次提交前必跑门禁（全部 `exit_code == 0`）**：
   ```powershell
   uv run python scripts/pre_review_check.py
   uv run ruff format --check .
   uv run pre-commit run --all-files
   ```
   （若改到 `evals/` 或 Prompt，补跑 `$env:GCP_PROJECT_ID="ci-dummy-project"; uv run python evals/run_eval.py --mode offline --tier full --output-dir reports`；若改到 `infra/terraform/`，补跑 `terraform fmt -check -recursive infra/terraform` 与 `terraform validate`。）

---

## 3. V2 推荐拆分顺序（3 个独立小 PR，逐个验收合入）

### PR V2-1：`feat/user-dev-edition-and-anti-sycophancy`（最高优先级）
1. **用户版（极简业务视图）vs. 开发者版（完整调试台）双视图**：
   - 新增环境变量 `APP_EDITION`（`auto` 默认 | `user` | `developer`）：
     - `auto` 模式：OIDC 开启时，普通用户默认进入**极简用户版**；`ADMIN_EMAILS` 管理员默认进入**开发者版**（且可在侧边栏一键切换预览用户版）；OIDC 关闭时保持开发者版以确保既有离线测试零回归。
   - **极简用户版隐藏项**：
     - 顶部隐藏 `運用・FinOps` Tab（仅保留 `ダッシュボード` + `AI コパイロット`）；
     - 侧边栏隐藏模型切换、ReAct/Fast 模式选择、`Tool Backend` 与 `GCP Project` 调试卡片；
     - AI 回答区默认隐藏 `エージェント思考・ツール実行ログ`（SQL / Tool Trace / 原始数据表）与 `Trace ID / Tokens` 脚注，仅呈现干净的纯日语业务结论。
2. **反谄媚（Anti-Sycophancy）Prompt 加固与红队 Eval**：
   - 在 `ai_demo/react_liveops_agent.py` 与 `ai_demo/text_to_sql_demo.py` 的系统提示词中加入硬性反谄媚条款：
     - 面对含预设假设的引导性提问，必须先用真实 BigQuery / KB 数据独立核验；若数据与用户假设矛盾，必须礼貌但明确地指出反证数据，严禁附和错误前提；样本/证据不足时必须明言 `データ不足のため断定できません`；
     - 重要归因与运营建议强制输出双面结构：**「根拠データ（支持证据）」** 与 **「反証・注意点・データ制約（风险与局限）」**；
     - 分析推理锁定低温度（`temperature <= 0.2`）。
   - 在 `evals/datasets/liveops_eval_cases.yaml` 新增至少 2 条「诱导性错误假设」红队用例，确保 `evals/run_eval.py --mode offline --tier full` 100% PASS。

### PR V2-2：`feat/byoc-bqml-toggle-and-self-service-training`
1. **BYOC 租户可选 BQML 开关**：
   - `DynamicTenantRecord` 新增 `enable_bqml: bool = True`（向后兼容旧 `config.json`）；
   - 关闭时 Dashboard 与 Agent 完全跳过 `mart_ml_*` 查询与预测卡片，降低 BigQuery 扫描量。
2. **缺失 ML 表警告 + 双路径自助启用**：
   - 开启 BQML 但目标项目缺少 `mart_ml_player_churn_scores` / `mart_ml_kpi_forecast` 时，展示清晰纯日语黄色警告（含费用说明）：
     - **路径 A（一键后台训练）**：勾选费用与写入确认后，复用 `ai_demo/background_jobs.py` 在后台线程执行 `scripts/train_and_score_bqml.py`（若缺 `analytics_marts` 数据集级 `roles/bigquery.dataEditor`，给出精确单行授权命令）；
     - **路径 B（纯只读合规用户）**：折叠区提供已自动替换 `project_id` 的纯 BigQuery ML SQL 一键复制 + BigQuery Console 直达链接。

### PR V2-3：`feat/multi-llm-provider-byok-and-quota-guard`
1. **多厂商模型自由选择（平台托管 + 可选 BYOK 内存 Key）**：
   - 在 `ai_demo/text_to_sql_demo.py` 抽象统一 OpenAI-Compatible Provider 注册表（支持 Gemini / DeepSeek / OpenAI / OpenRouter / 自定义端点），默认仅展示已配置服务端 Key 的厂商；
   - 可选提供会话级内存 BYOK 输入（仅存 `st.session_state`，绝不写盘/GCS/日志，且对自定义 `base_url` 执行与 `ai_demo/notifier.py` 同等级的 HTTPS + 反 SSRF 校验）。
2. **平台托管费用熔断与分账视图**：
   - 复用 `ai_demo/observability.py` 增加可选配额环境变量：`DAILY_USER_QUERY_LIMIT`、`DAILY_PLATFORM_LLM_BUDGET_USD`；超额时友好提示明日重置或切换 BYOK；
   - 在开发者版 `運用・FinOps` 增加按 `game_id` / `actor_id`（哈希 ID）聚合的 7 日成本排行表。

---

## 4. 关键文件索引

- 入口与视图编排：`ai_demo/app.py`
- 身份认证与 OIDC 门禁：`ai_demo/auth.py`
- 多租户配置与跨项目路由：`ai_demo/tenant_config.py`
- 动态租户存储与 RBAC：`ai_demo/tenant_registry_store.py`
- BYOC 接入向导弹窗：`ai_demo/onboarding_view.py`
- 后台异步任务管理：`ai_demo/background_jobs.py`
- 看板数据与渲染：`ai_demo/dashboard_data.py`、`ai_demo/dashboard_view.py`
- ReAct Agent & Text-to-SQL：`ai_demo/react_liveops_agent.py`、`ai_demo/text_to_sql_demo.py`
- 可观测性与遥测：`ai_demo/observability.py`
- BQML 训练脚本：`scripts/train_and_score_bqml.py`
- 黄金评测与前置门禁：`evals/datasets/liveops_eval_cases.yaml`、`evals/run_eval.py`、`scripts/pre_review_check.py`
