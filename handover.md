# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照（2026-12-22）

- **主干最新基线**：`main` @ `9071553`（已合入 P0~P4、PR #34 浅色扁平 SaaS 看板、PR #36 自助 BYOC 接入、PR #37 Google OIDC 登录与账号级 RBAC、PR #38 循环导入修复 + Copilot 对话持久化 + Ops 分区 + Cloud Run `/etc/liveops/secrets.toml` 挂载修复、PR #39 Copilot 后台异步执行与 Session Affinity、PR #40/#41 `aether_chronicle` 启用与运行时 `TENANT_PROJECT_OVERRIDES` 跨项目路由、PR #42 弹窗式 BYOC / KB-only、PR #43 `aether_chronicle` 初始 KB 自动洞察、PR #44 双视图 + 反谄媚 Prompt & 红队 Eval、PR #45 BYOC 可选 BQML 开关与自助训练、PR #46 多厂商 BYOK + 反 SSRF 传输层 + 每日配额熔断 & 7 日成本排行、PR #47 V2 交接文档 + Cloud Run 环境变量防漂移 + `httpx` 显式声明、PR #48 V2 全景文档与中日双语业务说明、PR #49 Cloud Run Terraform 防漂移加固、PR #51 V2 UI 脱敏截图、PR #52 统一 UI 成员管理与 Root 管理员动态任命/解除）。
- **自动化验证基线（`fix/readme-clarity-ingest-resilience-and-ui-copy` 基于 `main` @ `9071553`）**：全量 `pytest` **637 passed**（37 个测试文件，含本次新增 3 条 App Store RSS 重试韧性单测），`pre_review_check.py` / `ruff` / `pre-commit` 全绿；离线 AI Eval 沿用 `7e79618` 基线 **31/31 PASS**。
- **当前功能分支**：`fix/readme-clarity-ingest-resilience-and-ui-copy`（README 精炼开头与合成数据免责声明、消除误导性「本番稼働テナント」措辞、全仓库测试数统一为 637/37、App Store RSS 抓取超时提升与指数退避重试、UI 冗余提示精简；另记录已移除误配的 `chrono_quest` Environment `GCP_PROJECT_ID` Secret 以恢复每日巡检与 Cloud Run OIDC 部署）。
- **生产双游戏 GCP 隔离环境（`asia-northeast1`）**：
  - 首款租户 `chrono_quest`（`<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>`）：生产数仓、BQML、Cloud Run 双服务最新 Revision 为 `liveops-agent-ui-00020-gj2` 与 `liveops-mcp-server-00012-j8l`（镜像 tag `35894a9`），已配置 `APP_EDITION=auto`、`DAILY_USER_QUERY_LIMIT=30` 与 `DAILY_PLATFORM_LLM_BUDGET_USD=5.0`；Google OIDC 登录（`/etc/liveops/secrets.toml` + `STREAMLIT_SECRETS_FILES`）、`--session-affinity` 与 `TENANT_PROJECT_OVERRIDES` 均已上线实测通过。
  - 第二款租户 `aether_chronicle`（`<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>`）：独立 GCP 项目、TFState 与全套 Terraform 资源（3 GCS 桶 / 4 BigQuery 数据集 / 3 SA / GitHub OIDC WIF）、45 天仿真数据、`dbt build --target prod`（194/194 PASS）、BQML 模型与 27/27 ML 测试、Slim CI `prod/manifest.json`、GitHub Environment Secrets 与跨项目只读 IAM 均已上线验证通过。

---

## 阶段产物清单与验证状态

- `[已验证]` **P1 ~ P4 与 Phase 1~3 基础平台闭环（PR #11 ~ #35，含 PR-2D）**：多租户 dbt 数仓、语义指标层（`metricflow_time_spine`、`semantic_models.yml`、`metrics.yml`）、独立受控只读 MCP Server、多渠道告警通知、Cloud Run IaC、P0 安全与超时加固、P1 上下文裁剪与确定性路由、P2 Token/Cost/Trace 可观测性与 29 条黄金 AI Eval 门禁，均已合入 `main`。
- `[已验证]` **扁平 SaaS 看板与自助 BYOC 接入（PR #34、PR #36）**：纯日语浅色扁平风 Dashboard（KPI 卡片、7 日 BQML 预测折线、流失分布、关卡失败率、日本 App Store 榜单）与 `ai_demo/tenant_registry_store.py` / `ai_demo/onboarding_view.py` 自助 BYOC 接入向导，已合入 `main`。
- `[已验证]` **Google OIDC 登录与账号级多租户 RBAC（PR #37 `feat/google-oidc-login-and-tenant-rbac`）**：
  - `pyproject.toml` 升级 `streamlit[auth]`；新增 `ai_demo/auth.py`（`st.login()` / `st.logout()` / `st.user`、`uid_<sha256[:16]>` 不可逆主体 ID、零明文邮箱落盘）；
  - 默认 `STATIC_TENANT_ACCESS_MODE=admin_only`（内置静态租户仅 `ADMIN_EMAILS` 可见）、历史无 `owner_id` 动态租户仅管理员可见并支持 UI 认领/邮箱哈希再分配；存储/配置/UI 三层纵深 RBAC 防御；已在真实 Cloud Run + Google OAuth 2.0 Web Client 实测通过。
