# 日本区 Cloud Run 生产托管与主动告警接入 Runbook（Cloud Run & Alerting Guide）

本文档为 `liveops-agent` 平台在 **Google Cloud 东京区域（`asia-northeast1`）** 启用 Cloud Run v2 生产托管（`liveops-mcp-server` + `liveops-agent-ui`）、配置 Secret Manager 与 GitHub OIDC 自动部署、使用 IAM 鉴权安全代理访问 UI，以及接入 Slack / Discord / Microsoft Teams / Generic Webhook 主动巡检告警的标准操作手册。

---

## 0. 安全与成本架构基线

所有云端生产托管资源均严格遵循 [`AGENTS.md`](../AGENTS.md) 与以下默认安全基线：

| 组件 / 维度 | 默认配置 / 安全红线 | 说明 |
| :--- | :--- | :--- |
| **Terraform 开关** | `enable_cloud_run = false`、`enable_iap = false`、`enable_oidc_login = false`（默认关闭） | 保持向后兼容，对既有已上线 `chrono_quest` 资源零破坏性变更；按需开启 Cloud Run、原生 IAP 与 Google OIDC 应用内登录。 |
| **`liveops-mcp-server`** | `mcp_server_ingress = "INGRESS_TRAFFIC_ALL"`（默认）+ 严格 `ai-agent-reader` OIDC IAM / 可选 `MCP_AUTH_TOKEN` + 镜像防回退 | `roles/run.invoker` **仅授予 `ai-agent-reader` SA（严禁 `allUsers`）**，客户端自动注入 Cloud Run OIDC ID Token（或 `MCP_AUTH_TOKEN` Bearer Token）；因无 Direct VPC Egress / VPC Connector 时 `INGRESS_TRAFFIC_INTERNAL_ONLY` 会导致 `agent-ui` 请求被 Cloud Run 前端直接以 HTTP 404 拦截，默认采用 `INGRESS_TRAFFIC_ALL` + 严格 OIDC IAM；仅当为 `liveops-agent-ui` 配置 Direct VPC Egress 与子网 Private Google Access 后才开启 `INGRESS_TRAFFIC_INTERNAL_ONLY`。配置 `lifecycle { ignore_changes = [template[0].containers[0].image] }` 防止后续 `terraform apply` 将 CI/CD 发布的镜像回退为占位 `hello`。服务端内置线程安全 LRU+TTL 会话预算与进程级 1 小时字节上限。 |
| **`liveops-agent-ui`** | IAM 鉴权或原生 IAP（**严禁 `allUsers` / `allAuthenticatedUsers`**）+ `session_affinity = true` + 镜像防回退 | 绑定 `ai-agent-reader` SA，通过 `TOOL_BACKEND=mcp` 调用内网 MCP 服务；`template` 块启用 `session_affinity = true` 确保 AI コパイロット 后台任务线程与浏览器 WebSocket / 2 秒局部轮询始终路由至同一容器实例；配置 `lifecycle { ignore_changes = [template[0].containers[0].image] }` 避免 `terraform apply` 覆盖 `deploy_cloud_run.yml` 滚动更新的镜像标签；可通过 `gcloud run services proxy` 隧道访问，或开启 `enable_iap = true` 通过 Cloud Run 原生 IAP 访问（自动注入 `REQUIRE_AUTH_HEADER=true` 与 `TRUST_IAP_HEADERS=true`）。 |
| **弹性缩容（Scale-to-Zero）** | `min_instance_count = 0`，`max_instance_count = 2` | 闲时自动缩容至 0 实例，避免空转计费。 |
| **Secret Manager** | 仅 Terraform 创建密钥容器（**严禁 `secret_version`**） | 副本锁定日本区 `asia-northeast1`，仅向 `ai-agent-reader` 授予资源级 `roles/secretmanager.secretAccessor`；真实 API Key 由运维人员通过 CLI 写入。 |
| **OIDC 无密钥部署** | `cloud-run-deployer` SA + GitHub WIF | 仅授予仓库级 `artifactregistry.writer`、项目级 `run.developer`、`ai-agent-reader` 级 `iam.serviceAccountUser` 与本仓库 WIF 绑定，**零静态 JSON 密钥**。 |
| **主动巡检告警** | `ai_demo/notifier.py`（HTTPS + 反 SSRF + 强制 PII 脱敏） | 支持 `slack` / `discord` / `teams` / `generic`；未配置 `ALERT_WEBHOOK_URL` 时静默跳过，绝不阻断日报落盘或 HITL PR。 |

---

## 1. 通过 Terraform 开启日本区 Cloud Run 基础设施

以下以首款生产游戏 `chrono_quest` 为例（其他游戏将 `chrono_quest` 替换为 `<game_id>` 即可）：

### Step 1.1：准备本地 `terraform.tfvars`（严禁提交至 Git）

