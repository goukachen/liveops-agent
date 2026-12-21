# 日本区新游戏零代码侵入接入 Runbook（Multi-Game Onboarding Guide）

本文档定义 `liveops-agent` 平台在日本区（`asia-northeast1`）接入新游戏的**两条标准路线**——企业级 **路线 A（独立 GCP 项目 + Terraform 5 步标准接入）**与轻量自助 **路线 B（UI 弹窗式 BYOC / KB-only 零代码接入）**，并附带第二款已上线游戏 **《Aether Chronicle》（`aether_chronicle`）** 的对照记录。

| 对比维度 | 路线 A：独立 GCP 项目 + Terraform（企业级标准） | 路线 B：UI 弹窗式 BYOC / KB-only（自助轻量接入） |
| :--- | :--- | :--- |
| **适用人群** | 数据工程 / 平台管理员（需上线完整 ELT + CI/CD + 每日巡检） | 游戏运营 / PM / 分析师（快速接入自有 BigQuery 或纯文档问答） |
| **是否需要改仓库 / 提 PR** | 需要新增 `infra/terraform/games/<game_id>/`、`games/<game_id>/` 等配置 | **完全零代码、零 PR**，在 UI 左侧栏 `@st.dialog` 弹窗内 3 步完成 |
| **是否必须拥有 BigQuery** | 是（每游戏独立 GCP 项目，含完整 4 层 dbt 数仓） | 可选：支持 **`BigQuery 接続モード`** 或 **`ナレッジベース専用モード（KB-only）`** |
| **BQML 预测与训练** | 由 `scripts/train_and_score_bqml.py` 纳入冷启动流水线 | 支持 **`enable_bqml` 可选开关**；缺表时提供后台一键训练 / 纯 SQL 复制双路径 |
| **数据与账号隔离** | 独立 GCP 项目 + 独立 WIF + GitHub Environment | 存储于 `ai_workspace`，按 Google OIDC `uid_<16hex>` 实施 `owner`/`member` RBAC |

---

## 0. 前置检查与命名约定

接入新游戏前，必须确认以下架构约定与 [`AGENTS.md`](../AGENTS.md) 数据治理红线：

1. **命名规范（`game_id` 与 `game_slug`）**：
   - `game_id` 必须严格符合小写蛇形命名正则 `^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$`（例如 `chrono_quest`、`aether_chronicle`、`star_odyssey`），同时作为 `games/<game_id>/` 目录名、`games/registry.yaml` 主键、`dim_games` 主键及 GitHub Environment 名称。
   - `game_slug` 由 CI 自动派生为 `game_id.replace("_", "-")`（例如 `aether-chronicle`），用于拼接 GCS 产物桶名 `gs://<GCP_PROJECT_ID>-<game_slug>-dbt-artifacts/prod/manifest.json` 与 HITL PR 分支名。
2. **区域约束（`asia-northeast1`）**：
   - `infra/terraform/modules/game_project/variables.tf` 强制校验 `region == "asia-northeast1"`，所有 GCS 存储桶、BigQuery 数据集与 BigQuery ML 模型均统一部署在东京区域。
3. **零敏感信息与 PII 红线**：
   - **严禁**在 `games/registry.yaml`、`games/<game_id>/config.yaml`、`games/<game_id>/knowledge_base/`、`dbt_project/seeds/dim_games_seed.csv` 或任何 Terraform `.tf` / `.tfvars.example` 文件中写入真实 GCP Project ID、WIF Provider、Service Account 邮箱、静态密钥 JSON、API Key 或玩家 PII。
   - 所有云端敏感配置统一通过 **GitHub Environment Secrets** 与 **GCP Secret Manager** 在运行时注入。
4. **分支与审阅流程**：
   - 严禁在 `main` / `master` 分支直接修改，必须从最新 `main` 切出独立功能分支（如 `feat/onboard-<game_id>`）并通过 `scripts/pre_review_check.py` 与评审流程。

---

## 1. 路线 A：新游戏 5 步标准接入清单（独立 GCP 项目 + Terraform）

以下示例以接入新游戏 `<game_id>`（显示名 `<Display Name>`，如 `star_odyssey` / `"Star Odyssey"`）为例，**第 1～4 步可全部在本地离线演练完成**，第 5 步用于正式开通真实 GCP 云端环境。