- `[已验证]` **容器裸导入循环修复、Copilot 对话防丢与 Cloud Run Secret 挂载修正（PR #38）**：
  - 彻底断开 `security_guardrails -> tenant_config -> auth -> security_guardrails` 裸导入循环依赖；
  - 将 Cloud Run Secret Manager 挂载路径由 `/root/.streamlit` 迁至 `/etc/liveops/secrets.toml` + `STREAMLIT_SECRETS_FILES=/etc/liveops/secrets.toml`，消除 `/root/.streamlit/machine_id_v4` 只读报错与切 Tab DOM 残留；
  - Copilot 提交问题前即持久化 `user_msg` 并支持中断一键重试。
- `[已验证]` **Copilot 后台异步执行与跨 Tab 进度同步（PR #39 `feat/copilot-background-execution`）**：
  - 新增 `ai_demo/background_jobs.py`（有界 `ThreadPoolExecutor(max_workers=4)`、容量/TTL 淘汰、零 `st.*` worker、严格 `actor_id` / `game_id` / `session_id` 隔离、后台直写 `WorkspaceStore`）；
  - `ai_demo/app.py` 接入按需 `@st.fragment(run_every="2s")` 轮询（空闲零轮询）与非 Copilot Tab 状态条；Terraform `agent_ui` 启用 `session_affinity = true` 并已在 Cloud Run 实测切 Tab 后台持续执行通过。
- `[已验证]` **第二款游戏 `aether_chronicle` 独立 GCP 项目上线与运行时跨项目路由（PR #40、PR #41）**：
  - `games/registry.yaml` 与 `dbt_project/seeds/dim_games_seed.csv` 1:1 启用 `aether_chronicle: true`；
  - `ai_demo/tenant_config.py` 新增运行时环境变量 `TENANT_PROJECT_OVERRIDES`（严格正则校验，优先级 `BYOC > TENANT_PROJECT_OVERRIDES > GCP_PROJECT_ID`），Dashboard / Copilot / ReAct / Fast Mode 全链路透明路由并在跨项目时自动切回本地隔离执行器；已在真实 Cloud Run 切换内置 `Aether Chronicle (組込)` 实测通过。
- `[已验证]` **弹窗式 BYOC、3 分区 FinOps、非管理员防宿主回退与纯知识库模式（PR #42 `feat/byoc-onboarding-modal-dialog`，`main` @ `47860c7`）**：
  - BYOC 迁入 Streamlit 1.68 原生 `@st.dialog(..., width="large")`（点击左侧栏原地弹出不切走当前视图），`運用・FinOps` 精简为 3 分区（コスト・稼働監視 / セキュリティ・指標辞書 / 長期メモリ管理）；
  - Step 2 拆分为 `BigQuery 接続モード` 与 `ナレッジベース専用モード（BigQuery クエリなし）`，非管理员 OIDC 用户在 BigQuery 模式强制必填 `GCP Project ID` 且严禁回退宿主 `GCP_PROJECT_ID`，纯知识库模式 Dashboard 与 Copilot 全链路零 BigQuery 调用；
  - 弹窗全面升级高对比度步骤徽章、红色 `:red[*]` 必填标识与 `live="300ms"` 内联实时校验；已在 Cloud Run 上线并合入 `main`。
- `[已验证]` **V2-1：用户版/开发者版双视图 + 反谄媚 Prompt & 红队 Eval（PR #44 `feat/user-dev-edition-and-anti-sycophancy`，`main` @ `8d391c3`）**：
  - 新增 `APP_EDITION`（`auto` | `user` | `developer`）：`auto` 模式下 OIDC 普通用户默认极简用户版（隐藏 `運用・FinOps`、调试侧边栏与 SQL/Tool Trace 脚注），管理员默认开发者版并支持侧边栏切换预览；OIDC 关闭时保持开发者版零回归；
  - 在 `ai_demo/react_liveops_agent.py` 与 `ai_demo/text_to_sql_demo.py` 加固反谄媚系统提示词（核验前提、矛盾反证、双面输出、低温度），并扩充红队诱导用例至离线 AI Eval **31/31 PASS**。
