# 東京リージョン Cloud Run ホスティング＆アラート連携 Runbook（Cloud Run & Alerting Guide）

本ドキュメントは、`liveops-agent` プラットフォームを **Google Cloud 東京リージョン（`asia-northeast1`）** の Cloud Run v2 上でホスティング（`liveops-mcp-server` + `liveops-agent-ui`）し、Secret Manager・GitHub OIDC キーレスデプロイ・IAM / IAP / Google OIDC による安全な UI アクセス、ならびに Slack / Discord / Microsoft Teams / Generic Webhook への日次アラート通知を構築するための標準運用手順書（Runbook）です。

---

## 0. セキュリティ・コスト設計ベースライン

クラウド上のホスティングリソースは、すべて [`AGENTS.md`](../AGENTS.md) および以下のデフォルト安全基準に従います。

| コンポーネント / 観点 | デフォルト設定 / セキュリティ基準 | 解説 |
| :--- | :--- | :--- |
| **Terraform 機能トグル** | `enable_cloud_run = false`、`enable_iap = false`、`enable_oidc_login = false`（デフォルト無効） | 既存リソースへの破壊的変更を避けるためのオプトイン設計。必要に応じて Cloud Run・ネイティブ IAP・Google OIDC アプリ内ログインを段階的に有効化できます。 |
| **`liveops-mcp-server`** | `mcp_server_ingress = "INGRESS_TRAFFIC_ALL"`（デフォルト）＋厳格な `ai-agent-reader` OIDC IAM / 任意 `MCP_AUTH_TOKEN` ＋イメージ保護 | `roles/run.invoker` は **`ai-agent-reader` SA のみに付与（`allUsers` 厳禁）**。クライアントは Cloud Run OIDC ID トークン（または `MCP_AUTH_TOKEN` Bearer トークン）を自動付与します。Direct VPC Egress / VPC Connector 未設定のまま `INGRESS_TRAFFIC_INTERNAL_ONLY` にすると `agent-ui` からの通信が Cloud Run フロントエンドで HTTP 404 として遮断されるため、デフォルトは `INGRESS_TRAFFIC_ALL` ＋厳格な OIDC IAM とし、Direct VPC Egress およびサブネットの Private Google Access を構成した環境でのみ `INGRESS_TRAFFIC_INTERNAL_ONLY` を有効化します。`lifecycle { ignore_changes = [template[0].containers[0].image] }` により、後続の `terraform apply` で CI/CD デプロイ済みイメージが初期プレースホルダ `hello` へ巻き戻る事故を防ぎます。サーバー内ではスレッドセーフな LRU+TTL セッション予算とプロセス単位の 1 時間スキャン上限を適用します。 |
| **`liveops-agent-ui`** | IAM 認証またはネイティブ IAP（**`allUsers` / `allAuthenticatedUsers` 厳禁**）＋ `session_affinity = true` ＋イメージ保護 | `ai-agent-reader` SA で稼働し、`TOOL_BACKEND=mcp` 経由で MCP サーバーを呼び出します。`template` ブロックで `session_affinity = true` を有効化することで、AI コパイロットのバックグラウンド実行スレッドとブラウザの WebSocket / 2 秒間隔の局所ポーリングが常に同一インスタンスへルーティングされます。`lifecycle { ignore_changes = [template[0].containers[0].image] }` により `deploy_cloud_run.yml` で更新したイメージタグの巻き戻りを防止します。アクセス方式は `gcloud run services proxy` トンネル、または `enable_iap = true` による Cloud Run ネイティブ IAP（`REQUIRE_AUTH_HEADER=true` と `TRUST_IAP_HEADERS=true` を自動注入）を選択できます。 |
| **スケール・トゥ・ゼロ（Scale-to-Zero）** | `min_instance_count = 0`、`max_instance_count = 2` | アイドル時は自動で 0 インスタンスまで縮小し、常時起動による無駄な課金を防ぎます。 |
| **Secret Manager** | Terraform ではシークレット容器のみ作成（**`secret_version` 作成禁止**） | レプリケーションは東京リージョン `asia-northeast1` に固定し、リソースレベルの `roles/secretmanager.secretAccessor` を `ai-agent-reader` のみに付与します。実際の API キーは運用者が CLI から登録します。 |
| **OIDC キーレスデプロイ** | `cloud-run-deployer` SA + GitHub WIF | リポジトリ単位の `artifactregistry.writer`、プロジェクト単位の `run.developer`、`ai-agent-reader` に対する `iam.serviceAccountUser`、および本リポジトリの `main` 上の `deploy_cloud_run.yml` のみを信頼する WIF バインディングのみを付与し、**静的 JSON キーを一切発行しません**。 |
| **日次アラート通知** | `ai_demo/notifier.py`（HTTPS 強制＋SSRF 対策＋自動 PII マスキング） | `slack` / `discord` / `teams` / `generic` に対応。`ALERT_WEBHOOK_URL` 未設定時は安全にスキップされ、日次レポート保存や HITL PR 作成を妨げません。 |