确认已完成远端 TFState 桶初始化（参见 [`docs/multi_game_onboarding.md`](multi_game_onboarding.md)），在 `infra/terraform/games/chrono_quest/terraform.tfvars` 中设置：

```hcl
project_id              = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
enable_cloud_run        = true
cloud_run_min_instances = 0
cloud_run_max_instances = 2
# 默认 INGRESS_TRAFFIC_ALL 仍严格强制仅允许 ai-agent-reader IAM OIDC 调用（无 allUsers）；
# 仅当为 liveops-agent-ui 配置了 Direct VPC Egress 与子网 Private Google Access 时才改为 INGRESS_TRAFFIC_INTERNAL_ONLY。
# mcp_server_ingress      = "INGRESS_TRAFFIC_ALL"

# 可选：启用 Cloud Run 原生 IAP（仅允许指定白名单成员通过浏览器直接访问 UI；个人 @gmail.com 无组织项目见第 4 节说明）
# enable_iap         = true
# iap_access_members = ["user:<OPERATOR_EMAIL>"]

# 可选：启用应用内 Google OIDC 登录与账号级多租户隔离（默认关闭）
# enable_oidc_login         = true
# admin_emails              = "<ADMIN_EMAIL>"
# static_tenant_access_mode = "admin_only"  # admin_only (仅管理员) | all_readonly (所有登录用户只读)

# 可选：V2 视图模式、每日平台托管成本熔断与跨项目静态租户路由（防止 terraform apply 产生环境变量漂移）
# app_edition                   = "auto"  # auto | user | developer
# daily_user_query_limit        = 30      # 0 表示不限制；当前推荐生产基线示例 30
# daily_platform_llm_budget_usd = 5.0     # 0 表示不限制；当前推荐生产基线示例 5.0
# tenant_project_overrides      = { aether_chronicle = "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>" }
```

> **防漂移提示**：
> - 若已通过 `gcloud run services update` 在线上 `liveops-agent-ui` 配置过 `APP_EDITION`、`DAILY_USER_QUERY_LIMIT`、`DAILY_PLATFORM_LLM_BUDGET_USD` 或 `TENANT_PROJECT_OVERRIDES`，后续执行 `terraform plan/apply` 前务必在本地 `terraform.tfvars`（或 `-var`）显式传入对应值，避免被模块默认值（`auto` / `0` / `0` / `{}`）覆盖回退（`tenant_project_overrides` 仅注入 `liveops-agent-ui`，不注入 `liveops-mcp-server`，且严禁在提交至仓库的文件中硬编码真实 GCP Project ID）。
> - `google_cloud_run_v2_service.mcp_server` 与 `google_cloud_run_v2_service.agent_ui` 均已启用 `lifecycle { ignore_changes = [template[0].containers[0].image] }`，首次创建使用占位镜像 `var.cloud_run_image` 后，后续执行 `terraform apply` 不会将 `deploy_cloud_run.yml` 滚动发布的生产镜像回退为 `hello`。

> 若首次在项目内启用 `iap.googleapis.com` 且尚未自动生成 IAP 服务代理账号，可执行一次：
> `gcloud beta services identity create --service=iap.googleapis.com --project="$env:GCP_PROJECT_ID"`，然后再执行 `terraform apply` 为 `service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com` 授予 `roles/run.invoker`。

### Step 1.2：执行 `terraform init` / `plan` / `apply`

```powershell
$env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"

terraform -chdir=infra/terraform/games/chrono_quest init `
  -backend-config="bucket=$($env:GCP_PROJECT_ID)-tfstate" `
  -backend-config="prefix=terraform/state"

terraform -chdir=infra/terraform/games/chrono_quest plan
terraform -chdir=infra/terraform/games/chrono_quest apply
```

执行完成后，记录以下 Terraform outputs 供后续步骤使用：

```powershell
terraform -chdir=infra/terraform/games/chrono_quest output
```

重点关注：
- `artifact_registry_url`：`asia-northeast1-docker.pkg.dev/<PROJECT_ID>/chrono-quest-liveops`
- `mcp_server_url`：严格受 `ai-agent-reader` OIDC IAM 保护的 `liveops-mcp-server` 服务地址
- `agent_ui_url`：IAM / IAP 保护的 `liveops-agent-ui` 服务地址
- `agent_ui_iap_enabled`：是否已开启 `liveops-agent-ui` 原生 IAP
- `agent_ui_oidc_login_enabled`：是否已开启 `liveops-agent-ui` 应用内 Google OIDC 登录
- `streamlit_secrets_secret_id`：开启 OIDC 时创建的 Secret Manager 密钥槽位（如 `chrono-quest-streamlit-secrets-toml`）
- `cloud_run_deployer_service_account_email`：`cloud-run-deployer@<PROJECT_ID>.iam.gserviceaccount.com`

---

## 2. 向 Secret Manager 写入 LLM API Key 版本