### Step 1：Terraform 状态桶冷启动与模块复用

1. **复制 Terraform 租户根目录**（复用可重用模块 `infra/terraform/modules/game_project`）：
   - 复制 [`infra/terraform/games/chrono_quest/`](../infra/terraform/games/chrono_quest/)（或 [`infra/terraform/games/aether_chronicle/`](../infra/terraform/games/aether_chronicle/)）为 `infra/terraform/games/<game_id>/`：
     - `main.tf`：保持 `source = "../../modules/game_project"`，修改 `game_id = "<game_id>"`、`game_display_name = "<Display Name>"`、`region = "asia-northeast1"`。
     - `versions.tf`：将 `provider "google"` 的 `default_labels.game_id` 更新为 `"<game_id>"`。
     - `backend.tf`：保持空 `backend "gcs" {}` 块，更新注释中的 `-chdir=infra/terraform/games/<game_id>` 示例。
     - `terraform.tfvars.example`：保留占位符 `project_id = "<YOUR_GCP_PROJECT_ID>"`，严禁填写真实 Project ID。
     - `variables.tf` / `outputs.tf`：与模板目录保持一致（自动暴露 3 个 GCS Bucket、4 个 BigQuery 数据集、3 个最小权限 SA 及 GitHub OIDC WIF 资源）。
2. **离线校验 Terraform 模块结构**：
   ```bash
   terraform fmt -check -diff -recursive infra/terraform
   terraform -chdir=infra/terraform/games/<game_id> init -backend=false
   terraform -chdir=infra/terraform/games/<game_id> validate
   ```
3. **（准备部署真实 GCP 项目时）冷启动远端 TFState GCS 桶**：
   [`infra/scripts/bootstrap_state_bucket.ps1`](../infra/scripts/bootstrap_state_bucket.ps1) 与 [`infra/scripts/bootstrap_state_bucket.sh`](../infra/scripts/bootstrap_state_bucket.sh) 均已原生支持 `GAME_ID`（`-GameId` / `--game-id`），会自动在 `asia-northeast1` 创建启用版本控制、7 天软删除与统一桶级访问的 `<project_id>-tfstate` 桶：
   - **Bash (Linux/macOS)**:
     ```bash
     ./infra/scripts/bootstrap_state_bucket.sh \
       --project-id "<YOUR_NEW_GAME_GCP_PROJECT_ID>" \
       --game-id "<game_id>"
     ```
   - **PowerShell (Windows)**:
     ```powershell
     .\infra\scripts\bootstrap_state_bucket.ps1 `
       -ProjectId "<YOUR_NEW_GAME_GCP_PROJECT_ID>" `
       -GameId "<game_id>"
     ```

### Step 2：`games/registry.yaml`（先以 `enabled: false` 演练）与 `dim_games_seed.csv` 1:1 同步

为防止尚未创建真实 GCP 项目与 GitHub Environment Secrets 时误触发 [`ci_dbt_slim.yml`](../.github/workflows/ci_dbt_slim.yml)、[`ci_dbt_cleanup.yml`](../.github/workflows/ci_dbt_cleanup.yml) 和 [`daily_liveops_report.yml`](../.github/workflows/daily_liveops_report.yml) 矩阵报错，**新游戏离线接入阶段必须先设置 `enabled: false`**。

1. 在 [`games/registry.yaml`](../games/registry.yaml) 的 `games:` 列表追加条目：
   ```yaml
     - game_id: <game_id>
       display_name: "<Display Name>"
       region: asia-northeast1
       enabled: false
       github_environment: <game_id>
   ```
2. 在 [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) 同步追加 1 行（与 `games/registry.yaml` 保持严格 1:1 字段对齐，`enabled` 使用小写 `false` / `true`）：
   ```csv
   <game_id>,<Display Name>,asia-northeast1,false,<game_id>,JPY,Asia/Tokyo
   ```

### Step 3：建立 `games/<game_id>/config.yaml` 与隔离知识库 `knowledge_base/`