---

## 1. Terraform による東京リージョン Cloud Run 基盤の有効化

以下は初期検証テナント `chrono_quest` を例にした手順です（他タイトルの場合は `chrono_quest` を `<game_id>` に読み替えてください）。

### Step 1.1：ローカル `terraform.tfvars` の準備（Git コミット厳禁）

リモート TFState バケットの初期化が完了していることを確認し（[`docs/multi_game_onboarding.md`](multi_game_onboarding.md) 参照）、ローカルの `infra/terraform/games/chrono_quest/terraform.tfvars`（またはリポジトリ外に配置した `.tfvars` ファイル）に以下を設定します。

```hcl
project_id              = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"
enable_cloud_run        = true
cloud_run_min_instances = 0
cloud_run_max_instances = 2
# デフォルトの INGRESS_TRAFFIC_ALL でも ai-agent-reader の IAM OIDC 認証が必須です（allUsers 不可）。
# liveops-agent-ui に Direct VPC Egress とサブネット Private Google Access を構成した場合のみ INGRESS_TRAFFIC_INTERNAL_ONLY へ切り替えてください。
# mcp_server_ingress      = "INGRESS_TRAFFIC_ALL"

# 任意：Cloud Run ネイティブ IAP を有効化（許可メンバーのみブラウザ直アクセス可。個人の @gmail.com / 組織なしプロジェクトの制約は第 4 節を参照）
# enable_iap         = true
# iap_access_members = ["user:<OPERATOR_EMAIL>"]

# 任意：アプリ内 Google OIDC ログインおよびアカウント単位マルチテナント分離を有効化（デフォルト無効）
# enable_oidc_login         = true
# admin_emails              = "<ADMIN_EMAIL>"
# static_tenant_access_mode = "admin_only"  # admin_only (管理者と許可メンバーのみ) | all_readonly (全ログインユーザー読み取り専用)

# 任意：V2 ビュー切替、日次プラットフォーム利用上限、クロスプロジェクト静的テナントルーティング（terraform apply 時のドリフト防止用）
# app_edition                   = "auto"  # auto | user | developer
# daily_user_query_limit        = 30      # 0 で無制限。推奨ベースライン例: 30
# daily_platform_llm_budget_usd = 5.0     # 0 で無制限。推奨ベースライン例: 5.0
# tenant_project_overrides      = { aether_chronicle = "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>" }
```

> **ドリフト防止の注意点**：
> - `gcloud run services update` で稼働中の `liveops-agent-ui` に `APP_EDITION`、`DAILY_USER_QUERY_LIMIT`、`DAILY_PLATFORM_LLM_BUDGET_USD`、`TENANT_PROJECT_OVERRIDES` を設定している場合、後続の `terraform plan/apply` 実行前には必ずローカルの `terraform.tfvars`（または `-var`）で同じ値を明示してください。これにより、モジュール既定値（`auto` / `0` / `0` / `{}`）への上書きロールバックを防げます（`tenant_project_overrides` は `liveops-agent-ui` にのみ注入され、`liveops-mcp-server` には注入されません。また、実在の GCP Project ID をリポジトリ管理ファイルへ直接記載することは厳禁です）。
> - `google_cloud_run_v2_service.mcp_server` と `google_cloud_run_v2_service.agent_ui` はどちらも `lifecycle { ignore_changes = [template[0].containers[0].image] }` を備えているため、初回作成後の `terraform apply` で `deploy_cloud_run.yml` がデプロイしたイメージがプレースホルダ `hello` へ巻き戻ることはありません。

> プロジェクト内で初めて `iap.googleapis.com` を有効化し、IAP サービスエージェントが未生成の場合は、先に一度以下を実行してから `terraform apply` を流して `service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com` へ `roles/run.invoker` を付与してください。  
> `gcloud beta services identity create --service=iap.googleapis.com --project="$env:GCP_PROJECT_ID"`

### Step 1.2：`terraform init` / `plan` / `apply` の実行

```powershell
$env:GCP_PROJECT_ID = "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>"

terraform -chdir=infra/terraform/games/chrono_quest init `
  -backend-config="bucket=$($env:GCP_PROJECT_ID)-tfstate" `
  -backend-config="prefix=terraform/state"

terraform -chdir=infra/terraform/games/chrono_quest plan
terraform -chdir=infra/terraform/games/chrono_quest apply
```

適用後、後続ステップで使う Terraform outputs を確認します。

```powershell
terraform -chdir=infra/terraform/games/chrono_quest output
```

主な確認項目：
- `artifact_registry_url`：`asia-northeast1-docker.pkg.dev/<PROJECT_ID>/chrono-quest-liveops`
- `mcp_server_url`：`ai-agent-reader` の OIDC IAM で保護された `liveops-mcp-server` エンドポイント
- `agent_ui_url`：IAM / IAP で保護された `liveops-agent-ui` エンドポイント
- `agent_ui_iap_enabled`：`liveops-agent-ui` のネイティブ IAP 有効状態
- `agent_ui_oidc_login_enabled`：`liveops-agent-ui` の Google OIDC アプリ内ログイン有効状態
- `streamlit_secrets_secret_id`：OIDC 有効時に作成される Secret Manager 容器 ID（例：`chrono-quest-streamlit-secrets-toml`）
- `cloud_run_deployer_service_account_email`：`cloud-run-deployer@<PROJECT_ID>.iam.gserviceaccount.com`

