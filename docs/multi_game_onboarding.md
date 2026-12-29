# 東京リージョン 新規ゲーム導入 Runbook（Multi-Game Onboarding Guide）

本ドキュメントでは、`liveops-agent` プラットフォームの東京リージョン（`asia-northeast1`）に新しいゲームタイトルを追加するための **2 つの標準導入ルート**——エンタープライズ向けの **ルート A（独立 GCP プロジェクト＋Terraform 5 ステップ標準導入）** と、セルフサービス向けの **ルート B（UI ポップアップ式 BYOC / KB-only ノーコード導入）**——を定義し、あわせて第 2 の検証用タイトル **『Aether Chronicle』（`aether_chronicle`）** の構成記録をまとめます。

| 比較項目 | ルート A：独立 GCP プロジェクト＋Terraform（標準構成） | ルート B：UI ポップアップ式 BYOC / KB-only（セルフサービス導入） |
| :--- | :--- | :--- |
| **主な利用者** | データエンジニア / プラットフォーム管理者（ELT・CI/CD・日次自動チェックまで一式構築） | ゲーム運営 / PM / アナリスト（既存の自社 BigQuery 接続やドキュメント専用相談を迅速に開始） |
| **リポジトリ変更・PR の要否** | `infra/terraform/games/<game_id>/`、`games/<game_id>/` 等の設定追加が必要 | **完全ノーコード・PR 不要**。サイドバーの `@st.dialog` ポップアップから 3 ステップで完了 |
| **BigQuery の要否** | 必須（タイトルごとに独立した GCP プロジェクトと 4 層 dbt DWH を構築） | 任意：**`BigQuery 接続モード`** または **`ナレッジベース専用モード（KB-only）`** を選択可能 |
| **BQML 予測・学習** | `scripts/train_and_score_bqml.py` を初期構築パイプラインに組み込み | **`enable_bqml` 任意スイッチ**対応。テーブル未作成時はバックグラウンド自動学習／SQL コピーの 2 経路を案内 |
| **データ・アカウント分離** | 独立 GCP プロジェクト＋独立 WIF＋GitHub Environment | `ai_workspace` に格納し、Google OIDC の `uid_<16hex>` 単位で `owner` / `member` RBAC を適用 |

---

## 0. 事前確認と命名規約

新規タイトルを追加する前に、以下のアーキテクチャ規約と [`AGENTS.md`](../AGENTS.md) のデータガバナンス原則を確認してください。

1. **命名規則（`game_id` と `game_slug`）**：
   - `game_id` は小文字スネークケースの正規表現 `^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$` に厳密に従うこと（例：`chrono_quest`、`aether_chronicle`、`star_odyssey`）。この値は `games/<game_id>/` ディレクトリ名、`games/registry.yaml` の主キー、`dim_games` の主キー、および GitHub Environment 名に共通して使用します。
   - `game_slug` は CI 側で `game_id.replace("_", "-")` として自動生成され（例：`aether-chronicle`）、GCS 成果物バケットパス `gs://<GCP_PROJECT_ID>-<game_slug>-dbt-artifacts/prod/manifest.json` や HITL PR のブランチ名に利用されます。
2. **リージョン制約（`asia-northeast1`）**：
   - `infra/terraform/modules/game_project/variables.tf` で `region == "asia-northeast1"` が強制検証されており、すべての GCS バケット・BigQuery データセット・BigQuery ML モデルは東京リージョンに統一されます。
3. **機密情報・PII 混入の禁止**：
   - `games/registry.yaml`、`games/<game_id>/config.yaml`、`games/<game_id>/knowledge_base/`、`dbt_project/seeds/dim_games_seed.csv`、および Terraform の `.tf` / `.tfvars.example` には、**実在の GCP Project ID、WIF Provider、サービスアカウントメール、静的 JSON キー、API キー、プレイヤー PII を一切記載しないでください**。
   - クラウド固有の機密情報はすべて **GitHub Environment Secrets** および **GCP Secret Manager** から実行時に注入します。
