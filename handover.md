# LiveOps Agent 跨会话工程交接记录（Handover）

> **交接格式规范（强制）**
> 1. 每项产物必须显式标注状态标签，严禁模糊表述：
>    - **`[已验证]`**：已在真实环境或对应自动化测试/门禁脚本中验证通过，且附带可复现证据。
>    - **`[已编写未验证]`**：代码/配置已落盘，但尚未跑通目标环境或完整测试（须注明未验证原因）。
>    - **`[草稿]`**：仅完成设计方案、占位结构或局部初稿，不可直接合并上线。
> 2. 每次会话结束前必须更新 **`Next Step`** 区块，且须具体到**明确的文件路径、目标分支或可直接执行的命令**。

---

## 当前项目基线快照（2026-12-15）

- **主干最新基线**：`main` @ `27e37a7`（已合入 P0~P4、PR #34 浅色扁平 SaaS 看板、PR #36 自助 BYOC 接入、PR #37 Google OIDC 登录与账号级 RBAC、PR #38 循环导入修复 + Copilot 对话持久化 + Ops 分区 + Cloud Run `/etc/liveops/secrets.toml` 挂载修复、PR #39 Copilot 后台异步执行与 Session Affinity、PR #40/#41 `aether_chronicle` 启用与运行时 `TENANT_PROJECT_OVERRIDES` 跨项目路由）。
- **待合并功能分支**：`feat/byoc-onboarding-modal-dialog`（尚未合入 `main`；已完成 `@st.dialog` 原生弹窗重构、3 分区 `運用・FinOps` 精简、非管理员 OIDC 防宿主回退 + 纯知识库模式 KB-only、以及高对比度红色实时必填校验，全量门禁 **521 passed** 且已部署至 Cloud Run Revision `liveops-agent-ui-00018-fkc`）。
- **生产双游戏 GCP 隔离环境（`asia-northeast1`）**：
  - 首款租户 `chrono_quest`（`<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>`）：生产数仓、BQML、Cloud Run 双服务（`liveops-agent-ui` + `liveops-mcp-server`）、Google OIDC 登录（`/etc/liveops/secrets.toml` + `STREAMLIT_SECRETS_FILES`）、`--session-affinity` 与 `TENANT_PROJECT_OVERRIDES` 均已上线实测通过。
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
- `[已验证]` **弹窗式 BYOC、3 分区 FinOps、非管理员防宿主回退与纯知识库模式（分支 `feat/byoc-onboarding-modal-dialog`，待合并 PR）**：
  - BYOC 迁入 Streamlit 1.68 原生 `@st.dialog(..., width="large")`（点击左侧栏原地弹出不切走当前视图），`運用・FinOps` 精简为 3 分区（コスト・稼働監視 / セキュリティ・指標辞書 / 長期メモリ管理）；
  - Step 2 拆分为 `BigQuery 接続モード` 与 `ナレッジベース専用モード（BigQuery クエリなし）`，非管理员 OIDC 用户在 BigQuery 模式强制必填 `GCP Project ID` 且严禁回退宿主 `GCP_PROJECT_ID`，纯知识库模式 Dashboard 与 Copilot 全链路零 BigQuery 调用；
  - 弹窗全面升级高对比度步骤徽章、红色 `:red[*]` 必填标识与 `live="300ms"` 内联实时校验；全量门禁 **521 passed**，`pre_review_check.py` / `ruff` / `pre-commit` 全绿，已部署至 Cloud Run `liveops-agent-ui-00018-fkc`。
- `[草稿]` **V2 下一阶段产品化演进（交接至 Claude Code 继续）**：详见 [`docs/claude_code_v2_handoff.md`](docs/claude_code_v2_handoff.md)（1. 用户版/开发者版双视图 + 反谄媚 Prompt & 红队 Eval；2. BQML 用户开关 + 缺失/费用警告 + 后台一键训练/SQL 复制；3. 多厂商自选模型 / BYOK + 每日配额熔断）。

---

## Next Step（下次开局直接执行）

1. **先合并当前待合 PR**：在 GitHub 将 `feat/byoc-onboarding-modal-dialog`（PR #42）合并入 `main`，并在本地同步：
   ```powershell
   git checkout main
   git pull --ff-only origin main
   ```
2. **启动 V2 阶段开发（推荐使用 Claude Code）**：阅读 [`AGENTS.md`](AGENTS.md) 与 [`docs/claude_code_v2_handoff.md`](docs/claude_code_v2_handoff.md)，按推荐顺序逐个切出独立功能分支推进（首推 **V2-1：用户版/开发者版双视图 + 反谄媚 Prompt & 红队 Eval**），每个 PR 均须通过 `uv run python scripts/pre_review_check.py`（`exit_code == 0`）与 `uv run pre-commit run --all-files`。