---

## 2. Secret Manager への LLM API キー登録

Terraform が作成するのはシークレット容器（`chrono-quest-gemini-api-key`、`chrono-quest-deepseek-api-key`）のみです。初回デプロイ前に CLI から安全にバージョンを追加してください（**コード、`.tfvars`、Git 履歴へのキー記載は厳禁**）。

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

> 単一の LLM プロバイダのみ利用する場合でも、Cloud Run 起動時の `latest` バージョン欠如によるマウント失敗を避けるため、もう一方の容器にもプレースホルダ値または空値を登録しておいてください。

---

## 3. GitHub OIDC 設定と Cloud Run ワンクリックデプロイ

1. GitHub リポジトリの **Settings → Environments → `chrono_quest`** を開きます。
2. `GCP_PROJECT_ID`（リポジトリ共通構成を使う場合はリポジトリ側 Secret）および `GCP_WIF_PROVIDER` が設定済みであることを確認し、以下の Environment Secret を追加します。
   - **Name**: `GCP_DEPLOY_SERVICE_ACCOUNT`
   - **Secret**: Step 1.2 で出力された `cloud_run_deployer_service_account_email`
3. **Actions → Deploy LiveOps Cloud Run Services（[`.github/workflows/deploy_cloud_run.yml`](../.github/workflows/deploy_cloud_run.yml)）→ Run workflow** を **`main` ブランチ**で実行します（`cloud-run-deployer` SA は `main` 上の `deploy_cloud_run.yml` のみを信頼するため、他のブランチや他のワークフローからの実行は認証エラーになります）。
   - `game_id`：`chrono_quest`（[`games/registry.yaml`](../games/registry.yaml) で `enabled: true` であること）
   - `image_tag`：空欄（現在コミットの 7 桁短縮ハッシュを自動採用）または任意のタグ（例：`v2026-12-09`）
4. ワークフローは OIDC キーレス認証で以下を自動実行します。
   - ルートの [`Dockerfile`](../Dockerfile) をビルドし、`asia-northeast1-docker.pkg.dev` へプッシュ
   - `liveops-mcp-server`（Terraform で構成した `mcp_server_ingress` と `ai-agent-reader` 限定 OIDC IAM を維持）および `liveops-agent-ui`（IAM 認証を維持し、**`--allow-unauthenticated` は一切付与しない**）をローリング更新

---

## 4. Agent UI への安全なアクセス（Cloud Run ネイティブ IAP と `gcloud run services proxy`）

`liveops-agent-ui` は **`allUsers` による公開アクセスを禁止**しているため、運用環境では次の 2 通りのアクセス方式を提供します。

### 方式 A：Cloud Run ネイティブ IAP（ブラウザ直アクセス向け、`enable_iap = true`）

Terraform で `enable_cloud_run = true` および `enable_iap = true` を設定すると、以下が自動構成されます。
1. `iap.googleapis.com` を有効化し、`liveops-agent-ui` に `iap_enabled = true` と環境変数 `REQUIRE_AUTH_HEADER = "true"`・`TRUST_IAP_HEADERS = "true"` を自動設定。
2. IAP サービスエージェント（`service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com`）へ `roles/run.invoker`、指定された `iap_access_members` へ `roles/iap.httpsResourceAccessor` を付与。
3. `agent_ui_url` へのアクセス時に IAP が `X-Goog-Authenticated-User-Email: accounts.google.com:<OPERATOR_EMAIL>` を付与します。`ai_demo/app.py` は `TRUST_IAP_HEADERS=true` の場合に限りこのヘッダーを信頼し、プレフィックス除去後に `ACTOR_ROLE_MAP` でロールを固定します（サイドバーにはマスク済みメールアドレスのみ表示し、ロール切替を禁止。正規の認証ヘッダーがなく `REQUIRE_AUTH_HEADER=true` の場合は即座にブロック。非 IAP 環境ではデフォルト `TRUST_IAP_HEADERS=false` とし、偽装ヘッダーを無視してローカルのロール切替 UI を維持します）。
   > 補足：現在は Cloud Run ネイティブ `iap_enabled = true` 境界による外部ヘッダー剥離に依拠しています。多段リバースプロキシ構成向けの `X-Goog-IAP-JWT-Assertion` 署名検証は将来の拡張オプションとして位置づけています。
4. 特定の運用担当者にデフォルト以外のロールを割り当てる場合は、`liveops-agent-ui` に JSON 形式の環境変数を設定します。
   - `ACTOR_ROLE_MAP='{"<OPERATOR_EMAIL>": "liveops_lead"}'`（指定可能な値は `default_operator` / `liveops_lead` / `cs_manager` のみ）