4. **ブランチおよびレビュー手順**：
   - `main` / `master` への直接変更は禁止です。必ず最新の `main` から機能ブランチ（例：`feat/onboard-<game_id>`）を切り、`scripts/pre_review_check.py` とコードレビューを経てマージしてください。

---

## 1. ルート A：新規ゲーム 5 ステップ標準導入チェックリスト（独立 GCP プロジェクト＋Terraform）

以下は新規タイトル `<game_id>`（表示名 `<Display Name>`、例：`star_odyssey` / `"Star Odyssey"`）を追加する手順です。**Step 1〜4 はすべてローカルでオフライン検証でき**、Step 5 で実際の GCP 環境を有効化します。

### Step 1：Terraform State バケットの初期化とモジュール再利用

1. **Terraform テナント用ルートディレクトリを作成**（共通モジュール `infra/terraform/modules/game_project` を再利用）：
   - [`infra/terraform/games/chrono_quest/`](../infra/terraform/games/chrono_quest/)（または [`infra/terraform/games/aether_chronicle/`](../infra/terraform/games/aether_chronicle/)）を `infra/terraform/games/<game_id>/` としてコピーし、以下を調整します。
     - `main.tf`：`source = "../../modules/game_project"` を維持し、`game_id = "<game_id>"`、`game_display_name = "<Display Name>"`、`region = "asia-northeast1"` に更新。
     - `versions.tf`：`provider "google"` の `default_labels.game_id` を `"<game_id>"` に更新。
     - `backend.tf`：空の `backend "gcs" {}` ブロックを維持し、コメント内の `-chdir=infra/terraform/games/<game_id>` 例を更新。
     - `terraform.tfvars.example`：プレースホルダ `project_id = "<YOUR_GCP_PROJECT_ID>"` のまま保持（実 Project ID 記載禁止）。
     - `variables.tf` / `outputs.tf`：テンプレートと同一構造を維持（3 GCS バケット、4 BigQuery データセット、3 最小権限 SA、GitHub OIDC WIF を自動公開）。
2. **Terraform モジュール構造のオフライン検証**：
   ```bash
   terraform fmt -check -diff -recursive infra/terraform
   terraform -chdir=infra/terraform/games/<game_id> init -backend=false
   terraform -chdir=infra/terraform/games/<game_id> validate
   ```
3. **（実 GCP プロジェクト構築時）リモート TFState 用 GCS バケットの作成**：
   [`infra/scripts/bootstrap_state_bucket.ps1`](../infra/scripts/bootstrap_state_bucket.ps1) および [`infra/scripts/bootstrap_state_bucket.sh`](../infra/scripts/bootstrap_state_bucket.sh) は `GAME_ID`（`-GameId` / `--game-id`）に対応しており、`asia-northeast1` にバージョニング・7 日ソフト削除・均一バケットレベルアクセス有効の `<project_id>-tfstate` バケットを冪等作成します。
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

### Step 2：`games/registry.yaml`（まず `enabled: false` で検証）と `dim_games_seed.csv` の 1:1 同期

実 GCP プロジェクトおよび GitHub Environment Secrets の準備前に [`ci_dbt_slim.yml`](../.github/workflows/ci_dbt_slim.yml)、[`ci_dbt_cleanup.yml`](../.github/workflows/ci_dbt_cleanup.yml)、[`daily_liveops_report.yml`](../.github/workflows/daily_liveops_report.yml) のマトリクス実行がエラーにならないよう、**オフライン導入段階では必ず `enabled: false` で登録します**。

1. [`games/registry.yaml`](../games/registry.yaml) の `games:` リストにエントリを追加します。
   ```yaml
     - game_id: <game_id>
       display_name: "<Display Name>"
       region: asia-northeast1
       enabled: false
       github_environment: <game_id>
   ```
2. [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) に 1 行追加します（`games/registry.yaml` と 1:1 で厳密に一致させ、`enabled` は小文字の `false` / `true` を使用）。
   ```csv
   <game_id>,<Display Name>,asia-northeast1,false,<game_id>,JPY,Asia/Tokyo
   ```

### Step 3：`games/<game_id>/config.yaml` とテナント専用 `knowledge_base/` の作成