- `[已验证]` **V2-2：BYOC 可选 BQML 开关与双路径自助训练（PR #45 `feat/byoc-bqml-toggle-and-self-service-training`，`main` @ `0eeecce`）**：
  - `DynamicTenantRecord` 新增 `enable_bqml: bool = True`（向后兼容旧 `config.json`），关闭时跳过 `mart_ml_*` 查询与预测卡片；
  - 新增 `ai_demo/bqml_self_service.py` 与后台任务支持（路径 A：确认费用与写入后后台执行 `scripts/train_and_score_bqml.py`；路径 B：替换 `project_id` 的纯 BigQuery ML SQL 复制与 Console 跳转），并在 `Dockerfile` 同步打包训练脚本依赖。
- `[已验证]` **V2-3：多厂商 BYOK、反 SSRF 传输层、每日配额熔断与 7 日成本排行（PR #46 `feat/multi-llm-provider-byok-and-quota-guard`，`main` @ `35894a9`）**：
  - 在 `ai_demo/text_to_sql_demo.py` 抽象 5 厂商注册表（Gemini / DeepSeek / OpenAI / OpenRouter / Custom）、会话内存级 BYOK 与 IP 固定防重定向反 SSRF `httpx.Client` 传输层；
  - 在 `ai_demo/observability.py` 实现 `DAILY_USER_QUERY_LIMIT` 与 `DAILY_PLATFORM_LLM_BUDGET_USD` 每日配额熔断以及按 `game_id` / `actor_id`（哈希主体）聚合的 7 日成本排行；已部署至 Cloud Run `liveops-agent-ui-00020-gj2` / `liveops-mcp-server-00012-j8l`（镜像 tag `35894a9`），全量基线 **625 passed**、离线 Eval **31/31 PASS**。

- `[已验证]` **V2 文档全景同步与中日文业务说明（PR #48 `docs/sync-v2-readme-and-platform-guide`，`main` @ `008f632`）**：
  - 同步 `README.md`、`docs/cloud_run_deployment.md`、`docs/multi_game_onboarding.md` 与 `docs/claude_code_v2_handoff.md` 归档横幅；
  - 新增通俗综合指南 [`docs/platform_guide.md`](docs/platform_guide.md) 与面向制作人/运营/策划/CS 的中日双语业务说明文档 [`docs/business_overview_zh.md`](docs/business_overview_zh.md) / [`docs/business_overview_ja.md`](docs/business_overview_ja.md)。
- `[已验证]` **Cloud Run Terraform 防漂移加固与 Environment Secret 对齐（PR #49 `feat/terraform-cloud-run-drift-protection`，`main` @ `fe0782d`）**：
  - `infra/terraform/modules/game_project/` 与 `games/{chrono_quest,aether_chronicle}/` 新增 `tenant_project_overrides`（`map(string)`、`default = {}`、`nullable = false`、`snake_case` + GCP Project ID 正则校验）并透传至模块，仅在非空时向 `liveops-agent-ui` 注入 `TENANT_PROJECT_OVERRIDES`（绝不注入 `liveops-mcp-server`）；
  - 为 `google_cloud_run_v2_service.mcp_server` 与 `google_cloud_run_v2_service.agent_ui` 均添加 `lifecycle { ignore_changes = [template[0].containers[0].image] }`，防止后续 `terraform apply` 将 CI/CD 滚动发布的镜像回退为占位 `hello`；
  - 清理 `games/aether_chronicle/knowledge_base/internal_docs/auto_insights_log.md` 中 PR #43（`54eaeab`）引入的含 `STG_08`/`STG_12` 仿真关卡术语重叠条目（恢复干净初始模板，未放宽任何跨租户隔离测试断言），恢复全量门禁全绿；
  - 同步更新两份 `terraform.tfvars.example`（仅使用占位符）、`tests/test_cloud_run_terraform.py` 与 `docs/cloud_run_deployment.md`；已合入 `main`。