> **重要（個人の `@gmail.com` / 組織なしプロジェクトにおける IAP の制限）**：
> Google Workspace / Cloud Identity 組織に属さない GCP プロジェクト（**No organization**）で個人の `@gmail.com` アカウントからネイティブ Cloud Run `--iap`（`enable_iap = true`）へアクセスすると、Google マネージド既定 OAuth クライアントにより **`You don't have access`** が返されます。
> この場合は次のいずれかで対応してください。
> 1. **Google Auth Platform（OAuth 同意画面）** で **External** タイプのカスタム OAuth クライアントを作成し、許可する `@gmail.com` を **Test users** に追加したうえで IAP へ紐付ける。
> 2. `enable_iap = false` のまま、下記 **方式 B（`gcloud run services proxy`）** で IAM 認証済みトンネル経由アクセスを行う（個人・組織なしプロジェクトでも追加設定なしで利用可能）。

### 方式 B：IAM トンネルプロキシ（`enable_iap = false` の場合）

#### Step 4.1：運用担当者へ最小アクセス権限を付与（初回のみ）

```bash
gcloud run services add-iam-policy-binding liveops-agent-ui \
  --region=asia-northeast1 \
  --project="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>" \
  --member="user:<OPERATOR_EMAIL>" \
  --role="roles/run.invoker"
```

#### Step 4.2：ローカル暗号化トンネルを起動してブラウザで開く

```bash
gcloud run services proxy liveops-agent-ui \
  --region=asia-northeast1 \
  --project="<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>" \
  --port=8080
```

ブラウザで `http://localhost:8080` を開くと、以下が確認できます。
- サイドバー上部に現在のアクティブテナント（`chrono_quest`）とツールバックエンド（`Tool Backend: mcp`）が表示されます。
- 開発者版の **`運用・FinOps`** タブでは、1 クエリあたりの BigQuery スキャン課金状況（使用 MB / 100 MB 上限）、直近 24 時間の実行回数・平均応答時間・累計課金・フォールバック率・セキュリティブロック数、および直近のツール実行トレースを確認できます（テレメトリ JSONL は `AI_WORKSPACE_BUCKET` 配下の `observability/<game_id>/agent_runs.jsonl` へ自動永続化されます）。

---

## 4.2 Google OIDC ログイン＆アカウント単位マルチテナント分離（Option 1）

ブラウザ上で Google アカウントごとに「**ログイン後に担当タイトルと会話履歴を厳格に分離する**」運用を行う場合（組織に属さない個人 `@gmail.com` も External テストユーザーとしてログイン可能）は、`enable_oidc_login = true` を有効化します。

### Step 4.2.1：Google OAuth 2.0 Web クライアントの作成

1. Google Cloud Console の **APIs & Services → Google Auth Platform（OAuth consent screen）** を開きます。
   - Workspace 組織外プロジェクトでは User Type に **External** を選び、ログインを許可するアカウントを **Test users** に登録します。
   - 基本 OIDC スコープ（`openid`、`.../auth/userinfo.email`、`.../auth/userinfo.profile`）が含まれていることを確認します。
2. **Clients → Create Client → Web application** へ進みます。
   - **Authorized redirect URIs** にコールバック URL（**末尾は必ず `/oauth2callback`**）を登録します。
     - ローカル開発：`http://localhost:8501/oauth2callback`（Docker Compose 利用時は `http://localhost:8080/oauth2callback`）
     - Cloud Run プロキシ経由：`http://localhost:8080/oauth2callback`
     - Cloud Run HTTPS 直接アクセス：`https://<YOUR_AGENT_UI_URL>/oauth2callback`
3. 発行された `Client ID` と `Client secret` を控えます。

### Step 4.2.2：`secrets.toml` の作成と Secret Manager への登録

テンプレート [`.streamlit/secrets.toml.example`](../.streamlit/secrets.toml.example) を参考にローカルの一時ファイルを作成します（**Git コミット厳禁**）。

```toml
[auth]
redirect_uri = "https://<YOUR_AGENT_UI_URL>/oauth2callback"
cookie_secret = "<RANDOM_32_PLUS_CHAR_SECRET>"
client_id = "<YOUR_GOOGLE_OAUTH_CLIENT_ID>.apps.googleusercontent.com"
client_secret = "<YOUR_GOOGLE_OAUTH_CLIENT_SECRET>"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```

> **`/etc/liveops/secrets.toml` へマウントし `STREAMLIT_SECRETS_FILES` を指定する理由**  
> [`Dockerfile`](../Dockerfile) は `root` ユーザー（`$HOME=/root`）で動作し、`COPY .streamlit/ ./.streamlit/` によりイメージ内の `/app/.streamlit/config.toml` にライトフラットテーマ設定を同梱しています。読み取り専用の Secret Manager ボリュームを `/app/.streamlit` に直接マウントすると `config.toml` が隠れてしまい、`/root/.streamlit` にマウントすると Streamlit の rerun ごとに `/root/.streamlit/machine_id_v4` を書き込もうとして `OSError: [Errno 30] Read-only file system` が発生します。これを防ぐため、Terraform では `<game-slug>-streamlit-secrets-toml` を **`/etc/liveops`**（`/etc/liveops/secrets.toml`）へマウントし、`STREAMLIT_SECRETS_FILES=/etc/liveops/secrets.toml` を注入することで、テーマ設定と `/root/.streamlit` の書き込み可能性を保ったまま OIDC シークレットを読み込んでいます。