1. 非機密ビジネス設定ファイル `games/<game_id>/config.yaml` を作成します（[`games/aether_chronicle/config.yaml`](../games/aether_chronicle/config.yaml) を参考）。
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
2. テナント専用のナレッジベースディレクトリ `games/<game_id>/knowledge_base/` を作成します。
   - `games/<game_id>/knowledge_base/game_ops_benchmarks.md`：対象タイトルの日本市場向け KPI 健全性ベンチマーク、アラート閾値、ゲーム内通貨、重点ステージの説明。
   - `games/<game_id>/knowledge_base/internal_docs/cs_vip_retention_sop.md`：VIP ランク定義、対応 SLA、無償アイテム補償上限（匿名 `user_id` ベースのみ、PII 禁止）。
   - `games/<game_id>/knowledge_base/internal_docs/auto_insights_log.md`：[`daily_liveops_report.yml`](../.github/workflows/daily_liveops_report.yml) が HITL PR 経由で追記提案を行うための追記専用ログ。

### Step 4：オフライン全量品質ゲート検証コマンド

設定完了後、PR 作成前に以下のオフライン検証コマンドをすべて実行し、アプリコード無変更のまま全ガバナンスゲート・クロステナント隔離テスト・静的検査を通過することを確認します。

- **Bash (Linux/macOS)**:
  ```bash
  # 1. ハードコード Project ID 走査 + Ruff + 全量 Pytest 提出前ゲート（exit_code == 0 必須）
  uv run python scripts/pre_review_check.py

  # 2. Terraform フォーマット＆テナント別ルート静的検証
  terraform fmt -check -diff -recursive infra/terraform
  terraform -chdir=infra/terraform/games/<game_id> init -backend=false
  terraform -chdir=infra/terraform/games/<game_id> validate

  # 3. クレデンシャル不要の dbt parse 検証（--vars game_id 伝播と DAG 整合性確認）
  GCP_PROJECT_ID="ci-dummy-project" DBT_PR_NUMBER="0" \
    uv run dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project \
    --target ci --vars '{"game_id": "<game_id>"}'

  # 4. クロステナント隔離テスト + オフライン AI Eval ゲート + pre-commit 全フック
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

### Step 5：実 GCP クラウド環境の有効化（稼働開始時）

対象タイトル専用の GCP プロジェクト（`asia-northeast1`）が準備できたら、次の手順でクラウド環境を有効化します。

1. **Terraform を適用して GCP 基盤を作成**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_NEW_GAME_GCP_PROJECT_ID>"
   ./infra/scripts/bootstrap_state_bucket.sh --project-id "$GCP_PROJECT_ID" --game-id "<game_id>"

   cp infra/terraform/games/<game_id>/terraform.tfvars.example infra/terraform/games/<game_id>/terraform.tfvars
   # terraform.tfvars（gitignored）に実 project_id と github_repository を記入
   terraform -chdir=infra/terraform/games/<game_id> init \
     -backend-config="bucket=${GCP_PROJECT_ID}-tfstate" \
     -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/<game_id> plan
   terraform -chdir=infra/terraform/games/<game_id> apply
   terraform -chdir=infra/terraform/games/<game_id> output
   ```
2. **GitHub Environment Secrets の登録（`Settings → Environments → <game_id>`）**：
   直前の `terraform output` の値をもとに、同名 Environment `<game_id>` を作成して以下の 5 つの GCP/WIF シークレットと日次チェック用 LLM キーを設定します。
   - `GCP_PROJECT_ID`（新規タイトル専用の GCP Project ID）
   - `GCP_WIF_PROVIDER`（`wif_provider_name`）
   - `GCP_WRITER_SERVICE_ACCOUNT`（`dbt_runner_service_account_email`）
   - `GCP_READER_SERVICE_ACCOUNT`（`ai_agent_reader_service_account_email`）
   - `GCP_CI_SERVICE_ACCOUNT`（`dbt_ci_service_account_email`）
   - `GEMINI_API_KEY` / `DEEPSEEK_API_KEY`（`daily_liveops_report.yml` 用。任意で `LLM_PROVIDER`）