Terraform 仅创建密钥容器（`chrono-quest-gemini-api-key`、`chrono-quest-deepseek-api-key`），首次部署前需通过 CLI 安全写入密钥值（**严禁将密钥写入代码、`.tfvars` 或 Git 历史**）：

- **Bash (Linux/macOS)**:
  ```bash
  export GCP_PROJECT_ID="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"

  printf "%s" "<YOUR_GEMINI_API_KEY>" | \
    gcloud secrets versions add chrono-quest-gemini-api-key \
      --data-file=- \
      --project="$GCP_PROJECT_ID"

  printf "%s" "<YOUR_DEEPSEEK_API_KEY>" | \
    gcloud secrets versions add chrono-quest-deepseek-api-key \
      --data-file=- \
      --project="$GCP_PROJECT_ID"
  ```

- **PowerShell (Windows)**:
  ```powershell
  $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"

  "<YOUR_GEMINI_API_KEY>" | gcloud secrets versions add chrono-quest-gemini-api-key `
    --data-file=- --project="$env:GCP_PROJECT_ID"

  "<YOUR_DEEPSEEK_API_KEY>" | gcloud secrets versions add chrono-quest-deepseek-api-key `
    --data-file=- --project="$env:GCP_PROJECT_ID"
  ```

> 如仅使用单一 LLM 提供商，另一个密钥容器可写入占位非空值或空值，避免 Cloud Run 启动时因缺少 `latest` Secret 版本而无法挂载。

---

## 3. 配置 GitHub OIDC 并一键部署 Cloud Run

1. 打开 GitHub 仓库 → **Settings → Environments → `chrono_quest`**。
2. 确认已存在 `GCP_PROJECT_ID`、`GCP_WIF_PROVIDER`，并新增 Environment Secret：
   - **Name**: `GCP_DEPLOY_SERVICE_ACCOUNT`
   - **Secret**: 填入 Step 1.2 输出的 `cloud_run_deployer_service_account_email`
3. 进入 GitHub **Actions → Deploy LiveOps Cloud Run Services（[`.github/workflows/deploy_cloud_run.yml`](../.github/workflows/deploy_cloud_run.yml)）→ Run workflow**：
   - `game_id`：`chrono_quest`（须在 [`games/registry.yaml`](../games/registry.yaml) 中为 `enabled: true`）
   - `image_tag`：留空（自动使用当前 commit 7 位短哈希）或填写自定义版本标签（如 `v2026-12-09`）
4. 工作流将自动通过 OIDC 无密钥认证：
   - 构建根目录 [`Dockerfile`](../Dockerfile) 镜像并推送至 `asia-northeast1-docker.pkg.dev`；
   - 滚动更新 `liveops-mcp-server`（保持 Terraform 配置的 `mcp_server_ingress` 与仅限 `ai-agent-reader` 的 OIDC IAM 鉴权）与 `liveops-agent-ui`（保持 IAM 鉴权，**绝不附加 `--allow-unauthenticated`**）。

---

## 4. 安全访问 Agent UI（Cloud Run 原生 IAP 与 `gcloud run services proxy`）

因为 `liveops-agent-ui` **严禁授予 `allUsers` 公开访问**，生产环境提供两种安全访问方式：

### 方式 A：Cloud Run 原生 IAP（推荐浏览器直接访问，`enable_iap = true`）

当 Terraform 开启 `enable_cloud_run = true` 与 `enable_iap = true` 时：
1. Terraform 自动启用 `iap.googleapis.com`，在 `liveops-agent-ui` 上设置 `iap_enabled = true` 并同步注入环境变量 `REQUIRE_AUTH_HEADER = "true"` 与 `TRUST_IAP_HEADERS = "true"`；
2. 自动向 IAP 服务代理（`service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com`）授予 `roles/run.invoker`，并向 `iap_access_members` 授予 `roles/iap.httpsResourceAccessor`；
3. 访问 `agent_ui_url` 时，IAP 会在请求头注入 `X-Goog-Authenticated-User-Email: accounts.google.com:<OPERATOR_EMAIL>`，`ai_demo/app.py` 仅在 `TRUST_IAP_HEADERS=true` 时采信该请求头，去前缀后结合 `ACTOR_ROLE_MAP` 映射并锁定只读角色（侧边栏仅展示脱敏邮箱，禁止切换角色；无合法身份头且 `REQUIRE_AUTH_HEADER=true` 时直接拦截；非 IAP 场景默认 `TRUST_IAP_HEADERS=false`，完全忽略伪造请求头并保留本地角色下拉框）。
   > 注：当前 IAP 依赖 Cloud Run 原生 `iap_enabled = true` 边界剥离外部伪造头；对多跳反代的 `X-Goog-IAP-JWT-Assertion` JWT 签名密码学校验作为后续增强可选项保留。