あらかじめ `terraform.tfvars` で `enable_cloud_run = true`、`enable_oidc_login = true`、`admin_emails = "<ADMIN_EMAIL>"` を指定して `terraform apply` でシークレット容器を作成したあと、CLI でバージョンを追加します。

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

### Step 4.2.3：アカウント単位マルチテナント権限マトリクス

| ロール / テナント種別 | `STATIC_TENANT_ACCESS_MODE=admin_only`（デフォルト） | `STATIC_TENANT_ACCESS_MODE=all_readonly` |
| :--- | :--- | :--- |
| **一般ログインユーザー（自身が作成した BYOC ゲーム）** | フル権限（閲覧・分析・編集・削除・共有メンバー管理） | 同左 |
| **一般ログインユーザー（他者から `member_ids` に追加された共有ゲーム）** | ダッシュボード / AI コパイロットの閲覧専用（テナント編集・削除・KB 変更は不可） | 同左 |
| **一般ログインユーザー（組込静的テナント例：`chrono_quest`）** | デフォルト**非表示**（閲覧可能テナント 0 件時は日本語の「最初のゲームを接続」画面を表示）。管理者がサイドバーの **`メンバー・権限管理`** モーダルから対象タイトルの閲覧メンバーに追加した場合のみ、**許可された組込ゲームだけを読み取り専用で閲覧可能** | 有効化されたすべての組込ゲームを読み取り専用で切替・閲覧可能 |
| **一般ログインユーザー（`owner_id` 未設定のレガシー動的テナント）** | **完全に非表示・アクセス不可・編集および削除不可** | 同左 |
| **`ADMIN_EMAILS` / UI 動的管理者** | 全テナントを閲覧可能。サイドバーの **`メンバー・権限管理`** から組込・BYOC 双方の閲覧メンバーを一元管理（即時保存・平文メール永続化なし）でき、「編集」画面からレガシー動的テナントのオーナー割当・再割当も可能 | 同左 |
| **`ROOT_ADMIN_EMAILS` ルート管理者**（未設定時は `ADMIN_EMAILS` へ自動フォールバック） | 管理者権限すべてに加え、**`メンバー・権限管理`** モーダルから UI 動的管理者の追加・解除が可能（環境変数で指定された管理者は UI から解除不可） | 同左 |

---

## 4.5 セキュリティ強化＆運用環境変数リファレンス

