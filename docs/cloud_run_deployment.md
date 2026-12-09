# 日本区 Cloud Run 生产托管与主动告警接入 Runbook（Cloud Run & Alerting Guide）

本文档为 `liveops-agent` 平台在 **Google Cloud 东京区域（`asia-northeast1`）** 启用 Cloud Run v2 生产托管（`liveops-mcp-server` + `liveops-agent-ui`）、配置 Secret Manager 与 GitHub OIDC 自动部署、使用 IAM 鉴权安全代理访问 UI，以及接入 Slack / Discord / Microsoft Teams / Generic Webhook 主动巡检告警的标准操作手册。

---

## 0. 安全与成本架构基线

所有云端生产托管资源均严格遵循 [`AGENTS.md`](../AGENTS.md) 与以下默认安全基线：

| 组件 / 维度 | 默认配置 / 安全红线 | 说明 |
| :--- | :--- | :--- |
| **Terraform 开关** | `enable_cloud_run = false`（默认关闭） | 保持向后兼容，对既有已上线 `chrono_quest` 资源零破坏性变更；仅在显式开启后按需创建云端托管资源。 |
| **`liveops-mcp-server`** | `ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY"` | 强制仅允许同 GCP 项目内网调用，绑定只读 `ai-agent-reader` SA，仅向 `ai-agent-reader` 授予 `roles/run.invoker`。 |
| **`liveops-agent-ui`** | IAM 鉴权（**严禁 `allUsers` / `allAuthenticatedUsers`**） | 绑定只读 `ai-agent-reader` SA，通过 `TOOL_BACKEND=mcp` 调用内网 MCP 服务；运维人员通过 `gcloud run services proxy` 隧道访问。 |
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
```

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
- `mcp_server_url`：内网 `liveops-mcp-server` 服务地址
- `agent_ui_url`：IAM 保护的 `liveops-agent-ui` 服务地址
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
   - 滚动更新 `liveops-mcp-server`（保持 `INGRESS_TRAFFIC_INTERNAL_ONLY`）与 `liveops-agent-ui`（保持 IAM 鉴权，**绝不附加 `--allow-unauthenticated`**）。

---

## 4. 通过 IAM 鉴权安全访问 Agent UI（`gcloud run services proxy`）

因为 `liveops-agent-ui` **严禁授予 `allUsers` 公开访问**，运维与数据分析师需具备该服务的 `roles/run.invoker` IAM 权限，然后通过本地安全代理访问：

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