4. 如需为特定运营人员分配非默认角色，可在 `liveops-agent-ui` 配置环境变量（JSON 字符串）：
   - `ACTOR_ROLE_MAP='{"<OPERATOR_EMAIL>": "liveops_lead"}'`（仅允许映射到 `default_operator` / `liveops_lead` / `cs_manager`）。

> **重要提示（个人 `@gmail.com` / 无组织 No organization 项目 IAP 限制）**：
> 若操作员使用个人 `@gmail.com` 账号，且目标 GCP 项目未归属 Google Workspace / Cloud Identity 组织（即 **No organization**），开启原生 Cloud Run `--iap`（`enable_iap = true`）后，Google 托管默认 OAuth 客户端会拒绝外部/个人账号并返回 **`You don't have access`**。
> 遇到该情况时，请二选一处理：
> 1. 在 **Google Auth Platform（OAuth 同意屏幕）** 配置 **External** 类型自定义 OAuth Client，并在 **Test users** 中加入允许登录的 `@gmail.com` 账号后再绑定至 IAP；或
> 2. 保持 `enable_iap = false`，使用下方 **方式 B（`gcloud run services proxy`）** 通过 IAM 鉴权隧道安全访问 UI（个人无组织项目可零配置直接打通）。

### 方式 B：IAM 隧道代理（`enable_iap = false` 时使用）

### Step 4.1：为指定运维人员授予最小访问权限（按需执行一次）

```bash
gcloud run services add-iam-policy-binding liveops-agent-ui \
  --region=asia-northeast1 \
  --project="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>" \
  --member="user:<OPERATOR_EMAIL>" \
  --role="roles/run.invoker"
```

### Step 4.2：建立本地加密隧道并打开控制台

```bash
gcloud run services proxy liveops-agent-ui \
  --region=asia-northeast1 \
  --project="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>" \
  --port=8080
```

随后在浏览器打开 `http://localhost:8080`：
- 左侧栏顶部卡片将显示当前激活租户（`chrono_quest`）与工具后端（`Tool Backend: mcp`）；
- 主页面顶部可展开 **「FinOps 与可观测性 (24h Health & Session Budget)」** 面板，查看单次查询 BigQuery 计费进度条（已用 MB / 100 MB）、24 小时运行次数/平均耗时/累计计费/降级率/安全拦截数，以及最近一次工具 Trace 摘要（遥测 JSONL 自动持久化至 `AI_WORKSPACE_BUCKET` 下的 `observability/<game_id>/agent_runs.jsonl`）。

---

## 4.2 启用 Google OIDC 登录与账号级多租户隔离（Option 1）

当需要在浏览器端为不同 Google 账号提供「**先登录、后按账号隔离游戏与对话记忆**」体验（并支持无组织个人 `@gmail.com` 通过外部测试用户登录）时，可开启 `enable_oidc_login = true`：

### Step 4.2.1：创建 Google OAuth 2.0 Web Client

1. 打开 Google Cloud Console → **APIs & Services → Google Auth Platform（OAuth consent screen）**：
   - 若项目未归属 Workspace 组织，User Type 选择 **External**，并将需要登录测试的个人账号加入 **Test users**。
   - 确认包含基础 OIDC Scope：`openid`、`.../auth/userinfo.email`、`.../auth/userinfo.profile`。
2. 进入 **Clients → Create Client → Web application**：
   - **Authorized redirect URIs** 填入应用回调地址（**必须以 `/oauth2callback` 结尾**）：
     - 本地开发：`http://localhost:8501/oauth2callback`（或 Docker Compose `http://localhost:8080/oauth2callback`）
     - Cloud Run 隧道访问：`http://localhost:8080/oauth2callback`
     - Cloud Run 生产域名（若通过 HTTPS 访问）：`https://<YOUR_AGENT_UI_URL>/oauth2callback`
3. 记录生成的 `Client ID` 与 `Client secret`。

### Step 4.2.2：准备 `secrets.toml` 并写入 Secret Manager

参考仓库模板 [`.streamlit/secrets.toml.example`](../.streamlit/secrets.toml.example) 编写本地临时文件（**严禁提交至 Git**）：

```toml
[auth]
redirect_uri = "https://<YOUR_AGENT_UI_URL>/oauth2callback"
cookie_secret = "<RANDOM_32_PLUS_CHAR_SECRET>"
client_id = "<YOUR_GOOGLE_OAUTH_CLIENT_ID>.apps.googleusercontent.com"
client_secret = "<YOUR_GOOGLE_OAUTH_CLIENT_SECRET>"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```