| 環境変数 | 対象サービス | デフォルト値 | 説明 |
| :--- | :--- | :--- | :--- |
| **`ENABLE_OIDC_LOGIN`** | `agent-ui` | `false`（Terraform `enable_oidc_login=true` で `true`） | UI 入口で Google OIDC ログインを必須化し、アカウント単位のテナント分離および `actor_id = uid_<sha256[:16]>` 固定を有効化します。 |
| **`ADMIN_EMAILS`** | `agent-ui` | 空 | カンマ区切りの管理者メールアドレス一覧（メモリ上での照合のみに使用し、ディスクや GCS には一切保存しません）。 |
| **`ROOT_ADMIN_EMAILS`** | `agent-ui` | 空（未設定・空欄時は `ADMIN_EMAILS` へ自動フォールバック） | 任意。カンマ区切りのルート管理者メールアドレス一覧（メモリ照合のみ）。UI の **`メンバー・権限管理`** モーダルで動的管理者を任命・解除する専用権限を持ちます。`ADMIN_EMAILS` と併用時、環境変数レベルの有効管理者は両者の和集合になります。 |
| **`STATIC_TENANT_ACCESS_MODE`** | `agent-ui` | `admin_only` | OIDC 有効時の組込静的テナント（`games/registry.yaml`）の可視性を制御します。`admin_only`（管理者および **`メンバー・権限管理`** で個別許可された閲覧メンバーのみ）または `all_readonly`（全ログインユーザー閲覧専用）。 |
| **`APP_EDITION`** | `agent-ui` | `auto`（Terraform 変数 `app_edition` から透過） | デュアルビューを制御します。`auto`（OIDC 有効時は一般ユーザーをシンプルなユーザー版、管理者を開発者版かつプレビュー切替可とし、OIDC 無効時は開発者版を維持）、`user`（ユーザー版固定）、`developer`（開発者版固定）。 |
| **`DAILY_USER_QUERY_LIMIT`** | `agent-ui` | 無制限（Terraform `daily_user_query_limit > 0` で注入） | 1 ユーザーあたり 1 日の**プラットフォーム共有キー**利用質問回数の上限（正の整数。セッション BYOK 利用時は対象外）。 |
| **`DAILY_PLATFORM_LLM_BUDGET_USD`** | `agent-ui` | 無制限（Terraform `daily_platform_llm_budget_usd > 0` で注入） | プラットフォーム共有 LLM の 1 日あたり予算上限（USD 浮動小数）。上限到達時は翌日の自動リセットまたはユーザー自身の BYOK 利用を案内します。 |
| **`OPENAI_API_KEY` / `OPENROUTER_API_KEY` / `CUSTOM_LLM_*`** | `agent-ui` | 空 | 任意のプロバイダ用サーバー側 API キー（プラットフォーム側で共有提供したい場合のみ設定。`CUSTOM_LLM_API_KEY` / `CUSTOM_LLM_BASE_URL` / `CUSTOM_LLM_MODEL` をサポート）。 |
| **`STREAMLIT_SECRETS_FILES`** | `agent-ui` | 空（OIDC 有効時に Terraform が `/etc/liveops/secrets.toml` を自動設定） | Streamlit が読み込む読み取り専用シークレットのパス。`/root/.streamlit` へのマウントによる `machine_id_v4` 書き込みエラーを避けつつ `/app/.streamlit/config.toml` を保持します。 |
| **`REQUIRE_AUTH_HEADER`** | `agent-ui` | `false`（IAP 有効時に Terraform が `true` を自動設定） | `true` のとき `X-Goog-Authenticated-User-Email` ヘッダーを必須とし、欠落時は `st.error` + `st.stop()` で停止します。 |
| **`TRUST_IAP_HEADERS`** | `agent-ui` | `REQUIRE_AUTH_HEADER=true` 時は `true`、それ以外は `false` | `X-Goog-Authenticated-User-Email` を信頼するかを明示制御します。`false` の場合は同ヘッダーを完全に無視してローカルのロール切替 UI を維持し、非 IAP 環境でのヘッダー偽装を防ぎます。 |
| **`ACTOR_ROLE_MAP`** | `agent-ui` | 空 | `{"<EMAIL>": "<actor_id>"}` 形式の JSON マップ。許可済み `ACTOR_ROLES` のみ有効で、未一致時は `default_operator` へフォールバックします。 |
| **`TENANT_PROJECT_OVERRIDES`** | `agent-ui` | 空（Terraform `tenant_project_overrides` 非空時に `jsonencode` で注入） | `{"aether_chronicle": "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"}` 形式の実行時 JSON マップ。リポジトリ設定に実 Project ID を書かずに組込静的テナントを独立 GCP プロジェクトへ透過ルーティングします。優先順位は `BYOC gcp_project_id` > `TENANT_PROJECT_OVERRIDES[game_id]` > `GCP_PROJECT_ID`。対象プロジェクトが既定の `GCP_PROJECT_ID` と異なる場合は安全のため `local` 分離エグゼキュータへ自動切替します（`liveops-agent-ui` のみに注入し、`liveops-mcp-server` には注入しません）。 |
| **`ENABLE_BACKGROUND_COPILOT`** | `agent-ui` | `true` | AI コパイロットのバックグラウンド非同期実行を有効にします（他タブ閲覧中も裏側で継続実行し、オンデマンド `@st.fragment(run_every="2s")` ポーリングで結果を自動反映。`liveops-agent-ui` の `session_affinity = true` と併用して同一インスタンスへルーティング）。`false` で同期ブロッキング実行へフォールバック。 |
| **`AGENT_MAX_INPUT_TOKENS`** | `agent-ui` | `80000` | 1 回の ReAct リクエストにおける累計入力トークン数のソフト上限。超過時はツール呼び出しループを打ち切って最終回答生成へ移ります（不正値は `80000` にフォールバック）。 |
| **`ENABLE_DETERMINISTIC_ROUTING`** | `agent-ui` | `true` | 単一セマンティック指標に関する質問への決定論的ヒントルーティングを有効にします（該当かつ多段階キーワード・添付なしの場合に `canonical_sql` を注入し、`max_steps` を `min(max_steps, 3)` に制限。すべての SQL ガードレールは継続適用）。 |
| **`ALLOW_EXTERNAL_LLM_FALLBACK`** | `agent-ui` | テナント設定値（`chrono_quest` は `true`） | 実行時に `games/<game_id>/config.yaml` の `allow_external_llm_fallback` を上書きします。`false` にすると Gemini の 503/429/タイムアウト時に DeepSeek へフォールバックしません。 |
| **`MCP_AUTH_TOKEN`** | `agent-ui` / `mcp-server` | 空（無効） | 任意の静的 Bearer トークン。サーバー側（`streamable-http`）は `hmac.compare_digest` で `Authorization: Bearer <token>` を検証（不一致は `401`）。クライアント側は本トークンを優先し、未設定かつ `https://*.run.app` 宛ての場合は Cloud Run OIDC ID トークンを自動取得します。 |
| **`MCP_BQ_TIMEOUT_SECONDS`** | `mcp-server` | `30` | 単一 BigQuery クエリの `job_timeout_ms` および `result(timeout=...)` タイムアウト上限（秒）。 |
| **`MCP_MAX_SESSIONS`** | `mcp-server` | `256` | セッション予算・ツールキャッシュの LRU 最大保持数（超過時は budget と toolkit を同時に破棄）。 |
| **`MCP_SESSION_TTL_SECONDS`** | `mcp-server` | `1800` | アイドルセッションの自動破棄 TTL（秒）。 |
| **`MCP_GLOBAL_HOURLY_BYTES_CAP`** | `mcp-server` | `2147483648`（2 GiB） | プロセス単位の 1 時間スライディングウィンドウ BigQuery スキャン上限（`x-session-id` 偽装による課金スパイク防止）。 |