1. 创建非敏感业务配置文件 `games/<game_id>/config.yaml`（参考 [`games/aether_chronicle/config.yaml`](../games/aether_chronicle/config.yaml)）：
   ```yaml
   # Non-sensitive business configuration for <Display Name> (<game_id>).
   # Strictly exclude cloud platform identifiers, tokens, or player PII.

   game_id: <game_id>
   display_name: "<Display Name>"
   base_currency: JPY
   timezone: Asia/Tokyo

   focus_stages:
     - STAGE_01
     - STAGE_02

   alert_thresholds:
     dau_drop_pct: 15.0
     revenue_drop_pct: 20.0
     churn_critical_probability: 0.75
     stage_fail_rate_warn: 0.50

   appstore_watchlist_keywords:
     - "<Display Name>"
     - "RPG"

   knowledge_base_dir: knowledge_base
   ```
2. 创建租户专属隔离知识库目录 `games/<game_id>/knowledge_base/`：
   - `games/<game_id>/knowledge_base/game_ops_benchmarks.md`：定义该游戏的日本市场 KPI 健康基线、告警阈值、游戏内货币与重点关卡说明。
   - `games/<game_id>/knowledge_base/internal_docs/cs_vip_retention_sop.md`：定义该游戏 VIP 分级、响应 SLA 与无偿道具补偿上限（严格基于 `user_id`，不含 PII）。
   - `games/<game_id>/knowledge_base/internal_docs/auto_insights_log.md`：用于 [`daily_liveops_report.yml`](../.github/workflows/daily_liveops_report.yml) 自动发起 HITL PR 追加的只读/只追加知识库日志。

### Step 4：离线全量门禁验证命令

完成上述配置后，在提交 PR 前依次执行以下离线验证命令，确保零代码侵入接入通过全部治理门禁、隔离测试与静态检查：

- **Bash (Linux/macOS)**:
  ```bash
  # 1. 硬编码 Project ID 扫描 + Ruff + 全量 Pytest 前置门禁（必须 exit_code == 0）
  uv run python scripts/pre_review_check.py

  # 2. Terraform 格式与多游戏根目录静态校验
  terraform fmt -check -diff -recursive infra/terraform
  terraform -chdir=infra/terraform/games/<game_id> init -backend=false
  terraform -chdir=infra/terraform/games/<game_id> validate

  # 3. dbt 无凭据解析验证（验证 --vars game_id 传播与模型图无报错）
  GCP_PROJECT_ID="ci-dummy-project" DBT_PR_NUMBER="0" \
    uv run dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project \
    --target ci --vars '{"game_id": "<game_id>"}'

  # 4. 跨租户隔离套件 + AI Eval 离线门禁 + 全量 pre-commit 钩子
  uv run pytest -v tests/test_multi_tenant_isolation.py
  GCP_PROJECT_ID="ci-dummy-project" uv run python evals/run_eval.py --mode offline --output-dir reports
  uv run ruff format --check .
  uv run pre-commit run --all-files
  ```

- **PowerShell (Windows)**:
  ```powershell
  uv run python scripts/pre_review_check.py
  terraform fmt -check -diff -recursive infra/terraform
  terraform -chdir=infra/terraform/games/<game_id> init -backend=false
  terraform -chdir=infra/terraform/games/<game_id> validate

  $env:GCP_PROJECT_ID = "ci-dummy-project"
  $env:DBT_PR_NUMBER = "0"
  uv run dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project --target ci --vars '{\"game_id\": \"<game_id>\"}'

  uv run pytest -v tests/test_multi_tenant_isolation.py
  uv run python evals/run_eval.py --mode offline --output-dir reports
  uv run ruff format --check .
  uv run pre-commit run --all-files
  ```

### Step 5：真实云端激活步骤（准备上线该游戏时执行）

当该游戏独立的 GCP 项目（位于 `asia-northeast1`）已申请就绪并准备投入线上运行时，按以下顺序激活：