> **为什么挂载到 `/etc/liveops/secrets.toml` 并配置 `STREAMLIT_SECRETS_FILES`？**
> [`Dockerfile`](../Dockerfile) 运行用户为 `root`（`$HOME=/root`），且镜像内已通过 `COPY .streamlit/ ./.streamlit/` 写入 `/app/.streamlit/config.toml`。若将只读 Secret Manager 卷直接挂载到 `/app/.streamlit`，会覆盖镜像自带的主题配置 `config.toml`；若挂载到 `/root/.streamlit`，由于 Secret 卷为只读文件系统，Streamlit 每次 rerun 写入 `/root/.streamlit/machine_id_v4` 时会触发 `OSError: [Errno 30] Read-only file system`。因此 Terraform 将 `<game-slug>-streamlit-secrets-toml` 挂载到 **`/etc/liveops`**（即 `/etc/liveops/secrets.toml`），并设置 `STREAMLIT_SECRETS_FILES=/etc/liveops/secrets.toml`，使 Streamlit 精确读取 OIDC 密钥的同时保持 `/root/.streamlit` 可写并完整保留 `/app/.streamlit/config.toml`。

通过 CLI 将密钥版本写入 Secret Manager（先在 `terraform.tfvars` 设置 `enable_cloud_run = true`、`enable_oidc_login = true`、`admin_emails = "<ADMIN_EMAIL>"` 并执行 `terraform apply` 创建密钥槽位）：

- **Bash (Linux/macOS)**:
  ```bash
  export GCP_PROJECT_ID="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
  gcloud secrets versions add chrono-quest-streamlit-secrets-toml \
    --data-file=.streamlit/secrets.toml \
    --project="$GCP_PROJECT_ID"
  ```
- **PowerShell (Windows)**:
  ```powershell
  $env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
  gcloud secrets versions add chrono-quest-streamlit-secrets-toml `
    --data-file=".streamlit/secrets.toml" `
    --project="$env:GCP_PROJECT_ID"
  ```

### Step 4.2.3：账号级多租户权限矩阵说明

| 角色 / 租户类型 | `STATIC_TENANT_ACCESS_MODE=admin_only`（默认） | `STATIC_TENANT_ACCESS_MODE=all_readonly` |
| :--- | :--- | :--- |
| **普通登录用户（自己创建的 BYOC 游戏）** | 完整权限（查看、分析、编辑、删除、管理共有メンバー） | 同左 |
| **普通登录用户（他人加入 `member_ids` 的共有ゲーム）** | 只读查看 Dashboard / Copilot（不可编辑/删除租户或增删 KB） | 同左 |
| **普通登录用户（内置静态租户如 `chrono_quest`）** | 默认**不可见**（0 租户时显示纯日语「最初のゲームを接続」引导页）；若管理员在侧边栏 **`メンバー・権限管理`** 弹窗中将其加入该游戏只读成员，则可**仅只读访问被授权的那款内置游戏** | 可只读切换查看与分析所有已启用内置游戏 |
| **普通登录用户（历史无 `owner_id` 动态租户）** | **完全不可见、不可访问、不可修改或删除** | 同左 |
| **`ADMIN_EMAILS` / UI 动态管理员** | 全部可见，可在侧边栏 **`メンバー・権限管理`** 一站式管理内置与 BYOC 游戏只读成员（即时保存、零明文邮箱落盘），并可在「編集」界面认领/再分配历史动态租户 | 同左 |
| **`ROOT_ADMIN_EMAILS` ルート管理者**（未设置时自动回退 `ADMIN_EMAILS`） | 拥有管理员全部权限，且可在 **`メンバー・権限管理`** 中任命/解除 UI 动态管理员（环境变量管理员不可从 UI 解除） | 同左 |

---

## 4.5 服务端安全加固与运维环境变量参考