- `[已验证]` **统一 UI 成员管理与 Root 管理员 UI 任命/解除动态管理员（PR #52 `feat/ui-rbac-member-and-root-admin-management`，`main` @ `9071553`）**：
  - 新增 `ai_demo/access_control_store.py`（基于 `WorkspaceStore` 的 `access_control/rbac.json` 原子持久化，零 `st.*` 依赖、线程安全、零明文邮箱落盘）与 `ai_demo/access_control_view.py`（纯日语 `@st.dialog` 面板）；
  - 扩展 `ai_demo/auth.py`（可选 `ROOT_ADMIN_EMAILS` 回退 `ADMIN_EMAILS`、`Principal.is_root`、`apply_dynamic_admins`）与 `ai_demo/tenant_config.py`（按 `game_id` 的 `static_member_map` 只读授权，保持零 `st.*`/零 `auth.py` 顶层依赖）；
  - `ai_demo/app.py` 接入侧边栏 **`メンバー・権限管理`** 按钮与 `@st.dialog` 弹窗（内置 + 动态 BYOC 一站式只读成员即时管理 + Root 专用动态管理员增删）、`ルート管理者` / `管理者` 徽章展示与登出/切号/预览模式状态清理；`docs/cloud_run_deployment.md` 已同步 `ROOT_ADMIN_EMAILS` 说明；已合入 `main @ 9071553`（Cloud Run 实测待上线后复核）。
- `[已验证]` **README 清晰化、App Store RSS 抓取韧性加固、UI 冗余文案精简与 Secret 误配修复（分支 `fix/readme-clarity-ingest-resilience-and-ui-copy`）**：
  - 精简 `ai_demo/onboarding_view.py` 顶部 `st.info(...)` 提示语（移除冗余后半句，保持纯日语与 `tests/test_oidc_auth_and_tenant_rbac.py` 断言通过）；
  - 增强 `scripts/ingest_jp_appstore_ranking.py`：`REQUEST_TIMEOUT_SECONDS` 提升至 `15`，`fetch_rss_entries(...)` 新增向后兼容指数退避重试（瞬时 HTTP `429/500/502/503/504` 与 `URLError`/`TimeoutError`/`OSError` 重试 3 次；非瞬时 `4xx`/`JSONDecodeError`/`ValueError` 立即失败），并在 `tests/test_ingest_jp_appstore_ranking.py` 补充 3 条单测（全量 `pytest` **637 passed** / 37 个测试文件）；
  - 更新 `README.md`（顶部新增「30 秒でわかる概要 / At a Glance」双语区块并显式标注个人作品集与合成数据边界、消除误导性「本番稼働テナント」措辞、补齐 PR #52 目录树条目、全篇测试数统一为 `637` / `37`）与 `docs/platform_guide.md`；
  - 记录运维修复：已移除误配的 `chrono_quest` GitHub Environment `GCP_PROJECT_ID` Secret，以恢复 `daily_liveops_report.yml` 每日巡检与 `deploy_cloud_run.yml` Cloud Run OIDC 部署工作流。

---

## Next Step（下次开局直接执行）

1. **审阅并合入本次修复分支**：完成分支 `fix/readme-clarity-ingest-resilience-and-ui-copy` PR 审阅并合并至 `main`，本地同步：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. **复核每日巡检与 Cloud Run 部署工作流恢复情况**：
   - 在已移除误配的 `chrono_quest` GitHub Environment `GCP_PROJECT_ID` Secret 后，手动触发或观察下一次 `daily_liveops_report.yml`（`ingest-and-transform-market` 与 `daily-liveops-report`）与 `deploy_cloud_run.yml`，确认 OIDC WIF 认证及目标项目路由正常（严禁将真实 GCP Project ID 写入仓库代码或文档）。
3. **执行线上 `terraform plan` 核验零漂移**：
   - 执行 `infra/terraform/games/chrono_quest/` `terraform plan/apply` 前，通过本地 `.tfvars`（参考 `terraform.tfvars.example`）或 `-var` 显式传入当前生产值 `app_edition="auto"`、`daily_user_query_limit=30`、`daily_platform_llm_budget_usd=5.0` 与 `tenant_project_overrides={ aether_chronicle = "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>" }`，确认 `liveops-agent-ui` / `liveops-mcp-server` 不会发生镜像回退或环境变量回退漂移。
4. **处理遗留知识库自动更新 PR（#24）**：检查 PR #24 diff，确认内容准确性与脱敏合规后决定合并、rebase 或关闭清理。
5. **后续演进方向**：
   - 后续可将 `aether_chronicle` 仿真数据改为产出 `RAID_03` / `RAID_05` / `ABYSS_07` 关卡 ID，从源头避免日次巡检自动洞察与 `chrono_quest` 关卡命名重叠；
   - 按需手动触发 `.github/workflows/eval_live_manual.yml` 复测多厂商模型在线 Eval 与反谄媚红队表现；
   - 按 [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md) 推进后续新游戏租户零代码侵入接入；
   - 评估将每日配额熔断与 7 日成本汇总接入 `daily_liveops_report.yml` 主动告警，并持续推进 Checkov / TFLint 静态基线收敛。