1. **应用 Terraform 创建 GCP 基础设施**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_NEW_GAME_GCP_PROJECT_ID>"
   ./infra/scripts/bootstrap_state_bucket.sh --project-id "$GCP_PROJECT_ID" --game-id "<game_id>"

   cp infra/terraform/games/<game_id>/terraform.tfvars.example infra/terraform/games/<game_id>/terraform.tfvars
   # 编辑 terraform.tfvars（已 gitignored），填入真实 project_id 与 github_repository
   terraform -chdir=infra/terraform/games/<game_id> init \
     -backend-config="bucket=${GCP_PROJECT_ID}-tfstate" \
     -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/<game_id> plan
   terraform -chdir=infra/terraform/games/<game_id> apply
   terraform -chdir=infra/terraform/games/<game_id> output
   ```
2. **配置 GitHub Environment Secrets（`Settings → Environments → <game_id>`）**：
   根据上一步 `terraform output` 结果，在 GitHub 仓库创建同名 Environment `<game_id>` 并配置以下 5 个核心 GCP/WIF Secrets（外加巡检 LLM 密钥）：
   - `GCP_PROJECT_ID`（新游戏独立 GCP Project ID）
   - `GCP_WIF_PROVIDER`（对应 `wif_provider_name`）
   - `GCP_WRITER_SERVICE_ACCOUNT`（对应 `dbt_runner_service_account_email`）
   - `GCP_READER_SERVICE_ACCOUNT`（对应 `ai_agent_reader_service_account_email`）
   - `GCP_CI_SERVICE_ACCOUNT`（对应 `dbt_ci_service_account_email`）
   - `GEMINI_API_KEY` / `DEEPSEEK_API_KEY`（供 `daily_liveops_report.yml` 使用；可选 `LLM_PROVIDER`）
3. **切换注册表启用状态并同步至主干**：
   - 在 [`games/registry.yaml`](../games/registry.yaml) 中将 `<game_id>` 的 `enabled: false` 改为 `enabled: true`；
   - 在 [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) 中同步将该行 `enabled` 改为 `true`；
   - 走分支合入 `main` 后，`ci_dbt_slim.yml`、`ci_dbt_cleanup.yml` 与 `daily_liveops_report.yml` 的 `discover-games` 矩阵会自动纳入该游戏。
4. **执行首次冷启动构建与 Slim CI 基线上传**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_NEW_GAME_GCP_PROJECT_ID>"
   export GAME_ID="<game_id>"
   export GAME_SLUG="<game-id-with-hyphens>"  # 即 game_id.replace("_", "-")

   # 1. 加载初始种子与外部日本 App Store 榜单
   uv run dbt seed --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   uv run python scripts/ingest_jp_appstore_ranking.py

   # 2. 首次生产建模（带入 --vars game_id，先排除尚未生成的 BQML 表）
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --exclude resource_type:seed source:analytics_marts_ml+ \
     --vars "{\"game_id\": \"${GAME_ID}\"}"

   # 3. 训练与评分 BigQuery ML 模型，并校验 ML 测试
   uv run python scripts/train_and_score_bqml.py --project-id "$GCP_PROJECT_ID"
   uv run dbt test --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --select source:analytics_marts_ml+ --vars "{\"game_id\": \"${GAME_ID}\"}"

   # 4. 编译并上传首个 prod/manifest.json 至 dbt_artifacts 桶，激活后续 PR Slim CI (--defer)
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --vars "{\"game_id\": \"${GAME_ID}\"}"
   gcloud storage cp dbt_project/target/manifest.json \
     "gs://${GCP_PROJECT_ID}-${GAME_SLUG}-dbt-artifacts/prod/manifest.json"
   ```
5. **按需启动租户专属 AI Agent / MCP Server**：
   - 本地或容器化运行时只需指定 `GAME_ID=<game_id>` 与 `GCP_PROJECT_ID=<YOUR_NEW_GAME_GCP_PROJECT_ID>`（可选 `TOOL_BACKEND=mcp` 启动 [`mcp_server`](../mcp_server/)），无需改动任何业务代码。

---

## 1.5 路线 B：UI 弹窗式自助 BYOC / KB-only 零代码接入（含可选 BQML 预测开关）

当业务团队希望**不改动 Git 仓库、不跑 Terraform**、直接在浏览器端接入新游戏时，可通过 [`ai_demo/onboarding_view.py`](../ai_demo/onboarding_view.py) 提供的 **原生 `@st.dialog` 3 步连接向导弹窗** 自助完成接入（入口位于左侧栏游戏切换区；首次无租户登录时页面会直接引导「最初のゲームを接続」）：

1. **Step 1：基础信息**
   - 填写游戏显示名、`game_id`（小写蛇形命名）与运营阈值（带 `live="300ms"` 内联实时校验与红色必填提示）。