---

## 4.6 マルチプロバイダ BYOK メモリ分離と SSRF 対策境界

V2 では [`ai_demo/text_to_sql_demo.py`](../ai_demo/text_to_sql_demo.py) に `LLM_PROVIDER_REGISTRY` を導入し、**5 種類の接続方式**を統一管理しています：`gemini`（Google Gemini ネイティブ SDK）、`deepseek`、`openai`、`openrouter`、および `custom`（任意の OpenAI 互換 HTTPS エンドポイント）。

- **セッションメモリ限定 BYOK（`LlmByokConfig`）**：
  - ユーザーが入力した API キーは**現在のブラウザセッションメモリ（`st.session_state`）のみに保持**され、`LlmByokConfig.api_key` には `repr=False` を設定しています。ローカルディスク・GCS・テレメトリ JSONL・ログのいずれにも一切保存されず、ロール切替やセッション終了時に自動消去されます。
  - BYOK を明示的に有効化している場合、リクエスト失敗時に**プラットフォーム共有 API キーへ勝手にフォールバックすることはありません**（意図しないプラットフォーム課金や想定外プロバイダへのデータ送信を防止）。
- **トランスポート層 SSRF 対策（`_SafeLlmHttpTransport`）**：
  - OpenAI 互換プロバイダ向け通信はすべて `_create_safe_openai_http_client()` が生成する `httpx.Client` を経由し、以下を強制します。
    1. `https://` スキームのみ許可し、認証情報埋め込み（`userinfo`）・`query`・`fragment` を含むエンドポイント URL を拒否。
    2. 接続前に DNS 解決と IP 検証を実施し、ループバック（`127.0.0.1` / `::1`）・プライベートアドレス帯・リンクローカル・クラウドメタデータアドレス（`169.254.169.254` など）を遮断。解決済みパブリック IP へ **IP ピニング（IP pinning）** し、元の `Host` / TLS `sni_hostname` を維持することで DNS リバインディングを防止。
    3. `follow_redirects=False` を強制し、すべての `3xx` リダイレクトを遮断（オープンリダイレクト経由のドメイン検証バイパスを防止）。
- **コストサーキットブレーカーと内訳可視化**：
  - 開発者版の `運用・FinOps` に、`game_id` および不可逆ハッシュ `actor_id`（`uid_<16hex>`）別の **7 日コストランキング**（`summarize_7d_cost_leaderboard()`）を内蔵しており、高頻度利用テナントや予算消費の偏りを素早く把握できます。

---

## 5. 日次アラート通知連携（Slack / Discord / Microsoft Teams / Generic Webhook）

日次自動チェックエージェント（[`ai_demo/daily_report_agent.py`](../ai_demo/daily_report_agent.py)）は、`CRITICAL` レベルのデータ鮮度異常時および通常の日次レポート生成完了時（`Step E`）に [`ai_demo/notifier.py`](../ai_demo/notifier.py) を呼び出し、個人情報マスク済みの要約アラートを送信します。

### Step 5.1：各チャネルの HTTPS Webhook URL 取得

| チャネル (`ALERT_CHANNEL`) | 設定手順 | ペイロード形式 |
| :--- | :--- | :--- |
| **`slack`**（デフォルト） | Slack App → Incoming Webhooks → 通知先の非公開チャンネルへ追加 | Slack Block Kit |
| **`discord`** | Discord チャンネル設定 → 連携サービス（Integrations）→ Webhook → URL をコピー | Discord Embed（`OK`/`WARNING`/`CRITICAL` に応じて自動色分け） |
| **`teams`** | Microsoft Teams チャンネル → Workflows（*Post to a channel when a webhook request is received*） | Adaptive Card v1.4 |
| **`generic`** | 任意の HTTPS アラート受信エンドポイント（社内通知ゲートウェイや検証用受信サーバ） | 構造化マスク済み JSON |

### Step 5.2：ローカル 1 コマンドでのマスキング・疎通テスト（BigQuery / LLM キー不要）