3. **登録台帳を有効化して `main` へマージ**：
   - [`games/registry.yaml`](../games/registry.yaml) の `<game_id>` を `enabled: false` → `enabled: true` へ変更。
   - [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) の該当行も `true` へ同期。
   - PR 経由で `main` にマージすると、`ci_dbt_slim.yml`、`ci_dbt_cleanup.yml`、`daily_liveops_report.yml` の `discover-games` マトリクスに自動で組み込まれます。
4. **初期データ構築および Slim CI ベースラインのアップロード**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_NEW_GAME_GCP_PROJECT_ID>"
   export GAME_ID="<game_id>"
   export GAME_SLUG="<game-id-with-hyphens>"  # game_id.replace("_", "-")

   # 1. 初期シードおよび日本 App Store ランキングの取り込み
   uv run dbt seed --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
   uv run python scripts/ingest_jp_appstore_ranking.py

   # 2. 初回 dbt build（--vars game_id を指定し、未作成の BQML ソースは除外）
   uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --exclude resource_type:seed source:analytics_marts_ml+ \
     --vars "{\"game_id\": \"${GAME_ID}\"}"

   # 3. BigQuery ML モデルの学習・推論と ML テスト検証
   #    （以後の日次実行は離脱モデルを再利用。再学習は daily_liveops_report.yml の手動実行で
   #     retrain_churn_model をオンにする。離脱モデルの特徴量を変更した場合も再学習が必要）
   uv run python scripts/train_and_score_bqml.py --project-id "$GCP_PROJECT_ID"
   uv run dbt test --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --select source:analytics_marts_ml+ --vars "{\"game_id\": \"${GAME_ID}\"}"

   # 4. 初回 prod/manifest.json を dbt_artifacts バケットへアップロードし、PR Slim CI (--defer) を有効化
   uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project \
     --target prod --vars "{\"game_id\": \"${GAME_ID}\"}"
   gcloud storage cp dbt_project/target/manifest.json \
     "gs://${GCP_PROJECT_ID}-${GAME_SLUG}-dbt-artifacts/prod/manifest.json"
   ```
   > **日次の合成データ追記（デモ用ゲームのみ）**：`games/<game_id>/config.yaml` に `simulation` ブロック（`enabled` / `seed` / `daily_new_users` / `stages` / `hard_stages`）を追加すると、日次レポートが前日分までの合成データを自動追記します。未設定なら何も書き込みません。**実プレイヤーデータを扱うゲームでは絶対に有効化しないでください。** 停止は `enabled: false`、書き込みなしの確認は `uv run python -m scripts.simulate_daily_game_data --game-id <game_id> --dry-run` です。`raw_*` テーブルを再ロードした場合は、`raw_game_ops` の `sim_player_state` と `sim_run_log` を削除してから再実行します。
5. **テナント専用 AI Agent / MCP Server の起動（任意）**：
   - ローカルまたはコンテナ実行時に `GAME_ID=<game_id>` と `GCP_PROJECT_ID=<YOUR_NEW_GAME_GCP_PROJECT_ID>`（任意で `TOOL_BACKEND=mcp` と [`mcp_server`](../mcp_server/)）を指定するだけで、ビジネスコードの変更なしに動作します。

---

## 1.5 ルート B：UI ポップアップ式セルフサービス BYOC / KB-only ノーコード導入（オプション BQML 対応）

運営チームが **Git リポジトリ編集や Terraform 実行なしに** ブラウザから直接タイトルを追加したい場合は、[`ai_demo/onboarding_view.py`](../ai_demo/onboarding_view.py) の **ネイティブ `@st.dialog` 3 ステップ接続ウィザード** を利用します（サイドバーのゲーム切替エリアから起動可能。閲覧可能なゲームが 0 件の初回ログイン時は「最初のゲームを接続」画面が表示されます）。

1. **Step 1：基本情報**
   - ゲーム表示名、`game_id`（小文字スネークケース）、およびアラート閾値を入力します（`live="300ms"` のリアルタイム入力チェックと赤い必須マーク付き）。
2. **Step 2：データ接続モードの選択（二者択一）**
   - **`BigQuery 接続モード（GCP Project ID 必須）`**：
     - 対象タイトルの `<YOUR_GCP_PROJECT_ID>` を入力します（Google OIDC 有効時、一般ユーザーは**入力必須でありホスト既定 `GCP_PROJECT_ID` へのフォールバックを禁止**）。
     - ウィザード上に正確な読み取り専用権限付与コマンド（実行 SA への `roles/bigquery.dataViewer`・`roles/bigquery.jobUser`）が表示され、`analytics_marts` 主要テーブルへの接続テストをワンクリックで行えます。
     - **オプション BQML 予測スイッチ（`enable_bqml`、デフォルト ON）**：
       - **OFF** にすると、ダッシュボードと AI コパイロットの双方で `mart_ml_player_churn_scores` / `mart_ml_kpi_forecast` のクエリと予測カードを完全にスキップし、BigQuery スキャン課金を削減できます。
       - **ON** の状態で対象プロジェクトに ML テーブルがまだない場合、ダッシュボードに BQML 課金の注意書きを含む日本語の黄色警告が表示され、2 通りのセルフサービス有効化ルート（[`ai_demo/bqml_self_service.py`](../ai_demo/bqml_self_service.py)）を選択できます。
         - **ルート A（バックグラウンド自動学習）**：課金・書き込み確認にチェックを入れると、バックグラウンドスレッドプール上で `scripts/train_and_score_bqml.py` を実行します。`403 Permission Denied` が返った場合は、データセット単位の `roles/bigquery.dataEditor` 付与コマンドを 1 行で自動提示します。
         - **ルート B（読み取り専用コンプライアンス利用者向け）**：折りたたみセクション内に `project_id` 置換済みの BigQuery ML SQL のワンクリックコピー機能と BigQuery Console 直リンクを提供します。
   - **`ナレッジベース専用モード（BigQuery クエリなし）`（KB-only）**：
     - GCP / BigQuery 権限やテーブル構成は一切不要です。ダッシュボードと AI コパイロットの全経路で **BigQuery クエリ 0 回**のまま、アップロードした社内資料のみに基づく Q&A を利用できます。
3. **Step 3：ナレッジベース登録と共有権限設定**
   - 対象タイトルの `.md` / `.txt` 資料（KPI ベンチマーク、イベント振り返り、CS SOP 等）をアップロードして分離された名前空間へ保存できます。
   - 作成者が自動的に `owner` となり（不可逆ハッシュ `uid_<sha256[:16]>` で保存、平文メールアドレスは永続化しません）、必要に応じてチームメンバーを閲覧専用共有メンバー（`member_ids`）として追加できます。

> **セキュリティ境界の補足**：ルート B で作成される動的テナント設定は旧形式の `config.json` とも後方互換（`enable_bqml` 未記載時は `true` 扱い）を保ちます。また、一般ユーザーは他者が作成したテナント、組込静的テナント（`STATIC_TENANT_ACCESS_MODE=admin_only` で未許可の場合）、および `owner_id` 未設定のレガシーテナントを閲覧・編集できません。

---

## 2. 第 2 検証用タイトル `aether_chronicle` の構成・有効化記録

プラットフォームに組み込んだ第 2 の検証用マルチテナント（合成データ）**『Aether Chronicle』（`aether_chronicle`）** では、独立 GCP プロジェクト基盤、DWH 初期構築、BigQuery ML モデル、Slim CI 用 `manifest.json` ベースライン、および GitHub Environment `aether_chronicle` Secrets のすべてを構築済みであり、2 タイトル並列の CI/CD・日次自動チェックマトリクス（`enabled: true`）が稼働しています。

| 項目 / 観点 | `aether_chronicle` の状態 | 成果物および設計上の差分 |
| :--- | :--- | :--- |
| **テナント登録・DWH 参照マスタ** | 検証済み（`enabled: true`） | [`games/registry.yaml`](../games/registry.yaml) と [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) に 1:1 登録済み（`asia-northeast1`, `JPY`, `Asia/Tokyo`）。2 タイトル並列 CI/CD および日次自動チェック対象 |
| **独立設定・ナレッジベース** | 検証済み（完全分離） | [`games/aether_chronicle/config.yaml`](../games/aether_chronicle/config.yaml) に `focus_stages: [RAID_03, RAID_05, ABYSS_07]`、`dau_drop_pct: 12.0`、`revenue_drop_pct: 18.0` を定義。[`games/aether_chronicle/knowledge_base/`](../games/aether_chronicle/knowledge_base/) に `AETHER_VIP_TIER_S` / `星晶石` 固有ドキュメントを配置 |
| **Terraform ルートモジュール** | 検証済み（オフライン＋実クラウド） | [`infra/terraform/games/aether_chronicle/`](../infra/terraform/games/aether_chronicle/) が `modules/game_project` を再利用。`bootstrap_state_bucket.{ps1,sh}` の `-GameId` / `--game-id` 対応を含め、独立 GCP プロジェクト（`<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>`）基盤と WIF を構築済み |
| **dbt 変数伝播・Slim CI ベースライン** | 検証済み（`dbt parse`＋Slim CI） | `dbt parse --target ci --vars '{"game_id": "aether_chronicle"}'` 合格。DWH 初期構築、BQML モデル、`gs://<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>-aether-chronicle-dbt-artifacts/prod/manifest.json` が完了し、`ci_dbt_slim.yml`・`ci_dbt_cleanup.yml`・`daily_liveops_report.yml` で `chrono_quest` と並列実行 |
| **クロステナント＆MCP 隔離テスト** | 検証済み（オフライン 100% 合格） | [`tests/test_multi_tenant_isolation.py`](../tests/test_multi_tenant_isolation.py) により、`LiveOpsToolkit` + `mcp_server` + `McpToolAdapter` 間のナレッジベース非漏洩、DAU -13.5% 時の判定差（`chrono_quest=OK` vs `aether_chronicle=WARNING`）、100 MB 予算・PII マスキングの一貫性を検証済み |
| **実 GCP クラウド環境** | 検証済み（`enabled: true`） | 独立 GCP プロジェクト（`<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>`）、DWH・BQML、`prod/manifest.json`、および GitHub Environment `aether_chronicle` Secrets（`GCP_PROJECT_ID`・`GCP_WIF_PROVIDER`・最小権限 SA・LLM キー）を構築・有効化済み |