2. **Step 2：选择数据连接模式（二选一）**
   - **`BigQuery 接続モード（GCP Project ID 必須）`**：
     - 填入目标游戏的 `<YOUR_GCP_PROJECT_ID>`（开启 Google OIDC 时，非管理员**必须显式填写且严禁回退宿主 `GCP_PROJECT_ID`**）；
     - 向导会展示精确的只读授权提示命令（给运行 SA 授予 `roles/bigquery.dataViewer` 与 `roles/bigquery.jobUser`），并可一键测试 `analytics_marts` 核心表连通性；
     - **可选 BQML 预测开关（`enable_bqml`，默认开启）**：
       - **关闭**时，Dashboard 与 Copilot 完全跳过 `mart_ml_player_churn_scores` / `mart_ml_kpi_forecast` 查询与预测卡片，直接降低 BigQuery 扫描费用；
       - **开启**但目标项目尚缺 ML 表时，Dashboard 会弹出纯日语黄色警告（含 BQML 计费透明说明）并提供双路径自助启用（[`ai_demo/bqml_self_service.py`](../ai_demo/bqml_self_service.py)）：
         - **路径 A（一键后台训练）**：勾选费用与写入确认后，复用后台线程池执行 `scripts/train_and_score_bqml.py`；若返回 `403 Permission Denied`，页面会自动给出精确单行 `roles/bigquery.dataEditor` 数据集授权命令；
         - **路径 B（纯只读合规用户）**：折叠区提供已自动替换 `project_id` 的纯 BigQuery ML SQL 一键复制按钮与 BigQuery Console 直达链接。
   - **`ナレッジベース専用モード（BigQuery クエリなし）`（KB-only）**：
     - 无需任何 GCP / BigQuery 权限或表结构，Dashboard 与 Copilot 全链路执行 **0 次 BigQuery 查询**，仅基于租户专属文档回答问题。
3. **Step 3：上传租户知识库与权限共享**
   - 支持直接上传该游戏的 `.md` / `.txt` 文档（如 KPI 基线、活动复盘、CS SOP），落盘于隔离命名空间；
   - 创建人自动成为租户 `owner`（写入不可逆哈希 `uid_<sha256[:16]>`，绝不落盘明文邮箱），可按需将协作同事加入只读共享成员（`member_ids`）。

> **安全边界提示**：路线 B 生成的动态租户配置兼容旧版 `config.json`（缺失 `enable_bqml` 时默认 `true`），并且非管理员无法查看或修改他人创建的租户、内置静态租户（当 `STATIC_TENANT_ACCESS_MODE=admin_only` 时）或历史无 `owner_id` 租户。

---

## 2. 第二款游戏 `aether_chronicle` 状态对照与云端激活记录

平台内置的第二款日本区跨平台动作 RPG **《Aether Chronicle》（`aether_chronicle`）** 已完成独立 GCP 项目基础设施、数仓冷启动、BigQuery ML 模型、Slim CI `manifest.json` 基线及 GitHub Environment `aether_chronicle` Secrets 就绪，并已正式开启双游戏矩阵调度（`enabled: true`），当前状态对照如下：