```powershell
$env:ALERT_CHANNEL = "discord"  # slack | discord | teams | generic から選択
$env:ALERT_WEBHOOK_URL = "https://<YOUR_WEBHOOK_URL>"

uv run python -c "from ai_demo.notifier import AlertSummary, send_liveops_alert; print(send_liveops_alert(AlertSummary(game_id='chrono_quest', display_name='Chrono Quest', report_date_jst='2026-12-09', severity='WARNING', freshness_status='WARNING', anomaly_status='OK', headline='疎通テスト：DAU 変動アラート（PII マスキング検証 test@example.com）', highlights=('PII 自動マスキング検証', 'アラートカード描画検証'))))"
```

正常時は `NotificationResult(sent=True, skipped=False, ..., status_code=200/204, reason='ok', masked_pii_count=1)` が返り、受信メッセージ内のメールアドレスが `[MASKED_EMAIL]` に置換されていることを確認できます。

### Step 5.3：GitHub Actions 日次自動チェックへの設定

1. GitHub リポジトリの **Settings → Environments → `chrono_quest`** を開きます。
2. **Environment secrets** に以下を追加します。
   - **Name**: `ALERT_WEBHOOK_URL`
   - **Secret**: 実際の `https://` Webhook URL
3. **Environment variables** に以下を追加します。
   - **Name**: `ALERT_CHANNEL`
   - **Value**: `discord`（または `slack` / `teams` / `generic`。未設定時は `slack`）
4. **Actions → Daily Autonomous LiveOps Report → Run workflow（`main` ブランチ選択）** で動作を確認します。

---

## 6. トラブルシューティング（Troubleshooting）

| 現象 | 主な原因 | 対処方法 |
| :--- | :--- | :--- |
| **`invalid_webhook_url`** | URL が `https://` でない、認証情報が埋め込まれている、プライベート／ループバック／メタデータ IP（`127.0.0.1`、`169.254.169.254` 等）を指す、または 3xx リダイレクトを返している | `ai_demo/notifier.py` の SSRF 対策が機能しています。各通知プラットフォーム公式の `https://` エンドポイント URL を設定してください。 |
| **日次チェックで `APITimeoutError`** | 長文レポート生成が既定タイムアウトを超過した、または過去の古い Run を `Re-run` している | 最新 `main` から `Run workflow` で実行していることを確認してください。既定値は長文レポート `90s`・深掘り／KB 洞察 `45s` で、環境変数 `DAILY_REPORT_LLM_TIMEOUT_SECONDS` で調整可能です。 |
| **Cloud Run 起動時の Secret マウント失敗** | Secret 容器にバージョンが未登録（`latest` が存在しない） | 第 2 節に従い `gcloud secrets versions add` でシークレットバージョンを追加してから再デプロイしてください。 |
| **Cloud Run URL へ直接アクセスすると `403 Forbidden`** | 仕様通りのセキュリティ動作（`liveops-agent-ui` は `allUsers` 公開禁止） | 第 4 節に従い自分のアカウントへ `roles/run.invoker` を付与し、`gcloud run services proxy` 経由でアクセスしてください。 |
| **`agent-ui` から MCP 呼び出し時に `HTTPStatusError: ... 404 Not Found`** | `liveops-mcp-server` が `INGRESS_TRAFFIC_INTERNAL_ONLY` なのに、`liveops-agent-ui` 側で Direct VPC Egress / VPC Connector が未構成のため Cloud Run フロントエンドが遮断している | 既定の `mcp_server_ingress = "INGRESS_TRAFFIC_ALL"`（`ai-agent-reader` の OIDC IAM 認証は維持）を使用するか、`liveops-agent-ui` に Direct VPC Egress とサブネット Private Google Access を構成した上で `INGRESS_TRAFFIC_INTERNAL_ONLY` へ切り替えてください（`McpToolAdapter` は `ExceptionGroup` を展開し、UI・ログへ HTTP ステータスを直接表示します）。 |
| **ネイティブ IAP 有効化後に `You don't have access`** | 個人 `@gmail.com` / 組織なし（No organization）プロジェクトで `--iap` を使うと、Google マネージド既定 OAuth クライアントが外部アカウントを拒否する | Google Auth Platform で External カスタム OAuth クライアントを作成し対象アカウントを Test users に追加するか、`enable_iap = false` として第 4 節「方式 B（`gcloud run services proxy`）」を利用してください。 |
| **Copilot で日次質問回数または予算上限到達と表示される** | `DAILY_USER_QUERY_LIMIT` または `DAILY_PLATFORM_LLM_BUDGET_USD` のサーキットブレーカーが作動した | 翌日に自動リセットされます。急ぎで分析を続けたい場合は画面から一時的な BYOK API キー（メモリ限定・非保存）を入力するか、管理者が Terraform 変数を調整して再適用してください。 |
| **カスタム LLM エンドポイントで SSRF ブロックエラー** | Custom `base_url` が `https://` でない、`userinfo`/`query`/`fragment` を含む、プライベート／メタデータ IP へ解決される、または `3xx` リダイレクトを返す | `_SafeLlmHttpTransport` による保護です。パブリックネットワークから直接到達可能な正規の `https://` OpenAI 互換 API ベース URL（例：`https://api.example.com/v1`）を指定してください。 |