| 环境变量 | 所属服务 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| **`ENABLE_OIDC_LOGIN`** | `agent-ui` | `false`（Terraform `enable_oidc_login=true` 时设为 `true`） | 开启后在 UI 顶部强制执行 Google OIDC 登录门禁并启用账号级租户隔离与 `actor_id = uid_<sha256[:16]>` 锁定。 |
| **`ADMIN_EMAILS`** | `agent-ui` | 空 | 逗号分隔的管理员邮箱白名单（仅在内存中与登录邮箱比对以判定 `is_admin`，绝不持久化至磁盘/GCS）。 |
| **`ROOT_ADMIN_EMAILS`** | `agent-ui` | 空（未设置或全空白时自动回退 `ADMIN_EMAILS`） | 可选。逗号分隔的ルート管理者邮箱白名单（仅内存比对）。拥有在 UI **`メンバー・権限管理`** 弹窗中任命/解除动态管理员的专属权限；与 `ADMIN_EMAILS` 并存时，环境变量级有效管理员集合为二者并集。 |
| **`STATIC_TENANT_ACCESS_MODE`** | `agent-ui` | `admin_only` | 控制开启 OIDC 后内置静态租户（`games/registry.yaml`）的可见性：`admin_only`（仅管理员及 **`メンバー・権限管理`** 单独授权的只读成员可见）或 `all_readonly`（所有登录用户只读）。 |
| **`APP_EDITION`** | `agent-ui` | `auto`（Terraform 变量 `app_edition` 透传） | 控制双视图模式：`auto`（OIDC 开启时普通用户默认极简用户版、管理员默认开发者版且可预览切换；OIDC 关闭时保持开发者版）、`user`（强制极简用户版）、`developer`（强制完整开发者版）。 |
| **`DAILY_USER_QUERY_LIMIT`** | `agent-ui` | 不限制（Terraform 变量 `daily_user_query_limit > 0` 时注入） | 每日单用户使用**平台托管 Key** 的提问次数上限（正整数；用户切换会话 BYOK 时不受平台托管配额限制）。 |
| **`DAILY_PLATFORM_LLM_BUDGET_USD`** | `agent-ui` | 不限制（Terraform 变量 `daily_platform_llm_budget_usd > 0` 时注入） | 每日平台托管 LLM 预算熔断阈值（美元浮点数；达阈值后自动引导次日重置或使用用户自己的 BYOK Key）。 |
| **`OPENAI_API_KEY` / `OPENROUTER_API_KEY` / `CUSTOM_LLM_*`** | `agent-ui` | 空 | 可选多厂商服务端 API Key（仅当希望平台托管对应厂商时注入；支持 `CUSTOM_LLM_API_KEY` / `CUSTOM_LLM_BASE_URL` / `CUSTOM_LLM_MODEL`）。 |
| **`STREAMLIT_SECRETS_FILES`** | `agent-ui` | 空（开启 OIDC 时 Terraform 自动设为 `/etc/liveops/secrets.toml`） | 指定 Streamlit 读取只读 Secret 挂载路径 `/etc/liveops/secrets.toml`，避免挂载 `/root/.streamlit` 触发 `machine_id_v4` 只读报错并保留 `/app/.streamlit/config.toml`。 |
| **`REQUIRE_AUTH_HEADER`** | `agent-ui` | `false`（开启 IAP 时 Terraform 自动设为 `true`） | 为 `true` 时强制要求 `X-Goog-Authenticated-User-Email` 请求头，缺失则 `st.error` + `st.stop()`。 |
| **`TRUST_IAP_HEADERS`** | `agent-ui` | 当 `REQUIRE_AUTH_HEADER=true` 时默认 `true`，否则 `false` | 显式控制是否采信 `X-Goog-Authenticated-User-Email`；为 `false` 时完全忽略该请求头（保留下拉框），防止非 IAP 反代场景伪造头锁定身份。`X-Goog-IAP-JWT-Assertion` 签名校验作为后续可选项保留。 |
| **`ACTOR_ROLE_MAP`** | `agent-ui` | 空 | JSON 映射 `{"<EMAIL>": "<actor_id>"}`，仅支持白名单 `ACTOR_ROLES`；未命中则回退 `default_operator`。 |
| **`TENANT_PROJECT_OVERRIDES`** | `agent-ui` | 空（Terraform 变量 `tenant_project_overrides` 非空时 `jsonencode` 注入） | 运行时 JSON 映射 `{"aether_chronicle": "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"}`，将内置静态租户透明路由至各自独立 GCP 项目（不写入仓库配置文件）。解析优先级：`BYOC gcp_project_id` > `TENANT_PROJECT_OVERRIDES[game_id]` > `GCP_PROJECT_ID`；目标项目与默认 `GCP_PROJECT_ID` 不同时自动安全切换至 `local` 隔离执行器（仅注入 `liveops-agent-ui`，不注入 `liveops-mcp-server`）。 |
| **`ENABLE_BACKGROUND_COPILOT`** | `agent-ui` | `true` | 是否开启 AI コパイロット 后台异步执行（切换 Tab / 浏览看板期间持续在后台运行，并通过按需 `@st.fragment(run_every="2s")` 局部轮询自动回填结果；配合 `liveops-agent-ui` 的 `session_affinity = true` 确保同一浏览器会话始终命中同一实例与内存任务管理器）。设为 `false` 时回退为阻塞式同步执行。 |
| **`AGENT_MAX_INPUT_TOKENS`** | `agent-ui` | `80000` | 单次 ReAct 请求累计输入 Token 软上限；达到后停止工具循环并进入最终合成（非法值自动回退 `80000`）。 |
| **`ENABLE_DETERMINISTIC_ROUTING`** | `agent-ui` | `true` | 是否开启单一语义指标确定性提示路由（命中且无多跳关键词/附件时注入 `canonical_sql` 并将 `max_steps` 收紧为 `min(max_steps, 3)`，仍受全部 SQL 护栏约束）。 |
| **`ALLOW_EXTERNAL_LLM_FALLBACK`** | `agent-ui` | 租户配置（`chrono_quest` 默认 `true`） | 可在运行时覆盖 `games/<game_id>/config.yaml` 的 `allow_external_llm_fallback`；设为 `false` 时 Gemini 503/429/超时不切往 DeepSeek。 |
| **`MCP_AUTH_TOKEN`** | `agent-ui` / `mcp-server` | 空（不启用） | 可选静态 Bearer Token：服务端在 `streamable-http` 下用 `hmac.compare_digest` 校验 `Authorization: Bearer <token>`（未通过返回 `401`）；客户端优先附带该 Token，否则对 `https://*.run.app` 自动获取 Cloud Run OIDC ID Token。 |
| **`MCP_BQ_TIMEOUT_SECONDS`** | `mcp-server` | `30` | 单次 BigQuery `job_timeout_ms` 与 `result(timeout=...)` 超时上限（秒）。 |
| **`MCP_MAX_SESSIONS`** | `mcp-server` | `256` | 会话预算与工具缓存的 LRU 最大容量（超限同步淘汰 budget 与 toolkit）。 |
| **`MCP_SESSION_TTL_SECONDS`** | `mcp-server` | `1800` | 会话空闲淘汰 TTL（秒）。 |
| **`MCP_GLOBAL_HOURLY_BYTES_CAP`** | `mcp-server` | `2147483648`（2 GiB） | 进程级 1 小时滑动窗口 BigQuery 字节总上限（防伪造 `x-session-id` 刷爆账单）。 |

