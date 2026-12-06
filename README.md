# LiveOps Agent — Multi-Game Cloud-Native ELT & AI Data Governance Platform

**マルチゲーム対応 LiveOps Agent 向け GCP クラウドネイティブ ELT・受控 ReAct AI エージェント・データガバナンス基盤**  
**Multi-Game LiveOps Agent Platform: Cloud-Native ELT, Bounded ReAct AI Agent, BigQuery ML & Data Governance on Google Cloud**

[![Terraform](https://img.shields.io/badge/IaC-Terraform_Modular_Stack-7B42BC?logo=terraform)](infra/terraform/modules/game_project/)
[![Google Cloud](https://img.shields.io/badge/Cloud-GCP_%7C_BigQuery_%7C_BQML_%7C_GCS_%7C_Cloud_Run-4285F4?logo=googlecloud)](infra/terraform/games/chrono_quest/)
[![dbt-bigquery](https://img.shields.io/badge/ELT-dbt--bigquery_%28dev%2Fci%2Fprod%29-FF694B?logo=dbt)](dbt_project/dbt_project.yml)
[![Tooling](https://img.shields.io/badge/Tooling-uv_%2B_pre--commit_%2B_Compose-261230)](pyproject.toml)
[![AI Agent](https://img.shields.io/badge/AI_Agent-Bounded_ReAct_%28Gemini_%2B_DeepSeek%29-00A67E)](ai_demo/react_liveops_agent.py)
[![Tests](https://img.shields.io/badge/Tests-132_dbt_%2B_145_pytest-2EA44F)](tests/)
[![CI/CD](https://img.shields.io/badge/CI%2FCD-4_GitHub_Actions_Workflows_%2B_Slim_CI-2088FF?logo=githubactions)](.github/workflows/ci_dbt_slim.yml)

---

## 1. プロジェクト概要 / Project Overview

**[JA]**  
本リポジトリ（`liveops-agent`）は、v1 の単一ゲーム向け基盤 `chrono-quest-data-platform` から進化した、**マルチゲーム運営（LiveOps）向けクラウドネイティブ ELT・BigQuery ML・生成AI データガバナンス基盤**です。日本リージョン（`asia-northeast1`）向けに**ゲーム単位の独立 GCP プロジェクト分離（Per-Game GCP Project Isolation）**アーキテクチャを採用し、最初のオンボード済みテナントとしてクロスプラットフォームRPG **『Chrono Quest』**（`chrono_quest`、[`games/registry.yaml`](games/registry.yaml) にて登録）を収容しています。  
各ゲームの社内テレメトリログ・課金トランザクション・カスタマーサポート（CS）問い合わせデータに加え、**Apple 日本 App Store ゲームセールスランキング（Top 20・日次冪等 ELT）** および **BigQuery ML（離脱予測 `BOOSTED_TREE_CLASSIFIER` + KPI 異常検知・予測 `ARIMA_PLUS`）** を統合し、**BI可視化**および**受控 ReAct AI エージェント（マルチモーダル添付解析・永続セッション＆蒸留メモリ・Text-to-SQL・自律日次巡検）**へ安全かつ低コストに供給します。  
また、`uv`（[`pyproject.toml`](pyproject.toml) + [`uv.lock`](uv.lock)）と [`pre-commit`](.pre-commit-config.yaml) による開発・静的検証の統一、[`docker-compose.yml`](docker-compose.yml) によるローカル再現、[`infra/terraform/modules/game_project/`](infra/terraform/modules/game_project/) モジュール化と遠端 GCS TFState、`dev` / `ci` / `prod` 環境分離＋**dbt Slim CI (`state:modified+ --defer`)＋自動クリーンアップ＋LLM SQL 治理レビュー**までを一貫してコード化しています。

**[EN]**  
This repository (`liveops-agent`) implements an end-to-end, **multi-game LiveOps cloud-native ELT, BigQuery ML, and AI data governance platform**, evolved from the v1 single-game codebase (`chrono-quest-data-platform`). Architected for the Japan region (`asia-northeast1`) with **per-game GCP project isolation**, its first onboarded tenant is the cross-platform mobile game **Chrono Quest** (`chrono_quest`, registered in [`games/registry.yaml`](games/registry.yaml)). It unifies internal gameplay telemetry, multi-currency payment logs, and customer support tickets with **daily idempotent Apple Japan App Store Top 20 Grossing Games ELT** and **BigQuery ML churn scoring & ARIMA_PLUS forecasting** into governed BigQuery datasets serving **BI dashboards**, **multimodal Bounded ReAct AI workspaces**, and **autonomous daily LiveOps inspection**.  
Reproducible Python tooling with `uv` ([`pyproject.toml`](pyproject.toml) + [`uv.lock`](uv.lock)) and [`pre-commit`](.pre-commit-config.yaml), containerized local workflows via [`docker-compose.yml`](docker-compose.yml), modular Terraform (`infra/terraform/modules/game_project/` + remote GCS backend), strict `dev` / `ci` / `prod` BigQuery isolation with **dbt Slim CI (`state:modified+ --defer`) + automated PR dataset cleanup**, and **4 GitHub Actions workflows** enforce every rule in [`AGENTS.md`](AGENTS.md) as code.

### 技術スタック / Tech Stack

| 領域 / Domain | 採用技術 / Technology | 主な役割 / Role in This Platform |
| :--- | :--- | :--- |
| **Infrastructure as Code** | Terraform (`hashicorp/google ~> 7.0`), TFLint, Checkov | 再利用モジュール [`infra/terraform/modules/game_project/`](infra/terraform/modules/game_project/) ＋ テナント別ルート [`infra/terraform/games/chrono_quest/`](infra/terraform/games/chrono_quest/)、GCS 遠端 State ブートストラップ（[`infra/scripts/`](infra/scripts/)）、3 GCS バケット・BigQuery 4 データセット・3 最小権限 SA（`dbt-runner`, `dbt-ci`, `ai-agent-reader`）＆ GitHub OIDC WIF |
| **Data Lake & DWH** | Google Cloud Storage / BigQuery (`asia-northeast1`) | `raw_data_lake`・`ai_workspace`・`dbt_artifacts` バケット、`raw_game_ops` / `raw_market` / `staging` / `analytics_marts`＋ `dev_<DBT_USER>_*`・`ci_pr_<PR>_*` 分離データセット |
| **Ingestion, ELT & BigQuery ML** | `dbt-bigquery`, `scripts/ingest_jp_appstore_ranking.py`, `scripts/train_and_score_bqml.py`, `scripts/generate_synthetic_game_data.py` | App Store Top 20 の `$YYYYMMDD` `WRITE_TRUNCATE` 無 DML 冪等ロード、4 層 dbt モデリング（**132** 品質テスト）、`BOOSTED_TREE_CLASSIFIER` 7日離脱予測 & `ARIMA_PLUS` 異常検知・予測 |
| **Generative AI & Serving** | Cloud Run (Scale-to-Zero + Secret Manager) / Docker Compose (`agent-ui` + `--profile dbt`) / Streamlit / Gemini (`google-genai`) + DeepSeek (`openai`) | 受控 ReAct エージェント（5 ツール・100MB 課金上限・45 秒制御・Gemini↔DeepSeek 断点降級）、マルチモーダル添付解析（画像/PDF/CSV/テキスト）、GCS/ローカル二重メモリ、PII マスキング（`mask_pii_data()`） |
| **Tooling, Quality & CI/CD** | `uv` (`pyproject.toml`, `uv.lock`), `pre-commit` (`ruff`, `sqlfluff`, `tflint`, `checkov`, `gitleaks`), GitHub Actions (4 Workflows), `pytest` (145件) | Lint/単体/Terraform/Gitleaks/Docker 検証（[`ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml)）、Slim CI `--defer`＋LLM SQL レビュー（[`ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml) + [`llm_sql_reviewer.py`](.github/scripts/llm_sql_reviewer.py)）、PR 終了＆72h 残存 CI データセット削除（[`ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml)）、日次自律巡検＋HITL KB PR（[`daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml)） |

---

## 2. システム全体アーキテクチャ / End-to-End System Architecture

```mermaid
flowchart LR
    subgraph IAC["1. IaC & 最小権限 IAM (Modular Terraform / GitHub OIDC WIF)"]
        MOD["modules/game_project + games/chrono_quest + GCS TFState"]
        SA_DBT["SA: dbt-runner (RW 4 Datasets + GCS Read/Artifacts + WIF)"]
        SA_CI["SA: dbt-ci (RO Prod Datasets/Artifacts + ci_pr_* RW + WIF)"]
        SA_AI["SA: ai-agent-reader (RO analytics_marts + ai_workspace RW + WIF)"]
    end

    subgraph INGEST["2. Raw 取り込み層 (asia-northeast1, prod Only)"]
        BUCKET["GCS Buckets (raw / ai_workspace / dbt_artifacts)"]
        RSS["Apple JP App Store RSS (Top 20 Grossing genre=6014)"]
        INGEST_PY["scripts/ingest_jp_appstore_ranking.py ($YYYYMMDD WRITE_TRUNCATE)"]
    end

    subgraph BQ["3. BigQuery 環境分離 & dbt + BQML ガバナンス層"]
        RAW["Prod Raw (raw_game_ops / raw_market)"]
        STG["staging (5 Views: JST統一・重複排除・為替換算)"]
        INT["intermediate (Ephemeral CTE: int_user_daily_summary)"]
        BQML["BigQuery ML in staging (Churn Classifier + ARIMA_PLUS)"]
        MARTS["analytics_marts (fct_* / mart_ai_* / mart_ml_*)"]
        DQ["Data Quality Gate (132 dbt Tests: 129 Generic + 3 Singular SQL)"]
    end

    subgraph AI_RUNTIME["4. 受控 ReAct AI・ローカル Compose・Cloud Run 本番基盤"]
        SM["Secret Manager / .env (GEMINI_API_KEY / DEEPSEEK_API_KEY)"]
        CR["Cloud Run or Docker Compose agent-ui (:8080, Bounded ReAct + Multimodal + Memory)"]
        LLM_ROUTER["LLM Router (Gemini / DeepSeek + PII Masking)"]
    end

    subgraph AUTOMATION["5. 4本の GitHub Actions CI/CD & 日次自律巡検"]
        CI_LINT["ci_lint_and_unit.yml (pre-commit + 145 pytest + TF + Gitleaks + Docker)"]
        CI_SLIM["ci_dbt_slim.yml (state:modified+ --defer + llm_sql_reviewer.py)"]
        CI_CLEAN["ci_dbt_cleanup.yml (PR Close + Daily 72h cleanup_ci_datasets.py)"]
        DAILY["daily_liveops_report.yml (09:00 JST Job1 dbt-runner + Job2 ai-agent-reader + HITL KB PR)"]
    end

    MOD --> SA_DBT
    MOD --> SA_CI
    MOD --> SA_AI
    BUCKET -->|"dbt seed / Load"| RAW
    RSS --> INGEST_PY
    INGEST_PY -->|"No-DML Partition Load"| RAW
    SA_DBT -->|"dataEditor (Prod 4 Datasets)"| BQ
    SA_CI -->|"RO Prod + ci_pr_<N>_* RW"| BQ

    RAW --> STG
    STG --> INT
    INT --> MARTS
    STG --> MARTS
    MARTS --> BQML
    BQML -->|"ML.EXPLAIN_PREDICT / FORECAST"| MARTS
    STG -.->|"Quality Gate"| DQ
    MARTS -.->|"Quality Gate"| DQ

    SA_AI -->|"dataViewer (analytics_marts Only)"| MARTS
    SM -->|"--set-secrets / Env"| CR
    MARTS -->|"100MB Cap / Read-Only SQL"| CR
    CR <-->|"5 Controlled Tools"| LLM_ROUTER

    CI_LINT -.->|"Static & Unit Gate"| BQ
    SA_CI -.->|"OIDC / WIF"| CI_SLIM
    SA_CI -.->|"OIDC / WIF"| CI_CLEAN
    SA_DBT -.->|"OIDC / WIF (Job 1)"| DAILY
    SA_AI -.->|"OIDC / WIF (Job 2)"| DAILY
```

---

## 3. リポジトリ構成 / Repository Structure

```text
liveops-agent/
├── AGENTS.md                                            # データガバナンス・環境隔离（dev/ci/prod）・セキュリティ規約
├── README.md                                            # 本ドキュメント（日英バイリンガル技術解説）
├── pyproject.toml                                       # uv 依存グループ（agent / pipeline / dev）、Ruff & pytest 設定
├── uv.lock                                              # 再現可能なロック済み Python 依存関係（--frozen 対応）
├── .pre-commit-config.yaml                              # pre-commit フック（check-yaml / ruff / sqlfluff / gitleaks / checkov / tflint）
├── .sqlfluff                                            # BigQuery 方言・Jinja マクロ・小文字 snake_case 規約
├── .tflint.hcl                                          # TFLint Terraform + Google ルールセット設定
├── Dockerfile                                           # Cloud Run / Docker Compose 向け uv ベース Streamlit コンテナ定義
├── docker-compose.yml                                   # ローカル起動（agent-ui :8080 ＆ --profile dbt コンテナ環境）
├── .env.example                                         # 非機密ローカル環境変数テンプレート（.gitignore 例外許可済み）
├── .dockerignore                                        # コンテナビルド時の機密・キャッシュ・ローカル成果物除外設定
├── .gitattributes                                       # クロスプラットフォーム改行統一（*.sh text eol=lf）
├── .gitignore                                           # Terraform state / 鍵 JSON / .env / dbt target 除外設定
├── .git-blame-ignore-revs                               # Ruff 一括フォーマットコミット除外設定
├── .agents/
│   ├── agents/
│   │   ├── coder.md                                     # 機能ブランチでの実装・テスト・検証用サブエージェント定義
│   │   └── reviewer.md                                  # 差分監査・ガバナンス検査・ローカルコミット用サブエージェント定義
│   └── rules/
│       └── auto-dev-workflow.md                         # 4段階マルチエージェント自動開発ワークフロールール
├── .github/
│   ├── scripts/
│   │   └── llm_sql_reviewer.py                          # AGENTS.md 準拠 PR SQL/YAML 自動審査（Gemini / DeepSeek 切替対応）
│   └── workflows/
│       ├── ci_lint_and_unit.yml                         # PR/Push: uv pre-commit + pytest + Terraform/TFLint/Checkov + Gitleaks + Docker
│       ├── ci_dbt_slim.yml                              # PR: Matrix 検出 + dbt Slim CI (--defer) + LLM SQL Governance Review
│       ├── ci_dbt_cleanup.yml                           # PR Close & 日次 03:00 JST: 72h 超過 ci_pr_* データセット自動削除
│       └── daily_liveops_report.yml                     # 日次 09:00 JST: 無鍵 WIF デュアルジョブ巡検 + manifest 保存 + HITL KB PR
├── games/
│   ├── registry.yaml                                    # 非機密マルチゲーム登録台帳（リージョン・GitHub Environment 対応表）
│   └── chrono_quest/
│       ├── README.md                                    # 初期テナント『Chrono Quest』ディレクトリ説明
│       ├── config.yaml                                  # テナント非機密ビジネス設定（基準通貨・監視閾値・KB パス）
│       └── knowledge_base/                              # テナント分離ナレッジベース（ai_demo/ から移管済み）
│           ├── game_ops_benchmarks.md                   # 日本市場 KPI ベンチマーク（DAU / ARPPU / Stage Fail 閾値）
│           └── internal_docs/
│               ├── cs_vip_retention_sop.md              # VIP・高離脱リスク CS 対応 SLA & 補償上限 SOP
│               ├── event_postmortem_limited_gacha.md    # 過去限定ガチャ復盤レポート（Day-4 長草期 -18% DAU 等）
│               ├── liveops_roadmap_next_month.md        # 来月運営ロードマップ・四半期 KPI 目標
│               └── auto_insights_log.md                 # HITL 自動提案専用・追記オンリーのナレッジログ
├── infra/
│   ├── scripts/
│   │   ├── bootstrap_state_bucket.sh                    # GCS Terraform Remote State バケット冪等作成スクリプト（Bash）
│   │   └── bootstrap_state_bucket.ps1                   # GCS Terraform Remote State バケット冪等作成スクリプト（PowerShell）
│   └── terraform/
│       ├── modules/
│       │   └── game_project/                            # 再利用単一ゲーム GCP 基盤モジュール
│       │       ├── versions.tf                          # Terraform (>=1.5) & Google Provider (~>7.0)
│       │       ├── variables.tf                         # リージョン制約（asia-northeast1）・環境・保持期間バリデーション
│       │       ├── main.tf                              # 3 GCS バケット・BQ 4 データセット・3 SA（dbt-runner/dbt-ci/ai-agent-reader）・WIF
│       │       └── outputs.tf                           # バケット名・データセット ID・SA メール・WIF リソース出力
│       └── games/
│           └── chrono_quest/                            # テナント『Chrono Quest』Terraform ルートモジュール
│               ├── backend.tf                           # 空 GCS backend ブロック（-backend-config で注入）
│               ├── versions.tf                          # Terraform & Provider 制約
│               ├── variables.tf                         # プロジェクト・環境・バケット上書き変数
│               ├── main.tf                              # modules/game_project 呼び出し
│               ├── outputs.tf                           # テナント別リソース出力の再エクスポート
│               └── terraform.tfvars.example             # 非機密変数テンプレート
├── scripts/
│   ├── cleanup_ci_datasets.py                           # Allowlist（^ci_pr_[0-9]+_[a-z0-9_]+$）に基づく安全 CI データセット削除
│   ├── generate_synthetic_game_data.py                  # 決定的ゲーム運用履歴データ生成（CSV 出力 / raw_game_ops ロード）
│   ├── ingest_jp_appstore_ranking.py                    # Apple 日本 App Store Top 20 セールスランキングの日次無 DML 冪等取り込み
│   └── train_and_score_bqml.py                          # BigQuery ML 学習・評価・推論（Churn Classifier + ARIMA_PLUS）
├── dbt_project/
│   ├── dbt_project.yml                                  # 階層別マテリアライズ設定 & Seed 明示的型定義
│   ├── profiles/
│   │   └── profiles.yml                                 # 環境分離プロファイル（dev / ci / prod, OAuth/ADC + bytes 課金上限）
│   ├── macros/
│   │   └── generate_schema_name.sql                     # prod はカスタム schema、dev/ci は <target.schema>_<custom> へ分離
│   ├── seeds/
│   │   ├── raw_users.csv                                # ユーザーマスタ（テストアカウント・異常プラットフォーム含む）
│   │   ├── raw_events.csv                               # ゲーム内イベントログ（重複イベント含む）
│   │   ├── raw_payments.csv                             # 課金ログ（JPY/USD混在・負金額異常レコード含む）
│   │   └── raw_cs_tickets.csv                           # カスタマーサポート問い合わせログ
│   ├── models/
│   │   ├── staging/
│   │   │   ├── sources.yml                              # raw_market / raw_game_ops パラメータ化外部ソース定義
│   │   │   ├── stg_users.sql                            # テストアカウント除外・JST 変換
│   │   │   ├── stg_events.sql                           # QUALIFY ROW_NUMBER() 重複排除・JST 変換
│   │   │   ├── stg_payments.sql                         # 1 USD = 150 JPY 換算・正値フィルタ・JST 変換
│   │   │   ├── stg_cs_tickets.sql                       # カテゴリ/ステータス正規化・JST 変換
│   │   │   ├── stg_jp_appstore_ranking.sql              # 外部ランキング重複排除・ranking_record_id 生成・JST 変換
│   │   │   └── schema.yml                               # Staging 層主キー・Enum・非 NULL 品質テスト定義
│   │   ├── intermediate/
│   │   │   └── int_user_daily_summary.sql               # Ephemeral 事前集計 CTE（Fan-out 防止）
│   │   └── marts/
│   │       ├── fct_daily_kpi_summary.sql                # BI 向け日次 KPI テーブル（Partitioned）
│   │       ├── mart_ai_player_churn_context.sql         # AI/RAG 向け離脱予兆ワイドテーブル（Clustered・PII 除外）
│   │       ├── fct_jp_appstore_daily_ranking.sql        # 市場競合日次ファクト（Partitioned & Clustered・冷間起動保護）
│   │       └── schema.yml                               # Marts 層 & analytics_marts_ml 日英バイリンガルメタデータ定義
│   └── tests/
│       ├── assert_positive_payment_amount.sql           # 課金額正値検証カスタムテスト（amount_jpy > 0）
│       ├── assert_valid_appstore_rank_range.sql         # 外部ランキング順位範囲検証（1 <= rank <= 20）
│       └── assert_valid_ml_churn_probability.sql        # ML 離脱確率範囲検証（0.0 <= churn_probability <= 1.0）
├── ai_demo/
│   ├── app.py                                           # Streamlit UI（マルチモーダル入力・セッション履歴・ReAct/単発切替）
│   ├── tenant_config.py                                 # GAME_ID 駆動マルチテナント設定＆ナレッジベース解決モジュール
│   ├── react_liveops_agent.py                           # 受控 ReAct 多段階エージェント（5 ツール・予算/時間上限・断点降級）
│   ├── text_to_sql_demo.py                              # Read-Only SQL 検証器・100MB 上限実行・Gemini/DeepSeek 連携・KB 読込
│   ├── daily_report_agent.py                            # 日次巡検エージェント（鮮度ゲート・ML コンテキスト統合・HITL KB PR 提案）
│   ├── security_guardrails.py                           # PII 脱敏（mask_pii_data）・データ鮮度・24h BQ ジョブ異常監視
│   ├── attachment_parser.py                             # 画像・PDF・CSV・テキスト添付パーサー（サイズ/ページ上限 & PII 保護）
│   ├── memory_store.py                                  # GCS（AI_WORKSPACE_BUCKET）/ ローカル両対応のセッション＆長期メモリ永続化
│   └── memory_distiller.py                              # 会話履歴からの高信頼知見蒸留（confidence >= 0.80 & PII 除去）
├── tests/
│   ├── conftest.py                                      # pytest 共通パス設定
│   ├── test_agent_ml_integration.py                     # BQML 連携・マルチモーダル・Streamlit AppTest オフライン検証
│   ├── test_dbt_env_isolation_and_ci.py                 # dev/ci/prod 分離・Slim CI・CI データセット削除・Workflow 構造検証
│   ├── test_game_registry.py                            # games/registry.yaml スキーマ・非機密レッドライン単体テスト
│   ├── test_generate_synthetic_game_data.py             # 合成ゲームデータ生成器の決定的出力・BQ ロード検証
│   ├── test_ingest_jp_appstore_ranking.py               # App Store セールスランキング RSS 解析・冪等ロード単体テスト
│   ├── test_llm_sql_reviewer_and_docs.py                # llm_sql_reviewer.py（Gemini/DeepSeek）・Compose・ドキュメント整合性検証
│   ├── test_memory_and_attachments.py                   # 二重メモリストア・蒸留器・添付パーサー安全検証
│   ├── test_react_liveops_agent.py                      # ReAct エージェント安全護欄・予算・フォールバック単体テスト
│   ├── test_terraform_structure.py                      # Terraform モジュール構造・変数検証・ブートストラップスクリプト検証
│   └── test_train_and_score_bqml.py                     # BigQuery ML SQL リーク防止・予測ロジック・CLI 検証
├── reports/
│   └── daily_report_2026-12-01.md                       # 生成済み日次 LiveOps 巡検レポート例
└── docs/
    └── images/                                          # テスト実行証跡・リネージ・AI PR レビュー画像（4枚）
```

---

## 4. 4層データアーキテクチャ・環境分離・BigQuery コスト最適化 / Layered Architecture, Env Isolation & Cost Optimization

### 4.1 データセット構成と責務分離 / Layered Modeling & Dataset Architecture

| 層 / Layer | BigQuery Dataset (`prod`) | Materialization | 含まれるアセット / Models, Sources & ML Tables | 主な責務 / Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **1a. Raw (Internal)** | `raw_game_ops` | `seed` / External Load Table | `raw_users`, `raw_events`, `raw_payments`, `raw_cs_tickets` | 社内ゲームデータの忠実な取り込み（[`dbt_project.yml`](dbt_project/dbt_project.yml) および [`generate_synthetic_game_data.py`](scripts/generate_synthetic_game_data.py) で管理） |
| **1b. Raw (External Market)** | `raw_market` | External ELT Table (`$YYYYMMDD` + `WRITE_TRUNCATE`) | `jp_appstore_daily_ranking`（[`sources.yml`](dbt_project/models/staging/sources.yml) で参照） | Apple 日本 App Store Top 20 セールスランキングを [`ingest_jp_appstore_ranking.py`](scripts/ingest_jp_appstore_ranking.py) により **無 DML で日次冪等ロード**（社内 PII と物理分離） |
| **2. Staging** | `staging` | `view` + BigQuery ML Models | `stg_users`, `stg_events`, `stg_payments`, `stg_cs_tickets`, `stg_jp_appstore_ranking`, `bqml_player_churn_classifier`, `bqml_kpi_dau_arima`, `bqml_kpi_revenue_arima` | 1:1 クレンジング（JST `Asia/Tokyo` 統一、テストユーザー除外、重複排除、為替換算、決定論的代理キー生成）および BQML 学習済みモデル格納 |
| **3. Intermediate** | *(物理テーブルなし)* | `ephemeral` | `int_user_daily_summary` | `(user_id, activity_date_jst)` 粒度の業務中間集計（CTE 展開によりストレージ費用ゼロ） |
| **4. Marts** | `analytics_marts` | `table` | `fct_daily_kpi_summary`, `mart_ai_player_churn_context`, `fct_jp_appstore_daily_ranking`, `mart_ml_player_churn_scores`, `mart_ml_kpi_forecast` | BI ダッシュボード・競合ランキング時系列分析・生成 AI / ReAct エージェント・BigQuery ML バッチ予測の最終配信マート |

### 4.2 `dev` / `ci` / `prod` 環境分離と `generate_schema_name` ルーティング / Environment Isolation

[`dbt_project/profiles/profiles.yml`](dbt_project/profiles/profiles.yml) と [`generate_schema_name.sql`](dbt_project/macros/generate_schema_name.sql) により、同一のゲーム GCP プロジェクト内で開発者・PR CI・本番ジョブが互いのテーブルを破壊しない分離設計を強制しています。

| Target | 出力データセット名 / Output Datasets | 認証アイデンティティ / Identity | BigQuery 課金上限 / Cost Guardrail | `raw_*` / `seeds` の扱い / Raw & Seed Policy |
| :--- | :--- | :--- | :--- | :--- |
| **`dev`** | `dev_<DBT_USER>_staging`<br>`dev_<DBT_USER>_analytics_marts` | 開発者ローカル ADC (`method: oauth`) | `5 GB` (`5,368,709,120` bytes) | `prod` の `raw_game_ops` / `raw_market` を読み取り専用参照。`seeds` は初回や検証時のみ手動ロード |
| **`ci`** | `ci_pr_<PR番号>_staging`<br>`ci_pr_<PR番号>_analytics_marts` | `dbt-ci` SA (GitHub OIDC WIF) | `1 GB` (`1,073,741,824` bytes) | `prod` の `raw_*` を `dataViewer` で読み取り専用参照。CI では `--exclude resource_type:seed` でスキップ。PR クローズ時即時削除＋日次 72h 超過削除 |
| **`prod`** | `staging`<br>`analytics_marts` | `dbt-runner` SA (GitHub OIDC WIF) | *(本番スケジュール運用)* | `raw_game_ops` / `raw_market` は `prod` にのみ存在。`seeds` は新プロジェクト冷間起動時のみロード |

- **`generate_schema_name` 動作**: `target.name == 'prod'` のときのみモデル定義のカスタムスキーマ（`staging`, `analytics_marts`）をそのまま使用し、`dev` / `ci` では `<target.schema>_<custom_schema_name>`（例：`dev_local_staging`、`ci_pr_42_analytics_marts`）へ自動ルーティングします。

### 4.3 BigQuery クエリ・ストレージコスト最適化 / Cost & Performance Optimizations

- **明示的カラムプルーニング（`SELECT *` 禁止）**: [`AGENTS.md`](AGENTS.md) の規約により全モデル（Staging 層・Marts 層・AI ツール生成 SQL を含む）で必要列のみを明示指定し、列指向ストレージである BigQuery のスキャンバイト数を最小化しています。
- **Ephemeral 事前集計 & Fan-out 防止**: [`int_user_daily_summary.sql`](dbt_project/models/intermediate/int_user_daily_summary.sql) では、`WHERE EXISTS` による非テストユーザーの早期フィルタリングと、イベント・課金・CS の事前 `GROUP BY`（Early Aggregation）を実施した上で結合し、多対多結合によるメトリクス重複計上と計算コスト増大を防止しています。
- **物理パーティショニングとクラスタリング**:
  - [`fct_daily_kpi_summary.sql`](dbt_project/models/marts/fct_daily_kpi_summary.sql): `metric_date_jst`（日次 `DATE`）で **Partitioning**。
  - [`mart_ai_player_churn_context.sql`](dbt_project/models/marts/mart_ai_player_churn_context.sql): `['churn_risk_level', 'platform']` で **Clustering**。
  - [`fct_jp_appstore_daily_ranking.sql`](dbt_project/models/marts/fct_jp_appstore_daily_ranking.sql): `ranking_date_jst`（日次 `DATE`）で **Partitioning**、`['app_id', 'rank']` で **Clustering**。
  - BigQuery ML 配信テーブル（[`train_and_score_bqml.py`](scripts/train_and_score_bqml.py)）: `mart_ml_player_churn_scores` は `ml_risk_tier, platform` でクラスタリング、`mart_ml_kpi_forecast` は `metric_date_jst` でパーティショニング＋`metric_name, record_type` でクラスタリング。
- **無 DML `$YYYYMMDD` パーティションデコレータ冪等ロード**: [`ingest_jp_appstore_ranking.py`](scripts/ingest_jp_appstore_ranking.py) は `raw_market.jp_appstore_daily_ranking$YYYYMMDD` へ `WRITE_TRUNCATE` で直接書き込むため、`DELETE` / `MERGE` なしで再実行の完全な冪等性を実現しています。
- **時系列ギャップ耐性と冷間起動保護 (`has_prev_day_baseline`)**: [`fct_jp_appstore_daily_ranking.sql`](dbt_project/models/marts/fct_jp_appstore_daily_ranking.sql) は `date_spine` との厳密な `(app_id, prev_ranking_date_jst)` `LEFT JOIN` と `has_prev_day_baseline` ガードにより、Day-1 誤警報を防止します。
- **東京リージョン統一 & GCS ライフサイクル管理**: 全バケットとデータセットを `asia-northeast1` に統一し、非カレントバージョン（3 世代超過かつ 30 日経過）削除・未完了マルチパートアップロード 7 日中断・`chat_sessions/` 保持期間ライフサイクルを設定しています。

---

## 5. データ品質ゲート・BigQuery ML・自動テスト / Data Quality Gate, BigQuery ML & Automated Tests

**[JA]**  
本基盤では、本番マートへ汚染データを流さないために **計 132 件の dbt テスト**（汎用スキーマ / ソーステスト **129 件**：`staging`・ソース 70 件 + `marts`・ML ソース 59 件、およびカスタムビジネスルール SQL テスト **3 件**）を品質ゲートとして実装しています。さらに、[`scripts/train_and_score_bqml.py`](scripts/train_and_score_bqml.py) により BigQuery 上で直接機械学習モデルを学習・推論し、**145 件のオフライン `pytest` 単体テスト**でパイプライン・Terraform・ReAct エージェント・メモリ／添付・LLM レビュー・ドキュメント整合性を自動検証しています。

**[EN]**  
To prevent corrupted records from propagating into BI and AI marts, the pipeline enforces **132 automated dbt tests** (**129** generic schema/source tests: 70 across staging & sources + 59 across marts & ML delivery sources, plus **3** singular business-rule SQL tests). In-warehouse ML models are trained and scored via [`scripts/train_and_score_bqml.py`](scripts/train_and_score_bqml.py), and **145 offline `pytest` unit tests** validate ingestion, BQML SQL generation, Terraform modular structure, `dev`/`ci`/`prod` isolation, ReAct guardrails, workspace memory, attachment parsing, LLM SQL review, and documentation hygiene without touching live GCP or LLM endpoints.

| 品質チェック / ML コンポーネント | 実装場所 / Implementation | 検証内容・設計ポイント / Target & Behavior |
| :--- | :--- | :--- |
| **テストアカウント＆重複除外** | [`stg_users.sql`](dbt_project/models/staging/stg_users.sql), [`stg_events.sql`](dbt_project/models/staging/stg_events.sql) | `is_test_account = true` 除外、`QUALIFY ROW_NUMBER()` 重複排除 |
| **主キー＆Enum 品質ゲート（129 Generic）** | [`sources.yml`](dbt_project/models/staging/sources.yml), [`staging/schema.yml`](dbt_project/models/staging/schema.yml), [`marts/schema.yml`](dbt_project/models/marts/schema.yml) | 全モデル・ソースの主キー `unique` + `not_null`、6 種 Enum 列 + `ml_risk_tier` / `metric_name` / `record_type` に `accepted_values` 強制 |
| **カスタム SQL テスト（3 Singular）** | [`assert_positive_payment_amount.sql`](dbt_project/tests/assert_positive_payment_amount.sql), [`assert_valid_appstore_rank_range.sql`](dbt_project/tests/assert_valid_appstore_rank_range.sql), [`assert_valid_ml_churn_probability.sql`](dbt_project/tests/assert_valid_ml_churn_probability.sql) | `amount_jpy > 0`、`1 <= rank <= 20`、`0.0 <= churn_probability <= 1.0` を検証 |
| **BigQuery ML 離脱予測＆KPI予測** | [`train_and_score_bqml.py`](scripts/train_and_score_bqml.py) | 時間リーク防止のローリングカットオフ（OOT 分割）付き `BOOSTED_TREE_CLASSIFIER` + `ML.EXPLAIN_PREDICT`、`ARIMA_PLUS`（`holiday_region='JP'`）による 95% 異常検知＆7日予測 |
| **オフライン `pytest` 単体テスト（145件）** | [`tests/`](tests/) | Terraform 構造、ゲーム登録台帳、`dev`/`ci`/`prod` 分離 & `cleanup_ci_datasets.py`、BQML、`ingest_jp_appstore_ranking.py`、ReAct 安全護欄、メモリ＆添付、[`llm_sql_reviewer.py`](.github/scripts/llm_sql_reviewer.py) を網羅 |

### 品質ゲート検証証跡 / Data Quality Gate Evidence

#### 異常データ検知時（`dbt test` による品質ゲート遮断 / Gate Failure on Dirty Data）
![dbt test failure catching invalid platform and negative payment](docs/images/dbt_test_fail.png)

#### データ修正・正常化後の全テスト合格（All Quality Checks Passed）
![dbt test passing after data remediation](docs/images/dbt_test_pass.png)

#### dbt データリネージ（End-to-End Lineage Graph）
![dbt lineage graph from raw seeds to analytics marts](docs/images/dbt_lineage.png)

---

## 6. 生成AI・受控 ReAct エージェントと最小権限分離 / Generative AI, Bounded ReAct Agent & Least-Privilege Isolation

### 6.1 PII 隔離と最小権限 IAM 境界 / Zero-PII Mart & Least-Privilege IAM

| サービスアカウント / SA | GCS バケット権限 | `raw_game_ops` / `raw_market` | `staging` | `analytics_marts` | プロジェクト・その他権限 / Project & WIF Roles |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`dbt-runner`** | `raw_data_lake`: `objectViewer`<br>`dbt_artifacts`: `objectUser` | `bigquery.dataEditor` | `bigquery.dataEditor` | `bigquery.dataEditor` | `roles/bigquery.jobUser` + `roles/iam.workloadIdentityUser` *(GitHub OIDC WIF)* |
| **`dbt-ci`** | `dbt_artifacts`: `objectViewer` | `bigquery.dataViewer` *(RO)* | `bigquery.dataViewer` *(RO Prod)* | `bigquery.dataViewer` *(RO Prod)* | `roles/bigquery.user` + `roles/bigquery.jobUser` *(一時 `ci_pr_*` のみ管理)* + WIF |
| **`ai-agent-reader`** | `ai_workspace`: `objectUser`<br>`raw_data_lake` / `dbt_artifacts`: **なし** | **なし (Denied)** | **なし (Denied)** | `roles/bigquery.dataViewer` *(RO)* | `roles/bigquery.jobUser`, `roles/bigquery.readSessionUser` + WIF |

- **インフラ層での厳格隔離**: [`infra/terraform/modules/game_project/main.tf`](infra/terraform/modules/game_project/main.tf) は静的 JSON キー（`google_service_account_key`）を一切発行せず、ローカル ADC・Cloud Run 実行時 SA・GitHub OIDC WIF のみを利用します。`ai-agent-reader` は `analytics_marts` のみ読み取り可能で、`raw_*` や `staging` には一切アクセスできません。
- **モデル層での PII 排除**: [`mart_ai_player_churn_context.sql`](dbt_project/models/marts/mart_ai_player_churn_context.sql) および [`train_and_score_bqml.py`](scripts/train_and_score_bqml.py) の `mart_ml_player_churn_scores` は `user_id` のみを保持し、`username` やメールアドレス等の PII を除外します。

### 6.2 RAG / Text-to-SQL メタデータ・マルチモーダル・二重記憶層 / Metadata, Multimodal & Dual-Layer Memory

- **日英バイリンガル・データカタログ & テナント分離ナレッジベース**: [`dbt_project/models/marts/schema.yml`](dbt_project/models/marts/schema.yml) に全 BI マート・AI マート・BigQuery ML テーブルの `[JA]` / `[EN]` 算出定義を網羅し、[`tenant_config.py`](ai_demo/tenant_config.py) が `GAME_ID` に応じて [`games/chrono_quest/knowledge_base/game_ops_benchmarks.md`](games/chrono_quest/knowledge_base/game_ops_benchmarks.md) と `internal_docs/*.md` を動的ロードして根拠ある提案を行います。
- **マルチモーダル添付 & 永続メモリ**: [`attachment_parser.py`](ai_demo/attachment_parser.py)（画像・PDF・CSV・テキストの容量/ページ数制限と PII マスク）、[`memory_store.py`](ai_demo/memory_store.py)（`AI_WORKSPACE_BUCKET` 指定時は GCS、未指定時は `./local_ai_workspace` へ自動フォールバック）、[`memory_distiller.py`](ai_demo/memory_distiller.py)（高信頼知見の自動蒸留と上書き管理）を搭載しています。

### 6.3 受控 ReAct 多段階エージェントと安全護欄 / Bounded ReAct Agent & Guardrails

[`react_liveops_agent.py`](ai_demo/react_liveops_agent.py)（[`app.py`](ai_demo/app.py) のデフォルトモード）は、5 つの受控ツール（`get_dbt_schema`, `execute_readonly_bigquery`, `search_internal_knowledge`, `get_jp_appstore_ranking`, `check_platform_health`）と厳格なサーキットブレーカーを備えています：
- **`SecurityViolationError` 即時ハード遮断**: `DROP`・対象外データセット・クロスプロジェクト参照・`SELECT *` を検知した瞬間に LLM へ再注入せず即停止。
- **予算・回数・時間の上限**: 1 リクエスト **100 MB** 累計課金上限（残余 **10 MB** 未満で SQL 拒否）、SQL 実行最大 **3 回**・エラー修復最大 **2 回**、総ステップ **5 回**・総経過時間 **45 秒**（**35 秒**到達で新規ツール呼び出し停止）。
- **Gemini ↔ DeepSeek 断点無損フォールバック & PII マスク**: `CanonicalToolTurn` 履歴と `mask_pii_data()` により、障害時フォールバックとメール/IP/電話番号マスクを自動適用します。

---

## 7. CI/CD と Slim CI ワークフロー / CI/CD, Slim CI & Keyless WIF Automation

本プラットフォームは **4 本の GitHub Actions ワークフロー**で品質ゲート・Slim CI・残留リソース掃除・自律日次運用を完全自動化しています：

1. **[`.github/workflows/ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml)**（`push` / `pull_request` on `main`, `workflow_dispatch`）
   - **`lint-and-unit-tests`**: `uv sync --frozen --all-groups` → `uv run pre-commit run --all-files`（`check-yaml` / `ruff-check` / `ruff-format` / `sqlfluff-lint` 等）→ `uv run pytest -v tests/`。
   - **`terraform-static-check`**: `terraform fmt -check -diff -recursive infra/terraform`、`init -backend=false` + `validate`（モジュール＆`chrono_quest` ルート）、`TFLint`（プラグインキャッシュ＋`GITHUB_TOKEN` 認証）、`Checkov` セキュリティスキャン。
   - **`gitleaks-scan`**: 全履歴の機密情報スキャン。
   - **`docker-build-check`**: ルート [`Dockerfile`](Dockerfile) のビルド検証。
2. **[`.github/workflows/ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml)**（`dbt_project/**`, `games/registry.yaml`, `AGENTS.md`, `llm_sql_reviewer.py` 変更 PR）
   - **`discover-games`**: [`games/registry.yaml`](games/registry.yaml) から `enabled: true` のテナントを検出しマトリクス生成。
   - **`dbt-slim-ci`**: `dbt-ci` SA（WIF）で GCS (`gs://<GCP_PROJECT_ID>-<GAME_SLUG>-dbt-artifacts/prod/manifest.json`) から本番マニフェストを取得し、`dbt build --target ci --select state:modified+ --defer --state dbt_project/prod_artifacts --exclude resource_type:seed` を実行（初回未存在時は全量 CI ビルドへ自動フォールバック）。
   - **`llm-sql-review`（`LLM SQL Governance Review`）**: `BASE_REF` を環境変数経由で安全に受け取り PR の SQL/YAML 差分を抽出。[`llm_sql_reviewer.py`](.github/scripts/llm_sql_reviewer.py) が `LLM_PROVIDER`（Repository Variable、デフォルト `gemini`、または `deepseek`）に応じて Gemini API（`google-genai`）または DeepSeek API（`openai`）を呼び出し、`## 🤖 LLM SQL Governance Review (<ProviderName>)` として PR にコメント投稿します。
3. **[`.github/workflows/ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml)**（PR クローズ時 + 毎日 03:00 JST + 手動実行）
   - `dbt-ci` SA（WIF）で [`scripts/cleanup_ci_datasets.py`](scripts/cleanup_ci_datasets.py) を実行。厳格な Allowlist `^ci_pr_[0-9]+_[a-z0-9_]+$` により `prod` / `dev_*` を絶対保護しつつ、クローズされた PR の `ci_pr_<N>_*` データセット、および **72 時間超過**の残留 CI データセットを自動削除します。
4. **[`.github/workflows/daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml)**（毎日 09:00 JST + 手動実行）
   - **Job 1 (`ingest-and-transform-market`, `dbt-runner` WIF)**: [`ingest_jp_appstore_ranking.py`](scripts/ingest_jp_appstore_ranking.py) で日次冪等ロード → `dbt run --target prod --select +fct_jp_appstore_daily_ranking` → `dbt test --target prod --select fct_jp_appstore_daily_ranking` → `dbt compile --target prod` 実行後に最新の `manifest.json` を GCS `dbt_artifacts` バケットへアップロード（翌日の Slim CI `--defer` 用ベースライン更新）。
   - **Job 2 (`daily-liveops-report`, `ai-agent-reader` WIF, `if: !cancelled()`)**: [`daily_report_agent.py`](ai_demo/daily_report_agent.py) が `GAME_ID` に応じた鮮度ゲート・ML コンテキスト・KPI 深掘り・日本語日報生成・30日 Artifact 保存を実施し、再現性の高い知見があれば `games/<game_id>/knowledge_base/internal_docs/auto_insights_log.md`（初期テナントは [`auto_insights_log.md`](games/chrono_quest/knowledge_base/internal_docs/auto_insights_log.md)）への Append-Only HITL PR（`peter-evans/create-pull-request@v6`）を自動起票します。

#### LLM による PR SQL ガバナンス自動レビュー結果 / Automated PR Review Preview
![LLM SQL Governance Review PR comment preview](docs/images/ai_pr_review.png)

---

## 8. 実運用・開発ガイド / Practical Operations & Onboarding Guides

### 8.1 ローカル再現と開発 / Local Reproduction & Development

**[JA / EN]**  
ローカル環境では `uv` で依存関係と品質フックを統一管理し、BigQuery 上では `dev_<DBT_USER>_*` データセット（5 GB 上限）を用いて本番データを汚さずに開発・テストできます。

```bash
# 1. 開発・パイプライン・エージェント全依存グループをロックファイル通りに同期
uv sync --frozen --all-groups

# 2. 静的チェック・フォーマット・SQLFluff (pre-commit) と全オフライン単体テストを実行
uv run pre-commit run --all-files
uv run pytest -v tests/

# 3. ローカル環境変数テンプレートをコピー（.env は gitignored。実キーや本番 ID を絶対にコミットしない）
cp .env.example .env
# .env を編集し GCP_PROJECT_ID / DBT_USER / LLM_PROVIDER / GEMINI_API_KEY 等を設定

# 4. ADC ログインと dbt 構文・dev ビルド検証（GCP_PROJECT_ID を設定済みの場合）
gcloud auth application-default login
export GCP_PROJECT_ID="<YOUR_GCP_PROJECT_ID>"
export DBT_USER="local"

uv run dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project
uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target dev
```

#### Docker Compose によるローカル起動 / Running Locally via Docker Compose

[`docker-compose.yml`](docker-compose.yml) を利用すると、Streamlit Agent UI（`agent-ui`）およびオンデマンド dbt 実行環境（`--profile dbt`）をローカル ADC マウント付きで即座に起動できます（Windows で ADC パスを変更する場合は `.env` に `GCLOUD_ADC_DIR=C:/Users/<YOU>/AppData/Roaming/gcloud` を指定してください）：

```bash
# 1. Streamlit Agent UI を http://localhost:8080 で起動（./local_ai_workspace と ADC を自動マウント）
docker compose up agent-ui

# 2. Docker Compose 経由でオンデマンド dbt parse / build (--target dev) を実行
docker compose --profile dbt run --rm dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project
docker compose --profile dbt run --rm dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target dev
```

---

### 8.2 全新 GCP プロジェクトへのデプロイ / Deploying to a Fresh GCP Project

**[JA / EN]**  
新しい GCP プロジェクトへ『Chrono Quest』環境を一から構築し、GitHub Actions と Cloud Run を接続する手順です。

```bash
# 1. GCS Terraform Remote State バケットを冪等作成（Linux/macOS または PowerShell）
export GCP_PROJECT_ID="<YOUR_GCP_PROJECT_ID>"
./infra/scripts/bootstrap_state_bucket.sh --project-id "$GCP_PROJECT_ID"
# PowerShell の場合: .\infra\scripts\bootstrap_state_bucket.ps1 -ProjectId "<YOUR_GCP_PROJECT_ID>"

# 2. Terraform 初期化（遠端 GCS backend）・プラン確認・適用
cp infra/terraform/games/chrono_quest/terraform.tfvars.example infra/terraform/games/chrono_quest/terraform.tfvars
# terraform.tfvars の project_id / github_repository を編集後:
terraform -chdir=infra/terraform/games/chrono_quest init \
  -backend-config="bucket=${GCP_PROJECT_ID}-tfstate" \
  -backend-config="prefix=terraform/state"
terraform -chdir=infra/terraform/games/chrono_quest plan
terraform -chdir=infra/terraform/games/chrono_quest apply
```

3. **GitHub Environment (`chrono_quest`) ＆ Repository Secrets / Variables 設定 / Configure GitHub Secrets & Variables**:
   - **Environment Secrets（Settings → Environments → `chrono_quest`）**：Terraform の `outputs` を確認し、テナント固有の GCP/WIF 資格情報と `daily_liveops_report.yml` 用 LLM キーを登録（[`games/registry.yaml`](games/registry.yaml) に秘密値を書かない）：
     - `GCP_PROJECT_ID`
     - `GCP_WIF_PROVIDER`（`wif_provider_name`）
     - `GCP_WRITER_SERVICE_ACCOUNT`（`dbt_runner_service_account_email`）
     - `GCP_READER_SERVICE_ACCOUNT`（`ai_agent_reader_service_account_email`）
     - `GCP_CI_SERVICE_ACCOUNT`（`dbt_ci_service_account_email`）
     - `GEMINI_API_KEY` / `DEEPSEEK_API_KEY`（`daily_liveops_report.yml` 実行用；任意で Environment Secret `LLM_PROVIDER`）
   - **Repository Secrets & Variables（Settings → Secrets and variables → Actions）**：[`ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml) の `llm-sql-review` ジョブは `environment` を持たない PR 単位ジョブのため、リポジトリレベルにも以下を登録します：
     - Repository Secrets：`GEMINI_API_KEY`、`DEEPSEEK_API_KEY`
     - Repository Variable（任意）：`LLM_PROVIDER`（`gemini` または `deepseek`、未設定時は `gemini`）
4. **データ冷間起動・BigQuery ML・初期 Manifest 登録 / Cold-Start Data, BQML & Initial Manifest**:

```bash
# 1. 初回のみ raw_game_ops へ Seed ロード（または合成履歴データ生成器を利用）
uv run dbt seed --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
# (任意) 合成ゲームデータで検証する場合:
# uv run python scripts/generate_synthetic_game_data.py --mode bigquery --project-id "$GCP_PROJECT_ID"

# 2. 外部 App Store ランキング取り込み + prod モデル構築・品質テスト（BQML テーブル作成前のため analytics_marts_ml+ は除外）
uv run python scripts/ingest_jp_appstore_ranking.py
uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --exclude resource_type:seed source:analytics_marts_ml+

# 3. BigQuery ML モデル学習＆スコアリング（mart_ml_* 生成）+ ML テスト実行
uv run python scripts/train_and_score_bqml.py --project-id "$GCP_PROJECT_ID"
uv run dbt test --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod --select source:analytics_marts_ml+

# 4. 初回 Slim CI 用に prod manifest.json を GCS dbt_artifacts バケットへアップロード
uv run dbt compile --profiles-dir dbt_project/profiles --project-dir dbt_project --target prod
gcloud storage cp dbt_project/target/manifest.json "gs://${GCP_PROJECT_ID}-chrono-quest-dbt-artifacts/prod/manifest.json"
```

5. **Cloud Run セキュアデプロイ（Secret Manager + Scale-to-Zero） / Secure Cloud Run Deployment**:

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com --project="$GCP_PROJECT_ID"

printf "%s" "<YOUR_GEMINI_API_KEY>" | gcloud secrets create gemini-api-key --data-file=- --replication-policy="automatic" --project="$GCP_PROJECT_ID"
printf "%s" "<YOUR_DEEPSEEK_API_KEY>" | gcloud secrets create deepseek-api-key --data-file=- --replication-policy="automatic" --project="$GCP_PROJECT_ID"

for SECRET_NAME in gemini-api-key deepseek-api-key; do
  gcloud secrets add-iam-policy-binding "$SECRET_NAME" \
    --member="serviceAccount:ai-agent-reader@${GCP_PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor" \
    --project="$GCP_PROJECT_ID"
done

gcloud run deploy chrono-quest-ai-demo \
  --source . \
  --region asia-northeast1 \
  --project "$GCP_PROJECT_ID" \
  --service-account "ai-agent-reader@${GCP_PROJECT_ID}.iam.gserviceaccount.com" \
  --min-instances 0 \
  --allow-unauthenticated \
  --set-env-vars "GCP_PROJECT_ID=${GCP_PROJECT_ID},LLM_PROVIDER=gemini,AI_WORKSPACE_BUCKET=${GCP_PROJECT_ID}-chrono-quest-ai-workspace-prod" \
  --set-secrets "GEMINI_API_KEY=gemini-api-key:latest,DEEPSEEK_API_KEY=deepseek-api-key:latest"
```

---

### 8.3 CI/CD と Slim CI 運用の確認 / Operating CI/CD & Slim CI

| ワークフロー / Workflow | トリガー / Trigger | 主な動作 / Execution Behavior |
| :--- | :--- | :--- |
| [`ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml) | PR / Push (`main`) / Manual | `uv sync --frozen --all-groups` → `pre-commit run --all-files` → `pytest -v tests/` → Terraform (`fmt`/`validate`/`tflint`/`checkov`) → `gitleaks` → `docker build` |
| [`ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml) | dbt/SQL/YAML/Registry 変更 PR / Manual | `discover-games` → `dbt-slim-ci`（`dbt-ci` WIF で `manifest.json` 取得し `state:modified+ --defer`、未存在時は全量ビルド）＋ `llm-sql-review`（`LLM_PROVIDER=gemini\|deepseek` で `LLM SQL Governance Review` 投稿） |
| [`ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml) | PR Close / Daily `03:00 JST` / Manual | `dbt-ci` WIF で `scripts/cleanup_ci_datasets.py` 実行（PR 終了時は `ci_pr_<N>_*`、定時は **72h 超過**の残留 CI データセットを安全削除） |
| [`daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml) | Daily `09:00 JST` / Manual | Job 1（`dbt-runner`）で市場データ取得・`dbt run --target prod --select +fct_jp_appstore_daily_ranking` / `dbt test --target prod --select fct_jp_appstore_daily_ranking`・`manifest.json` 更新 → Job 2（`ai-agent-reader`）で巡検レポート生成＆HITL KB PR 起票 |

---

### 8.4 新規日本区ゲームテナント追加ガイド（4 ステップ） / Onboarding a New JP Game Tenant (4-Step Checklist)

**[JA]** 本プラットフォームは「1 ゲーム ＝ 1 独立 GCP プロジェクト（`asia-northeast1`）」モデルを採用しています。新しいゲーム（例：`star_odyssey`）を追加する際は、以下の **4 ステップ**のみで全自動化パイプラインへ組み込めます：

1. **新規 GCP プロジェクト作成＆TFState バケット初期化**:
   - `asia-northeast1` 向けに新しい独立 GCP プロジェクトを作成し、`./infra/scripts/bootstrap_state_bucket.sh --project-id "<NEW_GAME_PROJECT_ID>"` を実行して `<NEW_GAME_PROJECT_ID>-tfstate` を作成します。
2. **Terraform テナントディレクトリ複製＆適用**:
   - [`infra/terraform/games/chrono_quest/`](infra/terraform/games/chrono_quest/) を `infra/terraform/games/<game_id>/` にコピーし、`main.tf` の `game_id` / `game_display_name` および `terraform.tfvars` を新ゲーム用に書き換えて `terraform init -backend-config=...` と `terraform apply` を実行します（GCS バケット 3 つ・BigQuery 4 データセット・3 SA・GitHub WIF が自動構築されます）。
3. **GitHub Environment 設定**:
   - GitHub リポジトリに同名 Environment（例：`star_odyssey`）を作成し、Terraform 出力から `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_WRITER_SERVICE_ACCOUNT`, `GCP_READER_SERVICE_ACCOUNT`, `GCP_CI_SERVICE_ACCOUNT` および LLM API キーを登録します。
4. **[`games/registry.yaml`](games/registry.yaml) に 1 エントリ追記（＋テナント設定・KB 作成）**:
   - `games/<game_id>/README.md`、`games/<game_id>/config.yaml`、および `games/<game_id>/knowledge_base/`（`game_ops_benchmarks.md` + `internal_docs/*.md`）を作成し、[`games/registry.yaml`](games/registry.yaml) の `games:` 配下へ非機密エントリ（`game_id`, `display_name`, `region: asia-northeast1`, `enabled: true`, `github_environment`）を 1 件追記します。以降の PR Slim CI・CI データセット削除・日次巡検（`GAME_ID=${{ matrix.game_id }}`）・AI エージェント（`tenant_config.py`）がコード変更ゼロで新ゲームを認識します。

**[EN]** To onboard a new Japan-region game tenant (e.g., `star_odyssey`) under the isolated per-game GCP project architecture, complete this **4-step checklist**:

1. **Create an isolated GCP project & bootstrap TFState**: Provision a dedicated GCP project for the game and run `./infra/scripts/bootstrap_state_bucket.sh --project-id "<NEW_GAME_PROJECT_ID>"` (in `asia-northeast1`).
2. **Copy & apply Terraform tenant root**: Copy `infra/terraform/games/chrono_quest/` to `infra/terraform/games/<game_id>/`, update `game_id` and `game_display_name` in `main.tf` (keep `source = "../../modules/game_project"`), and run `terraform init -backend-config=...` + `terraform apply`.
3. **Configure GitHub Environment**: Create a matching GitHub Environment (e.g., `star_odyssey`) and store `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_WRITER_SERVICE_ACCOUNT`, `GCP_READER_SERVICE_ACCOUNT`, `GCP_CI_SERVICE_ACCOUNT`, and LLM API secrets.
4. **Register 1 entry in [`games/registry.yaml`](games/registry.yaml) & add tenant config/KB**: Create `games/<game_id>/README.md`, `games/<game_id>/config.yaml`, and `games/<game_id>/knowledge_base/` (no secrets or PII), and append one non-sensitive game entry (`game_id`, `display_name`, `region: asia-northeast1`, `enabled: true`, `github_environment`) to [`games/registry.yaml`](games/registry.yaml). All matrix workflows (`ci_dbt_slim.yml`, `ci_dbt_cleanup.yml`, `daily_liveops_report.yml` passing `GAME_ID`) and `ai_demo/tenant_config.py` will automatically isolate and serve the new tenant with zero code changes.

---

## License & Governance

本リポジトリ内のすべてのコード・インフラ定義・dbt モデルおよび生成アセットは [`AGENTS.md`](AGENTS.md) に定義されたデータガバナンス・環境分離・セキュリティ・プライバシー規約に準拠しています。