### `aether_chronicle` クラウド環境を再構築・再現するための 4 ステップ参考コマンド

新環境での再構築や監査再現が必要な場合は、以下を順に実行します（すべての環境固有識別子はプレースホルダまたは環境変数で注入します）。

1. **TFState 初期化と Terraform 適用**：
   ```bash
   export GCP_PROJECT_ID="<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>"
   ./infra/scripts/bootstrap_state_bucket.sh --project-id "$GCP_PROJECT_ID" --game-id "aether_chronicle"

   cp infra/terraform/games/aether_chronicle/terraform.tfvars.example infra/terraform/games/aether_chronicle/terraform.tfvars
   # terraform.tfvars に実 project_id と github_repository を記入
   terraform -chdir=infra/terraform/games/aether_chronicle init \
     -backend-config="bucket=${GCP_PROJECT_ID}-tfstate" \
     -backend-config="prefix=terraform/state"
   terraform -chdir=infra/terraform/games/aether_chronicle apply
   ```
2. **GitHub Environment `aether_chronicle` の作成と Secrets 登録**：
   `terraform -chdir=infra/terraform/games/aether_chronicle output` の出力結果を用いて、`Settings → Environments → aether_chronicle` に `GCP_PROJECT_ID`、`GCP_WIF_PROVIDER`、`GCP_WRITER_SERVICE_ACCOUNT`、`GCP_READER_SERVICE_ACCOUNT`、`GCP_CI_SERVICE_ACCOUNT` および `GEMINI_API_KEY` / `DEEPSEEK_API_KEY` を登録します。
3. **マトリクス実行の有効化**：
   PR 経由で [`games/registry.yaml`](../games/registry.yaml) と [`dbt_project/seeds/dim_games_seed.csv`](../dbt_project/seeds/dim_games_seed.csv) の `aether_chronicle` を `enabled: true` に設定します。
4. **初回 `prod` ビルドと `manifest.json` のアップロード**：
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