---

## 4.6 多厂商 BYOK 会话内存隔离与反 SSRF 安全边界

V2 版本在 [`ai_demo/text_to_sql_demo.py`](../ai_demo/text_to_sql_demo.py) 中统一抽象了 `LLM_PROVIDER_REGISTRY`，支持 **5 种接入方式**：`gemini`（Google Gemini 原生 SDK）、`deepseek`、`openai`、`openrouter` 以及 `custom`（任意 OpenAI-Compatible HTTPS 端点，如自有网关或兼容代理）。

- **会话级内存 BYOK（`LlmByokConfig`）**：
  - 用户输入的 API Key **仅存于当前浏览器会话内存（`st.session_state`）**，`LlmByokConfig.api_key` 标记 `repr=False`，严禁写入本地磁盘、GCS、遥测 JSONL 或日志；切换角色或关闭会话即自动清除。
  - 当用户显式启用 BYOK 时，若请求失败**绝不静默回退至平台托管 API Key**，避免误扣平台费用或数据意外流向非预期厂商。
- **反 SSRF 传输层加固（`_SafeLlmHttpTransport`）**：
  - 所有 OpenAI-Compatible 请求统一通过 `_create_safe_openai_http_client()` 创建的 `httpx.Client` 发送，强制执行：
    1. 仅允许 `https://` 协议，拒绝内嵌账号密码（`userinfo`）、`query` 或 `fragment` 的端点 URL；
    2. 发起请求前解析 DNS 并校验目标 IP，拒绝回环（`127.0.0.1` / `::1`）、内网私有段、链路本地及云元数据地址（如 `169.254.169.254`），并将解析后的公网 IP **固定（IP pinning）**配合原始 `Host` / TLS `sni_hostname` 发起连接，防止 DNS Rebinding；
    3. 强制 `follow_redirects=False`，拦截所有 `3xx` 重定向（防止开放重定向绕过域名校验）。
- **成本熔断与分账**：
  - 开发者版 `運用・FinOps` 内置按 `game_id` 与不可逆哈希 `actor_id`（`uid_<16hex>`）聚合的 **7 日成本排行表**（`summarize_7d_cost_leaderboard()`），便于及时定位高频调用租户与预算消耗热点。

---

## 5. 主动运维告警推送接入（Slack / Discord / Microsoft Teams / Generic Webhook）

每日巡检代理（[`ai_demo/daily_report_agent.py`](../ai_demo/daily_report_agent.py)）在 `CRITICAL` 数据鲜度拦截与常规日报生成末尾（`Step E`）均会自动调用 [`ai_demo/notifier.py`](../ai_demo/notifier.py) 发送脱敏告警摘要。

### Step 5.1：获取各渠道 HTTPS Webhook URL

| 渠道 (`ALERT_CHANNEL`) | 配置方式 | 载荷格式 |
| :--- | :--- | :--- |
| **`slack`**（默认） | Slack App → Incoming Webhooks → 添加至目标私有频道 | Slack Block Kit |
| **`discord`** | Discord 频道设置 → 整合（Integrations）→ Webhook → 复制 URL | Discord Embed（按 `OK`/`WARNING`/`CRITICAL` 自动着色） |
| **`teams`** | Microsoft Teams 频道 → Workflows（*Post to a channel when a webhook request is received*） | Adaptive Card v1.4 |
| **`generic`** | 任意 HTTPS 告警接收端点（支持内网告警网关代理或临时测试站） | 结构化脱敏 JSON |

### Step 5.2：本地一条命令验证脱敏与连通性（无需 BigQuery / LLM Key）