| 阶段 / 维度 | `aether_chronicle` 当前状态 | 具体落盘产物与差异说明 |
| :--- | :--- | :--- |
| **租户注册与数仓维表** | `[已验证]` 已激活（`enabled: true`） | [`games/registry.yaml`](../games/registry.yaml) 与 [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) 已 1:1 登记并启用 `aether_chronicle`（`asia-northeast1`, `JPY`, `Asia/Tokyo`），已纳入双游戏 CI/CD 与日次巡检调度矩阵 |
| **独立配置与知识库** | `[已验证]` 完全隔离 | [`games/aether_chronicle/config.yaml`](../games/aether_chronicle/config.yaml) 定义 `focus_stages: [RAID_03, RAID_05, ABYSS_07]`、`dau_drop_pct: 12.0`、`revenue_drop_pct: 18.0`；[`games/aether_chronicle/knowledge_base/`](../games/aether_chronicle/knowledge_base/) 包含 `AETHER_VIP_TIER_S` / `星晶石` 专属文档 |
| **Terraform 模块根目录** | `[已验证]` 离线校验 + 真实云端就绪 | [`infra/terraform/games/aether_chronicle/`](../infra/terraform/games/aether_chronicle/) 复用 `modules/game_project`；`bootstrap_state_bucket.{ps1,sh}` 已支持 `-GameId` / `--game-id`；独立 GCP 项目（`<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>`）基础设施与 WIF 已部署就绪 |
| **dbt 变量与 CI 透传** | `[已验证]` `dbt parse` + Slim CI 基线就绪 | `dbt parse --target ci --vars '{"game_id": "aether_chronicle"}'` 通过；生产数仓冷启动、BQML 模型与 `gs://<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>-aether-chronicle-dbt-artifacts/prod/manifest.json` 已就绪；`ci_dbt_slim.yml`、`ci_dbt_cleanup.yml` 与 `daily_liveops_report.yml` 自动通过 `discover-games` 矩阵并行调度 `chrono_quest` 与 `aether_chronicle` |
| **跨租户与 MCP 隔离测试** | `[已验证]` 100% 离线通过 | [`tests/test_multi_tenant_isolation.py`](../tests/test_multi_tenant_isolation.py) 验证了 `LiveOpsToolkit` + `mcp_server` + `McpToolAdapter` 知识库零泄漏、13.5% DAU 下跌触发 `chrono_quest=OK` vs `aether_chronicle=WARNING`、以及安全护栏/100MB 预算/PII 脱敏一致性 |
| **真实 GCP 云端环境** | `[已验证]` 真实云端环境已激活（`enabled: true`） | 独立 GCP 项目（`<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>`）、数仓冷启动、BQML 模型、`prod/manifest.json` 与 GitHub Environment `aether_chronicle` Secrets（`GCP_PROJECT_ID`、`GCP_WIF_PROVIDER`、最小权限 Service Account 及 LLM Secrets 均托管于 GitHub Environment）已全部就绪并激活双游戏矩阵调度 |

### 激活与重跑 `aether_chronicle` 真实云端环境的 4 步参考命令

上述真实云端环境已完成激活；如需在新环境重建或审计复现，可依次执行（所有云端标识符均使用占位符或环境变量注入）：

1. **冷启动 TFState 并应用 Terraform**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"
   ./infra/scripts/bootstrap_state_bucket.sh --project-id "$GCP_PROJECT_ID" --game-id "aether_chronicle"

   cp infra/terraform/games/aether_chronicle/terraform.tfvars.example infra/terraform/games/aether_chronicle/terraform.tfvars
   # 在 terraform.tfvars 中写入真实 project_id 与 github_repository
   terraform -chdir=infra/terraform/games/aether_chronicle init \
     -backend-config="bucket=${GCP_PROJECT_ID}-tfstate" \
     -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/aether_chronicle apply
   ```
2. **创建 GitHub Environment `aether_chronicle` 并写入 Secrets**：
   从 `terraform -chdir=infra/terraform/games/aether_chronicle output` 读取输出，在 GitHub `Settings → Environments → aether_chronicle` 配置 `GCP_PROJECT_ID`、`GCP_WIF_PROVIDER`、`GCP_WRITER_SERVICE_ACCOUNT`、`GCP_READER_SERVICE_ACCOUNT`、`GCP_CI_SERVICE_ACCOUNT` 以及 `GEMINI_API_KEY` / `DEEPSEEK_API_KEY`。
3. **开启矩阵调度**：
   通过 PR 将 [`games/registry.yaml`](../games/registry.yaml) 与 [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) 中 `aether_chronicle` 的 `enabled` 改为 `true`。
4. **执行首次 `prod` 冷启动与 `manifest.json` 上传**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"
   uv run dbt seed --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   uv run python scripts/ingest_jp_appstore_ranking.py
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --exclude resource_type:seed source:analytics_marts_ml+ \
     --vars '{"game_id": "aether_chronicle"}'
   uv run python scripts/train_and_score_bqml.py --project-id "$GCP_PROJECT_ID"
   uv run dbt test --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --select source:analytics_marts_ml+ \
     --vars '{"game_id": "aether_chronicle"}'
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --vars '{"game_id": "aether_chronicle"}'
   gcloud storage cp dbt_project/target/manifest.json \
     "gs://${GCP_PROJECT_ID}-aether-chronicle-dbt-artifacts/prod/manifest.json"
   ```