```powershell
$env:ALERT_CHANNEL = "discord"  # 可选: slack | discord | teams | generic
$env:ALERT_WEBHOOK_URL = "https://<YOUR_WEBHOOK_URL>"

uv run python -c "from ai_demo.notifier import AlertSummary, send_liveops_alert; print(send_liveops_alert(AlertSummary(game_id='chrono_quest', display_name='Chrono Quest', report_date_jst='2026-12-09', severity='WARNING', freshness_status='WARNING', anomaly_status='OK', headline='连通性实测：DAU 波动预警（测试 PII 脱敏 test@example.com）', highlights=('PII 自动脱敏校验', '告警卡片格式验证'))))"
```

预期返回 `NotificationResult(sent=True, skipped=False, ..., status_code=200/204, reason='ok', masked_pii_count=1)`，且接收端消息中邮箱已被替换为 `[MASKED_EMAIL]`。

### Step 5.3：配置到 GitHub Actions 每日定时巡检

1. 打开 GitHub 仓库 → **Settings → Environments → `chrono_quest`**。
2. 在 **Environment secrets** 新增：
   - **Name**: `ALERT_WEBHOOK_URL`
   - **Secret**: 粘贴真实 `https://` Webhook URL
3. 在 **Environment variables** 新增：
   - **Name**: `ALERT_CHANNEL`
   - **Value**: `discord`（或 `slack` / `teams` / `generic`，不填则默认 `slack`）
4. 到 **Actions → Daily Autonomous LiveOps Report → Run workflow（选择 `main` 分支）** 触发验证。

---

## 6. 常见问题排查（Troubleshooting）

| 现象 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| **`invalid_webhook_url`** | URL 非 `https://`、包含内嵌认证、指向内网/回环/元数据 IP（如 `127.0.0.1`、`169.254.169.254`）或存在 3xx 重定向 | `ai_demo/notifier.py` 内置严格反 SSRF 防护；请使用目标平台官方 `https://` 终结点地址。 |
| **日次巡检报 `APITimeoutError`** | 长日报生成耗时超过默认超时或误点旧 Run 的 `Re-run` | 确认使用 `Run workflow` 触发最新 `main`；系统已默认将长日报超时设为 `90s`、Drill-Down/KB 洞察设为 `45s`，也可通过环境变量 `DAILY_REPORT_LLM_TIMEOUT_SECONDS` 进一步调整。 |
| **Cloud Run 启动报 Secret 挂载失败** | Secret 容器尚未写入任何版本（`latest` 不存在） | 按第 2 节执行 `gcloud secrets versions add` 写入密钥版本后重新部署。 |
| **直接打开 Cloud Run URL 报 `403 Forbidden`** | 预期安全行为（`liveops-agent-ui` 禁止 `allUsers` 公开访问） | 请按第 4 节授予本人 `roles/run.invoker` 并通过 `gcloud run services proxy` 访问。 |
| **`agent-ui` 调用 MCP 报 `HTTPStatusError: ... 404 Not Found`** | `liveops-mcp-server` 设置了 `INGRESS_TRAFFIC_INTERNAL_ONLY`，但 `liveops-agent-ui` 未配置 Direct VPC Egress / VPC Connector，导致 Cloud Run 前端直接拦截跨服务请求 | 使用默认 `mcp_server_ingress = "INGRESS_TRAFFIC_ALL"`（仍强制 `ai-agent-reader` OIDC IAM 校验），或先为 `liveops-agent-ui` 配置 Direct VPC Egress 与子网 Private Google Access 再切换为 `INGRESS_TRAFFIC_INTERNAL_ONLY`。（`McpToolAdapter` 已展开 `ExceptionGroup`，UI 与日志会直接显示底层 HTTP 状态码。） |
| **开启原生 IAP 后访问 UI 报 `You don't have access`** | 个人 `@gmail.com` / 无组织（No organization）项目启用原生 `--iap` 时，Google 托管默认 OAuth 客户端拒绝外部/个人账号 | 在 Google Auth Platform 配置 External 自定义 OAuth Client 并将账号加入 Test users，或将 `enable_iap` 设为 `false` 改用第 4 节方式 B `gcloud run services proxy`。 |
| **Copilot 提示已达每日提问次数或平台预算上限** | 触发 `DAILY_USER_QUERY_LIMIT` 或 `DAILY_PLATFORM_LLM_BUDGET_USD` 平台托管熔断 | 次日自动重置；急需继续分析时可在界面输入自己的临时 BYOK API Key（仅存内存、不落盘），或由管理员按需调整 Terraform 变量后重新应用。 |
| **自定义 LLM 端点报 SSRF 拦截错误** | Custom `base_url` 非 `https://`、包含 `userinfo`/`query`/`fragment`、解析到内网/元数据 IP，或返回 `3xx` 重定向 | `_SafeLlmHttpTransport` 默认拦截不安全端点；请使用公网直连的合法 `https://` OpenAI-Compatible API 根路径（如 `https://api.example.com/v1`）。 |
