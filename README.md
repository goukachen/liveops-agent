# LiveOps Agent — Multi-Game Cloud-Native ELT & AI Data Governance Platform

**マルチゲーム対応 LiveOps Agent 向け GCP クラウドネイティブ ELT・受控 ReAct AI エージェント・データガバナンス基盤**  
**Multi-Game LiveOps Agent Platform: Cloud-Native ELT, Bounded ReAct AI Agent & Data Governance on Google Cloud**

[![Terraform](https://img.shields.io/badge/IaC-Terraform_v1.5%2B-7B42BC?logo=terraform)](infra/terraform/)
[![Google Cloud](https://img.shields.io/badge/Cloud-GCP_%7C_BigQuery_%7C_GCS_%7C_Cloud_Run_%7C_Secret_Manager-4285F4?logo=googlecloud)](infra/terraform/main.tf)
[![dbt-bigquery](https://img.shields.io/badge/ELT-dbt--bigquery-FF694B?logo=dbt)](dbt_project/dbt_project.yml)
[![AI Agent](https://img.shields.io/badge/AI_Agent-Bounded_ReAct_%28Gemini_%2B_DeepSeek%29-00A67E)](ai_demo/react_liveops_agent.py)
[![Tests](https://img.shields.io/badge/Tests-82_dbt_%2B_20_pytest-2EA44F)](tests/)
[![CI/CD](https://img.shields.io/badge/CI%2FCD-3_GitHub_Actions_Workflows_%2B_WIF-2088FF?logo=githubactions)](.github/workflows/dbt_ci_and_ai_review.yml)

---

## 1. プロジェクト概要 / Project Overview

**[JA]**  
本リポジトリ（`liveops-agent`）は、v1 の単一ゲーム向け基盤 `chrono-quest-data-platform` から進化した、**マルチゲーム運営（LiveOps）向けクラウドネイティブ ELT・生成AI データガバナンス基盤**です。日本リージョン（`asia-northeast1`）向けに**ゲーム単位の独立 GCP プロジェクト分離（Per-Game GCP Project Isolation）**アーキテクチャを採用し、最初のオンボード済みテナントとしてクロスプラットフォームRPG **『Chrono Quest』**（`chrono_quest`、[`games/registry.yaml`](games/registry.yaml) にて登録）を収容しています。各ゲームのゲーム内テレメトリログ・課金トランザクション・カスタマーサポート（CS）問い合わせデータに加え、**Apple 日本 App Store ゲームセールスランキング（Top 20・日次冪等 ELT）** を統合し、**BI可視化**および**生成AI（受控 ReAct 多段階エージェント / RAG / Text-to-SQL による離脱予兆検知・CS分析・自律日次巡検）**へ安全かつ低コストに供給します。  
Terraform による最小権限 IAM（GitHub OIDC / Workload Identity Federation 連携）・GCS Raw Data Lake・BigQuery 4データセット構成から、dbt による 4 層モデリング・**82 項目の自動データ品質ゲート**・オフライン `pytest` 単体テスト群、Cloud Run（Scale-to-Zero + Secret Manager）上での Gemini/DeepSeek 断点フォールバック対応 ReAct エージェント実行、さらには**無鍵 WIF デュアルジョブ構成の日次自律巡検＋Human-in-the-Loop（HITL）ナレッジベース自動 PR** および 3 本の GitHub Actions CI/CD ワークフローまでを一貫してコード化しています。

**[EN]**  
This repository (`liveops-agent`) implements an end-to-end, **multi-game LiveOps cloud-native ELT and AI data governance platform**, evolved from the v1 single-game codebase (`chrono-quest-data-platform`). Architected for the Japan region (`asia-northeast1`) with **per-game GCP project isolation**, its first onboarded tenant is the cross-platform mobile game **Chrono Quest** (`chrono_quest`, registered in [`games/registry.yaml`](games/registry.yaml)). It unifies internal gameplay telemetry, multi-currency payment logs, and customer support tickets with **daily idempotent Apple Japan App Store Top 20 Grossing Games ELT** into governed BigQuery datasets serving **BI dashboards**, **Text-to-SQL / RAG**, and **autonomous LiveOps inspection**.  
From least-privilege Terraform IaC (4 BigQuery datasets including `raw_market`, GCS Raw Data Lake, and keyless GitHub OIDC/WIF), 4-layer dbt modeling with **82 dbt quality tests** and offline `pytest` unit tests, to a **Bounded ReAct Multi-Step Agent** on Cloud Run (Scale-to-Zero + Secret Manager with Gemini → DeepSeek checkpoint fallback), **keyless WIF dual-job daily LiveOps reporting with HITL Knowledge Base PRs**, and **3 GitHub Actions CI/CD pipelines**, every rule in `AGENTS.md` is enforced as code.

### 技術スタック / Tech Stack

| 領域 / Domain | 採用技術 / Technology | 主な役割 / Role in This Platform |
| :--- | :--- | :--- |
| **Infrastructure as Code** | Terraform (`hashicorp/google ~> 7.0`) | GCS バケット、BigQuery **4データセット**（`raw_game_ops`, `raw_market`, `staging`, `analytics_marts`）、最小権限 SA（`dbt-runner` / `ai-agent-reader`）＆ GitHub WIF バインディングの宣言的構築 |
| **Data Lake & DWH** | Google Cloud Storage / BigQuery (`asia-northeast1`) | バージョニング＋ライフサイクル対応 Raw バケット、`$YYYYMMDD` 日次パーティション＆クラスタ化 DWH |
| **Ingestion & ELT** | Python (`ingest_jp_appstore_ranking.py`) / `dbt-bigquery` | Apple 日本 App Store セールスランキング（`genre=6014`）の `WRITE_TRUNCATE` 無 DML 冪等ロード、4層モデリング、**82項目**の品質テスト、日英メタデータ管理 |
| **Generative AI & Serving** | Cloud Run (Scale-to-Zero + Secret Manager) / Streamlit / Gemini (`google-genai`) + DeepSeek (`openai`) | 受控 ReAct 多段階エージェント（5ツール・100MB課金上限・45秒制御・Gemini→DeepSeek 断点降級）、Text-to-SQL、PII マスキング（`mask_pii_data()`） |
| **CI/CD, Testing & HITL** | GitHub Actions (3本のワークフロー) / `pytest` (20件) / `peter-evans/create-pull-request@v6` | PR 時の `dbt parse` ＋ AI SQL レビュー、`py_compile` ＋ 20件 `pytest` ＋ Terraform 検証、日次無鍵 WIF デュアルジョブ巡検＆ Append-Only HITL ナレッジベース PR |

---

## 2. システム全体アーキテクチャ / End-to-End System Architecture

```mermaid
flowchart LR
    subgraph IAC["1. IaC & 最小権限 IAM (Terraform / GitHub OIDC WIF)"]
        SA_DBT["SA: dbt-runner (RW 4 Datasets + GCS Read + GitHub WIF)"]
        SA_AI["SA: ai-agent-reader (RO analytics_marts Only + Cloud Run + Job 2)"]
    end

    subgraph INGEST["2. Raw 取り込み層 (asia-northeast1)"]
        BUCKET["GCS Raw Bucket (Versioning + UBLA + PAP + Soft Delete 7d)"]
        RSS["Apple JP App Store RSS (Top 20 Grossing genre=6014)"]
        INGEST_PY["scripts/ingest_jp_appstore_ranking.py ($YYYYMMDD WRITE_TRUNCATE)"]
    end

    subgraph BQ["3. BigQuery 4データセット & dbt ガバナンス層"]
        RAW_OPS["raw_game_ops (Internal Seeds)"]
        RAW_MKT["raw_market (jp_appstore_daily_ranking)"]
        STG["staging (5 Views: JST統一・重複排除・為替換算)"]
        INT["intermediate (Ephemeral CTE: int_user_daily_summary)"]
        MARTS["analytics_marts (fct_daily_kpi_summary / mart_ai_player_churn_context / fct_jp_appstore_daily_ranking)"]
        DQ["Data Quality Gate (82 dbt Tests: 80 Generic + 2 Singular SQL)"]
    end

    subgraph AI_RUNTIME["4. 受控 ReAct AI & Cloud Run 本番基盤"]
        SM["Secret Manager (GEMINI_API_KEY / DEEPSEEK_API_KEY)"]
        CR["Cloud Run: ai_demo/app.py (Scale-to-Zero + Bounded ReAct Agent)"]
        LLM_ROUTER["LLM Router (Gemini → DeepSeek Checkpoint Fallback + PII Masking)"]
    end

    subgraph AUTOMATION["5. CI/CD & 無鍵 WIF 日次自律巡検 (GitHub Actions)"]
        PR_CI["PR CI (dbt parse + AI SQL Review / py_compile + 20 pytest + Terraform Check)"]
        JOB1["Daily Job 1: dbt-runner (Market Ingest + dbt run & test)"]
        JOB2["Daily Job 2: ai-agent-reader (daily_report_agent.py + RSS Degrade)"]
        HITL["Artifact Reports + HITL KB PR (auto_insights_log.md via create-pull-request)"]
    end

    BUCKET -->|"dbt seed / Load"| RAW_OPS
    RSS --> INGEST_PY
    INGEST_PY -->|"No-DML Partition Load"| RAW_MKT
    SA_DBT -->|"dataEditor (4 Datasets) + jobUser"| BQ

    RAW_OPS --> STG
    RAW_MKT --> STG
    STG --> INT
    INT --> MARTS
    STG --> MARTS
    STG -.->|"Quality Gate"| DQ
    MARTS -.->|"Quality Gate"| DQ

    SA_AI -->|"dataViewer (analytics_marts Only) + readSessionUser"| MARTS
    SM -->|"--set-secrets"| CR
    MARTS -->|"100MB Cap / Read-Only SQL"| CR
    CR <-->|"5 Controlled Tools"| LLM_ROUTER

    PR_CI -.->|"Static & Diff Check"| BQ
    JOB1 -->|"needs + !cancelled()"| JOB2
    SA_DBT -.->|"OIDC / WIF"| JOB1
    SA_AI -.->|"OIDC / WIF"| JOB2
    MARTS -->|"Freshness Gate + Drill-Down"| JOB2
    JOB2 -->|"Append-Only Proposal"| HITL
```

---

## 3. リポジトリ構成 / Repository Structure

```text
liveops-agent/
├── AGENTS.md                                            # プロジェクト横断のデータガバナンス・セキュリティ規約
├── README.md                                            # 本ドキュメント（日英バイリンガル技術解説）
├── Dockerfile                                           # Cloud Run 向け Streamlit + AI Agent コンテナ定義
├── .dockerignore                                        # コンテナビルド時の機密・キャッシュ・ローカル成果物除外設定
├── .gitignore                                           # Terraform state / 鍵JSON / dbt target 除外設定
├── .agents/
│   ├── agents/
│   │   ├── coder.md                                     # 機能ブランチでの実装・テスト・検証用サブエージェント定義
│   │   └── reviewer.md                                  # 差分監査・ガバナンス検査・ローカルコミット用サブエージェント定義
│   └── rules/
│       └── auto-dev-workflow.md                         # 4段階マルチエージェント自動開発ワークフロールール
├── .github/
│   ├── scripts/
│   │   └── ai_sql_reviewer.py                           # AGENTS.md 準拠の PR SQL/YAML 自動審査スクリプト
│   └── workflows/
│       ├── dbt_ci_and_ai_review.yml                     # PR トリガー: dbt parse 静的検証 + AI SQL レビュー
│       ├── python_and_terraform_ci.yml                  # PR トリガー: py_compile + 20 pytest + Terraform 検証
│       └── daily_liveops_report.yml                     # 日次 09:00 JST: 無鍵 WIF デュアルジョブ巡検 + HITL KB PR
├── games/
│   ├── registry.yaml                                    # 非機密マルチゲーム登録台帳（リージョン・GitHub Environment 対応表）
│   └── chrono_quest/
│       └── README.md                                    # 初期テナント『Chrono Quest』専用設定・ナレッジベース配置用ディレクトリ
├── infra/
│   └── terraform/
│       ├── versions.tf                                  # Terraform (>=1.5) & Google Provider (~>7.0) 設定
│       ├── variables.tf                                 # 変数定義・バリデーション（project_id / github_repository）
│       ├── main.tf                                      # GCS バケット・BQ 4データセット・最小権限 IAM・GitHub WIF 構築
│       ├── outputs.tf                                   # バケット名・データセットID・SAメール・WIF プリンシパル出力
│       └── .terraform.lock.hcl                          # Provider 依存ロックファイル
├── scripts/
│   └── ingest_jp_appstore_ranking.py                    # Apple 日本 App Store Top 20 セールスランキングの日次無 DML 冪等取り込み
├── dbt_project/
│   ├── dbt_project.yml                                  # 階層別マテリアライズ設定 & Seed 明示的型定義
│   ├── profiles.yml.example                             # ローカル開発向け ADC / SA 権限借用テンプレート
│   ├── ci_profiles/
│   │   └── profiles.yml                                 # CI / GitHub Actions OIDC 向け環境変数プロファイル
│   ├── macros/
│   │   └── generate_schema_name.sql                     # +schema 指定時のデータセット名プレフィックス抑制マクロ
│   ├── seeds/
│   │   ├── raw_users.csv                                # ユーザーマスタ（テストアカウント・異常プラットフォーム含む）
│   │   ├── raw_events.csv                               # ゲーム内イベントログ（重複イベント含む）
│   │   ├── raw_payments.csv                             # 課金ログ（JPY/USD混在・負金額異常レコード含む）
│   │   └── raw_cs_tickets.csv                           # カスタマーサポート問い合わせログ
│   ├── models/
│   │   ├── staging/
│   │   │   ├── sources.yml                              # raw_market.jp_appstore_daily_ranking 外部ソース定義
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
│   │       ├── mart_ai_player_churn_context.sql         # AI/RAG 向け離脱予兆ワイドテーブル（Clustered・PII除外）
│   │       ├── fct_jp_appstore_daily_ranking.sql        # 市場競合日次ファクト（Partitioned & Clustered・冷間起動保護）
│   │       └── schema.yml                               # Marts 層日英バイリンガルメタデータ & テスト定義
│   └── tests/
│       ├── assert_positive_payment_amount.sql           # 課金額正値検証カスタムテスト（amount_jpy > 0）
│       └── assert_valid_appstore_rank_range.sql         # 外部ランキング順位範囲検証（1 <= rank <= 20）
├── ai_demo/
│   ├── app.py                                           # Streamlit UI（ReAct エージェント & 単発 Text-to-SQL 切替）
│   ├── react_liveops_agent.py                           # 受控 ReAct 多段階エージェント（5ツール・予算/時間上限・断点降級）
│   ├── text_to_sql_demo.py                              # Read-Only SQL 検証器・100MB 上限実行・Gemini/DeepSeek 連携・KB 読込
│   ├── daily_report_agent.py                            # 日次巡検エージェント（鮮度ゲート・深掘り SQL・HITL KB PR 提案）
│   ├── security_guardrails.py                           # PII 脱敏（mask_pii_data）・データ鮮度・24h BQ ジョブ異常監視
│   ├── requirements.txt                                 # AI デモ・Cloud Run 向け Python 依存パッケージ
│   └── knowledge_base/
│       ├── game_ops_benchmarks.md                       # 日本市場 KPI ベンチマーク（DAU / ARPPU / Stage Fail 閾値）
│       └── internal_docs/
│           ├── cs_vip_retention_sop.md                  # VIP・高離脱リスク CS 対応 SLA & 補償上限 SOP
│           ├── event_postmortem_limited_gacha.md        # 過去限定ガチャ復盤レポート（Day-4 長草期 -18% DAU 等）
│           ├── liveops_roadmap_next_month.md            # 来月運営ロードマップ・四半期 KPI 目標
│           └── auto_insights_log.md                     # HITL 自動提案専用・追記オンリーのナレッジログ
├── tests/
│   ├── conftest.py                                      # pytest 共通パス設定
│   ├── test_react_liveops_agent.py                      # ReAct エージェント安全護欄・予算・フォールバック単体テスト（12件）
│   └── test_ingest_jp_appstore_ranking.py               # App Store セールスランキング RSS 解析・冪等ロード単体テスト（8件）
├── reports/
│   └── daily_report_2026-12-01.md                       # 生成済み日次 LiveOps 巡検レポート例
└── docs/
    └── images/                                          # テスト実行証跡・リネージ・AI PR レビュー画像（4枚）
```

---

## 4. 4層データアーキテクチャと BigQuery コスト最適化 / Four-Layer Data Architecture & BigQuery Cost Optimization

### 4.1 データセットルーティングと責務分離 / Layered Modeling & Schema Routing

dbt のデフォルト挙動では `target.schema` と `+schema` が連結（例：`raw_game_ops_staging`）されてしまいます。本プロジェクトでは [generate_schema_name.sql](dbt_project/macros/generate_schema_name.sql) をオーバーライドし、Terraform（[main.tf](infra/terraform/main.tf)）が構築した **4 つの BigQuery データセット**（`raw_game_ops`, `raw_market`, `staging`, `analytics_marts`）へ厳密にルーティングしています。

| 層 / Layer | BigQuery Dataset | Materialization | 含まれるアセット / Models, Sources & Seeds | 主な責務 / Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **1a. Raw (Internal)** | `raw_game_ops` | `seed` (table) | `raw_users`, `raw_events`, `raw_payments`, `raw_cs_tickets` | 社内ゲームデータの忠実な取り込み（[dbt_project.yml](dbt_project/dbt_project.yml) で `+column_types` を明示指定） |
| **1b. Raw (External Market)** | `raw_market` | External ELT Table (`$YYYYMMDD` + `WRITE_TRUNCATE`) | `jp_appstore_daily_ranking`（[sources.yml](dbt_project/models/staging/sources.yml) で参照） | Apple 日本 App Store Top 20 セールスランキングを [ingest_jp_appstore_ranking.py](scripts/ingest_jp_appstore_ranking.py) により **無 DML で日次冪等ロード**（社内 PII と物理分離） |
| **2. Staging** | `staging` | `view` | `stg_users`, `stg_events`, `stg_payments`, `stg_cs_tickets`, `stg_jp_appstore_ranking` | 1:1 クレンジング（JST `Asia/Tokyo` 統一、テストユーザー除外、重複排除、為替換算、決定論的代理キー `ranking_record_id` 生成） |
| **3. Intermediate** | *(物理テーブルなし)* | `ephemeral` | `int_user_daily_summary` | `(user_id, activity_date_jst)` 粒度の業務中間集計（CTE 展開によりストレージ費用ゼロ） |
| **4. Marts** | `analytics_marts` | `table` | `fct_daily_kpi_summary`, `mart_ai_player_churn_context`, `fct_jp_appstore_daily_ranking` | BI ダッシュボード・競合ランキング時系列分析・生成 AI / ReAct エージェント向けの最終配信マート |

### 4.2 BigQuery クエリ・ストレージコスト最適化 / Cost & Performance Optimizations

- **明示的カラムプルーニング（`SELECT *` 禁止）**: [AGENTS.md](AGENTS.md) の規約により全モデル（Staging 層・Marts 層・AI ツール生成 SQL を含む）で必要列のみを明示指定し、列指向ストレージである BigQuery のスキャンバイト数を最小化しています。
- **Ephemeral 事前集計 & Fan-out 防止**: [int_user_daily_summary.sql](dbt_project/models/intermediate/int_user_daily_summary.sql) では、`WHERE EXISTS` による非テストユーザーの早期フィルタリングと、イベント・課金・CS の事前 `GROUP BY`（Early Aggregation）を実施した上で結合し、多対多結合によるメトリクス重複計上と計算コスト増大を防止しています。
- **物理パーティショニングとクラスタリング**:
  - [fct_daily_kpi_summary.sql](dbt_project/models/marts/fct_daily_kpi_summary.sql): `metric_date_jst`（日次 `DATE`）で **Partitioning** を設定し、期間指定 BI クエリのスキャン量を削減。
  - [mart_ai_player_churn_context.sql](dbt_project/models/marts/mart_ai_player_churn_context.sql): `['churn_risk_level', 'platform']` で **Clustering** を設定し、高リスクプレイヤー抽出やプラットフォーム別 RAG 検索を高速化。
  - [fct_jp_appstore_daily_ranking.sql](dbt_project/models/marts/fct_jp_appstore_daily_ranking.sql): `ranking_date_jst`（日次 `DATE`）で **Partitioning**、`['app_id', 'rank']` で **Clustering** を設定し、アプリ別順位推移と Top 5 変動スキャンを最適化。
- **無 DML `$YYYYMMDD` パーティションデコレータ冪等ロード**: [ingest_jp_appstore_ranking.py](scripts/ingest_jp_appstore_ranking.py) は `raw_market.jp_appstore_daily_ranking$YYYYMMDD` へ `WRITE_TRUNCATE` で直接書き込むため、`DELETE` / `MERGE` 等の高コストな DML なしで日次再実行の完全な冪等性を実現しています。
- **時系列ギャップ耐性と冷間起動保護 (`has_prev_day_baseline`)**: [fct_jp_appstore_daily_ranking.sql](dbt_project/models/marts/fct_jp_appstore_daily_ranking.sql) は単純な `LAG(rank)` ではなく `date_spine` との厳密な `(app_id, prev_ranking_date_jst)` `LEFT JOIN` を採用し、圏外からの新規ランクイン・返り咲き（`is_new_entry`）を正確に検出します。さらに履歴が 1 日分しかない初回運用日（`has_prev_day_baseline = false`）では `is_new_entry` と `is_top5_mover` を強制的に `FALSE` とし、Day-1 の誤警報を防止します。
- **東京リージョン統一 & GCS ライフサイクル管理**: GCS バケットと BigQuery 4データセットを同一リージョン（`asia-northeast1`）に配置してリージョン間転送コストをゼロ化。さらに GCS の旧バージョンオブジェクトは「新しいバージョンが 3 世代以上存在し、かつ 30 日経過後」に自動削除し、未完了マルチパートアップロードも 7 日で自動中断します。

---

## 5. データ品質ゲートと自動テスト / Automated Data Quality Gate & Unit Tests

**[JA]**  
本基盤では、本番マートへ汚染データを流さないために **計 82 件の dbt テスト**（汎用スキーマ / ソーステスト 80 件：`raw_market` ソース 5 件 + Staging 42 件 + Marts 33 件、およびカスタムビジネスルール SQL テスト 2 件）を品質ゲートとして実装しています。加えて、Python 製の外部市場データ取り込みスクリプトおよび受控 ReAct エージェントの動作を保証するため、**20 件のオフライン `pytest` 単体テスト**を完備しています。

**[EN]**  
To prevent corrupted records from propagating into BI and AI marts, the pipeline enforces **82 automated dbt tests** (80 generic schema/source tests: 5 on `raw_market` source + 42 in staging + 33 in marts, plus 2 singular business-rule SQL tests). In addition, **20 offline `pytest` unit tests** validate the idempotent App Store ingestion script and the bounded ReAct agent guardrails without touching live BigQuery or LLM APIs.

| 品質チェック項目 / Quality Check | 実装場所 / Implementation | 検証内容と結果 / Target & Behavior |
| :--- | :--- | :--- |
| **テストアカウント除外** | [stg_users.sql](dbt_project/models/staging/stg_users.sql) | `is_test_account = true`（`U004`）を除外し、Intermediate 層でも `EXISTS` で紐づくイベント（`E1006`）を排除 |
| **重複テレメトリ排除** | [stg_events.sql](dbt_project/models/staging/stg_events.sql) | `QUALIFY ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY event_timestamp_utc) = 1` により重複 `E1003` を 1 件へ集約 |
| **主キー一意性・非NULL検証** | [staging/schema.yml](dbt_project/models/staging/schema.yml), [marts/schema.yml](dbt_project/models/marts/schema.yml) | 全モデルの主キー（`ranking_record_id` を含む 8 主キー）に `unique` + `not_null` を適用 |
| **Enum 許可値ゲート** | [staging/schema.yml](dbt_project/models/staging/schema.yml), [marts/schema.yml](dbt_project/models/marts/schema.yml) | `platform`, `event_type`, `currency`, `ticket_category`, `ticket_status`, `churn_risk_level` の 6 カラムに `accepted_values` を強制（`U005` の `Switch` 等を遮断） |
| **決済金額正値カスタムテスト** | [assert_positive_payment_amount.sql](dbt_project/tests/assert_positive_payment_amount.sql) | `stg_payments.amount_jpy <= 0` を検証し、`P5004`（`-1200 JPY`）等の異常課金を検知・遮断 |
| **外部市場ソース＆順位範囲検証** | [sources.yml](dbt_project/models/staging/sources.yml), [assert_valid_appstore_rank_range.sql](dbt_project/tests/assert_valid_appstore_rank_range.sql) | `raw_market` 必須列の `not_null`、`ranking_record_id` の一意性、および `fct_jp_appstore_daily_ranking.rank` の `[1, 20]` 範囲を強制検証 |
| **ReAct 安全護欄＆冪等取り込み単体テスト（20件）** | [test_react_liveops_agent.py](tests/test_react_liveops_agent.py) (12件), [test_ingest_jp_appstore_ranking.py](tests/test_ingest_jp_appstore_ranking.py) (8件) | `SecurityViolationError` 即時遮断、100MB 上限＆10MB 下限、3クエリ・2回リトライ・35秒上限、Gemini→DeepSeek 断点降級、PII マスク、`$YYYYMMDD` `WRITE_TRUNCATE` 設定をオフライン検証 |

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

| プリンシパル / Principal | GCS 権限 | `raw_game_ops` | `raw_market` | `staging` | `analytics_marts` | プロジェクト / SA 権限 (Project & SA Roles) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`dbt-runner`** | `roles/storage.objectViewer` | `bigquery.dataEditor` | `bigquery.dataEditor` | `bigquery.dataEditor` | `bigquery.dataEditor` | `roles/bigquery.jobUser` + `roles/iam.workloadIdentityUser` *(GitHub OIDC WIF)* |
| **`ai-agent-reader`** | **なし (Denied)** | **なし (Denied)** | **なし (Denied)** | **なし (Denied)** | `roles/bigquery.dataViewer` | `roles/bigquery.jobUser`, `roles/bigquery.readSessionUser` |

- **インフラ層での厳格隔離**: [main.tf](infra/terraform/main.tf) では、`ai-agent-reader` に対して `analytics_marts` のみの `dataViewer` を付与し、社内生データ（`raw_game_ops`）、外部生データ（`raw_market`）、中間ビュー（`staging`）および GCS バケットへのアクセス権を完全に遮断しています。また静的 JSON 鍵は一切発行せず、ADC / Cloud Run 実行時 SA / GitHub OIDC WIF（`roles/iam.workloadIdentityUser`）のみを使用します。
- **モデル層での PII 排除**: [mart_ai_player_churn_context.sql](dbt_project/models/marts/mart_ai_player_churn_context.sql) は `stg_users` から `user_id`、`platform`、`country`、`created_at_jst` のみを抽出し、`username` やメールアドレス・決済カード情報などの PII を一切含めません。

### 6.2 RAG / Text-to-SQL 向け設計と日英バイリンガルメタデータ / Metadata-Driven RAG & Text-to-SQL

- **構造化コンテキスト要約 (`ai_context_summary`)**: 累計 LTV（`lifetime_value_jpy`）、直近のステージ失敗情報（`last_failed_stage_id`）、未解決 CS チケットのカテゴリ・本文（`latest_open_ticket_message`）を `CONCAT` と `COALESCE` で非 NULL の自然言語サマリーへ結合し、RAG や LLM プロンプトへの直接注入を可能にしています。
- **決定論的離脱リスク分類 (`churn_risk_level`)**:
  - `High`: 未解決チケットあり（`open_ticket_count > 0`）**かつ**（ステージ失敗あり **または** 未解決チケット種別が `bug_report`）
  - `Medium`: 未解決チケットあり **または** ステージ失敗あり（`High` 以外）
  - `Low`: 上記以外
- **日英バイリンガル・データカタログ & 社内知識ベース**: [marts/schema.yml](dbt_project/models/marts/schema.yml) にて全 3 マートテーブル（`fct_daily_kpi_summary`、`mart_ai_player_churn_context`、`fct_jp_appstore_daily_ranking`）および全カラムへ `[JA]` / `[EN]` 双方の算出定義を記述しています。さらに [game_ops_benchmarks.md](ai_demo/knowledge_base/game_ops_benchmarks.md) および `internal_docs/*.md`（[VIP対応SOP](ai_demo/knowledge_base/internal_docs/cs_vip_retention_sop.md)、[過去限定ガチャ復盤](ai_demo/knowledge_base/internal_docs/event_postmortem_limited_gacha.md)、[来月ロードマップ](ai_demo/knowledge_base/internal_docs/liveops_roadmap_next_month.md)、[HITL自動知見ログ](ai_demo/knowledge_base/internal_docs/auto_insights_log.md)）を統合して根拠ある運営提言を生成します。

### 6.3 受控 ReAct 多段階エージェントと安全護欄 / Bounded ReAct Agent & Guardrails

**[JA]**  
[react_liveops_agent.py](ai_demo/react_liveops_agent.py)（[app.py](ai_demo/app.py) のデフォルト実行モード）は、無制限な自律ループによる暴走・情報漏洩・課金爆発を防ぐため、手動ツールオーケストレーションによる**厳格な受控 ReAct ループ**を実装しています。

**[EN]**  
[react_liveops_agent.py](ai_demo/react_liveops_agent.py) (default mode in [app.py](ai_demo/app.py)) implements a **bounded manual ReAct orchestration loop** with hard security, budget, retry, and wall-clock circuit breakers to guarantee safe enterprise operation:

1. **5つの受控ツール (`TOOL_DEFINITIONS`) / 5 Controlled Tools**:
   - `get_dbt_schema`: `analytics_marts` の日英バイリンガル [schema.yml](dbt_project/models/marts/schema.yml) を取得。
   - `execute_readonly_bigquery`: [validate_read_only_sql()](ai_demo/text_to_sql_demo.py) で単一ステートメントの `SELECT` / `WITH`（`analytics_marts` 限定・`SELECT *` 禁止・`INFORMATION_SCHEMA` 禁止）を検証した上で実行。
   - `search_internal_knowledge`: 社内ベンチマーク・SOP・復盤・ロードマップ・HITL ログをキーワードスコア検索。
   - `get_jp_appstore_ranking`: 日本 App Store セールスランキング（Top 20, `genre=6014`, 1時間 TTL インメモリキャッシュ）を取得。
   - `check_platform_health`: [security_guardrails.py](ai_demo/security_guardrails.py) の `check_data_freshness()`（`fct_daily_kpi_summary` の鮮度・DAU 急落検知）および `check_bigquery_anomalies()`（24時間 `JOBS_BY_PROJECT` / 403 時は `JOBS_BY_USER` へフォールバック監視）を実行。
2. **`SecurityViolationError` 即時ハード遮断（LLM へ再注入しない） / Hard Halt without LLM Re-Entry**:
   - `DROP`、他データセット（`raw_game_ops` 等）参照、クロスプロジェクト参照、または `SELECT *` が生成された瞬間、即座に `SecurityViolationError` を送出してループを強制停止します。**違反エラーを LLM へ返してプロンプト回避・再試行させることはありません。**
3. **厳格な予算・回数・時間の上限制御 / Cost, Query, Retry & Wall-Clock Bounds**:
   - **100 MB 累計課金上限（10 MB 未満で新規クエリ拒否）**: リクエスト単位の `AgentBudget` が各クエリの `total_bytes_billed` を減算し、`QueryJobConfig(maximum_bytes_billed=remaining_bytes)` を動的設定。残余予算が **10 MB 未満**（BigQuery 最小課金単位）になると SQL 実行を拒否します。
   - **最大 3 回 SQL 実行 & 最大 2 回 SQL エラー自己修復**: 1 リクエストあたり SQL 実行は最大 **3 回**（`MAX_SQL_QUERIES_PER_REQUEST = 3`）、BigQuery 構文・列名エラー発生時の LLM フィードバック自己修復は最大 **2 回**（`MAX_SQL_ERROR_RETRIES = 2`）に制限（3 回目で打ち切り）。
   - **最大 5 ステップ & 45 秒総実行上限（35 秒で新規ツール停止）**: ループ上限 5 ステップ、LLM 1 ステップ 20 秒タイムアウト（`LLM_TIMEOUT_SECONDS = 20.0`）、総経過時間 **45 秒**（`TOTAL_REQUEST_TIMEOUT_SECONDS = 45.0`）を設定し、**35 秒**（`TOOL_STOP_ELAPSED_SECONDS = 35.0`）到達後は新規ツール呼び出しを打ち切って `allow_tools=False` で最終回答を強制合成します。
4. **Gemini → DeepSeek 断点無損フォールバック & PII 脱敏 / Mid-Loop Checkpoint Fallback & PII Masking**:
   - プロバイダ非依存の `CanonicalToolTurn` 履歴を保持しているため、Gemini API（`google-genai`, デフォルト `gemini-3.8-flash`）が `503` / `429` / `504` / タイムアウトを起こしても、取得済み BigQuery 結果・SQL を破棄せず同一箇所から **DeepSeek（`deepseek-chat`）がシームレスに引き継ぎます**。
   - BigQuery 結果や知識ベース文脈を LLM へ送信する直前に `mask_pii_data()` を必ず通過させ、メールアドレス（`[MASKED_EMAIL]`）・IPv4（`[MASKED_IP]`）・電話番号（`[MASKED_PHONE]`）を自動マスクします。

---

## 7. CI/CD 自動化・無鍵 WIF 日次巡検と HITL ナレッジ進化 / Automated CI/CD, Keyless WIF Daily Inspection & HITL Knowledge Evolution

### 7.1 Pull Request 品質・ガバナンス CI / PR Static Checks & AI SQL Review

1. **[.github/workflows/dbt_ci_and_ai_review.yml](.github/workflows/dbt_ci_and_ai_review.yml)**（`dbt_project/**` または `AGENTS.md` 変更時の PR で起動）:
   - **`dbt-validation`**: GCP 認証情報・課金ゼロの環境で `dbt parse` を実行し、SQL / Jinja 構文・スキーママクロ・DAG 依存関係・YAML テスト定義を検証。
   - **`gemini-sql-review`（AI SQL Governance Review）**: PR の `.sql` / `.yml` Diff を抽出し、[.github/scripts/ai_sql_reviewer.py](.github/scripts/ai_sql_reviewer.py)（DeepSeek / OpenAI SDK バックエンド）で [AGENTS.md](AGENTS.md) 準拠チェックを実行し、`gh pr comment` でレビュー結果を自動投稿。
2. **[.github/workflows/python_and_terraform_ci.yml](.github/workflows/python_and_terraform_ci.yml)**（`ai_demo/**`, `scripts/**`, `tests/**`, `infra/terraform/**` 変更時の PR および手動実行で起動）:
   - **`python-unit-tests`**: `python -m py_compile ai_demo/*.py scripts/*.py tests/*.py` による構文コンパイル検査 ＋ **`pytest -v tests/`**（20 項目のオフライン単体テスト）を実行。
   - **`terraform-static-check`**: `terraform fmt -check -diff`、`terraform init -backend=false`、`terraform validate` を実行。

#### AI による PR SQL ガバナンス自動レビュー結果 / Automated PR Review Preview
![Gemini AI SQL Review PR comment preview](docs/images/ai_pr_review.png)

### 7.2 無鍵 OIDC/WIF デュアルジョブ日次巡検と HITL ナレッジベース自動 PR / Keyless WIF Dual-Job Daily Inspection & HITL Knowledge Base PR

**[JA]**  
[.github/workflows/daily_liveops_report.yml](.github/workflows/daily_liveops_report.yml) は毎日 **09:00 JST**（`cron: '0 0 * * *'`）および `workflow_dispatch` で起動し、**静的 JSON 鍵を一切使わない GitHub OIDC / WIF 認証（`google-github-actions/auth@v2`）** と **デュアルジョブ最小権限分離** により自律的な日次市場取得・運営巡検・知識ベース更新提案を実行します。

**[EN]**  
[.github/workflows/daily_liveops_report.yml](.github/workflows/daily_liveops_report.yml) runs daily at **09:00 JST** (`cron: '0 0 * * *'`) or on-demand via `workflow_dispatch`, implementing **keyless OIDC/WIF dual-job fault isolation** and **Human-in-the-Loop (HITL) Knowledge Base evolution**:

- **Job 1 (`ingest-and-transform-market`) — 書き込み権限 `dbt-runner` (`GCP_WRITER_SERVICE_ACCOUNT`)**:
  - `scripts/ingest_jp_appstore_ranking.py` で日本 App Store Top 20 セールスランキングを `raw_market.jp_appstore_daily_ranking$YYYYMMDD` へ冪等ロード。
  - [dbt_project/ci_profiles/profiles.yml](dbt_project/ci_profiles/profiles.yml) を用いて `dbt run --select +fct_jp_appstore_daily_ranking` および `dbt test --select fct_jp_appstore_daily_ranking` を実行。
- **Job 2 (`daily-liveops-report`) — 絶対只読 `ai-agent-reader` (`GCP_SERVICE_ACCOUNT`)**:
  - `needs: ingest-and-transform-market` かつ **`if: ${{ !cancelled() }}`** を設定。万一 Job 1 が失敗・タイムアウトしても巡検ジョブは停止せず、`MARKET_INGEST_STATUS` を検知してリアルタイム Apple RSS へ自動降格（履歴差分比較を安全にスキップ）した上で日次レポートを完走させます。
  - [daily_report_agent.py](ai_demo/daily_report_agent.py) が **鮮度ゲート（`CRITICAL` 時は LLM 分析を自動遮断してハルシネーション防止）** → Step A（KPI・High リスク CS・市場ランキング取得）→ Step B（異常要因の自律深掘り SQL）→ Step C（日本語日報 `reports/daily_report_YYYY-MM-DD.md` 生成＆ 30 日保持 Artifact アーカイブ）→ Step D（**HITL ナレッジ提案**）を実行。
- **Append-Only HITL ナレッジベース自動 PR（`peter-evans/create-pull-request@v6`）**:
  - Step D では `confidence >= 0.80`、サンプル数／市場ベースライン存在ゲート、PII マスキングを通過した再現性の高い洞察のみを抽出し、**コア SOP を一切改変せず** [auto_insights_log.md](ai_demo/knowledge_base/internal_docs/auto_insights_log.md) 末尾への追記提案（`chore/kb-auto-insights` → `main` の Pull Request）を自動起票し、人間の承認後に知識ベースへ反映します。

---

## 8. ローカル再現・テストとセキュアな Cloud Run デプロイ / Local Reproduction, Testing & Secure Cloud Run Deployment

### 前提条件 / Prerequisites

- Terraform `>= 1.5.0`
- Google Cloud CLI (`gcloud`) および有効な GCP プロジェクト（ADC 認証利用、コード内への認証情報ハードコード禁止）
- Python `3.11+`、`dbt-bigquery`、`pytest` および [ai_demo/requirements.txt](ai_demo/requirements.txt)

### Step 1: GCP インフラ構築 (Terraform + GitHub WIF 設定)

```bash
# 1. ADC ログイン / Authenticate via Application Default Credentials
gcloud auth application-default login

# 2. 環境変数で対象 Project ID と（任意）GitHub リポジトリを指定
export TF_VAR_project_id="<YOUR_GCP_PROJECT_ID>"
# GitHub Actions WIF バインディング（dbt-runner への roles/iam.workloadIdentityUser 付与）を有効化する場合:
export TF_VAR_github_repository="<YOUR_OWNER>/<YOUR_REPO>"

# 3. 初期化・プラン確認・適用 / Initialize, preview, and apply infrastructure
terraform -chdir=infra/terraform init
terraform -chdir=infra/terraform plan
terraform -chdir=infra/terraform apply
```

> **Note (PowerShell)**: `$env:TF_VAR_project_id = "<YOUR_GCP_PROJECT_ID>"` および `$env:TF_VAR_github_repository = "<YOUR_OWNER>/<YOUR_REPO>"` を使用してください（`wif_pool_id` のデフォルト値は `github-pool` です）。

### Step 2: dbt プロファイル設定とオフライン構文検証 (`dbt parse`)

```bash
# 1. テンプレートからローカルプロファイルを作成（または CI 用の dbt_project/ci_profiles を直接参照）
cp dbt_project/profiles.yml.example dbt_project/profiles.yml

# 2. 環境変数を設定してオフライン構文・DAG 検証を実行
export GCP_PROJECT_ID="<YOUR_GCP_PROJECT_ID>"
dbt parse --project-dir dbt_project --profiles-dir dbt_project
```

### Step 3: ELT パイプライン・品質テスト・オフライン単体テスト (`dbt` & `pytest`)

```bash
# 1. Python 依存インストールとオフライン単体テスト（20件）＆構文チェックを実行
pip install -r ai_demo/requirements.txt pytest
python -m py_compile ai_demo/*.py scripts/*.py tests/*.py
pytest -v tests/

# 2. (任意) 外部 App Store ランキングを手動で日次冪等ロード
python scripts/ingest_jp_appstore_ranking.py

# 3. Raw Seed データを BigQuery (raw_game_ops) へロード
dbt seed --project-dir dbt_project --profiles-dir dbt_project

# 4. Staging (view) および Marts (table) を構築
dbt run --project-dir dbt_project --profiles-dir dbt_project

# 5. データ品質ゲート（82件）を実行（サンプルデータの異常値 Switch と -1200 JPY が検知されます）
dbt test --project-dir dbt_project --profiles-dir dbt_project

# 6. データカタログ・リネージドキュメントを生成してローカルプレビュー
dbt docs generate --project-dir dbt_project --profiles-dir dbt_project
dbt docs serve --project-dir dbt_project --profiles-dir dbt_project
```

### Step 4: Cloud Run セキュアデプロイ（Secret Manager + Scale-to-Zero） / Secure Cloud Run Deployment

**[JA]**  
[ai_demo/app.py](ai_demo/app.py)（受控 ReAct エージェント ＋ 単発 Text-to-SQL ＋ 100 MB 課金上限）は、ルート直下の [Dockerfile](Dockerfile) および [.dockerignore](.dockerignore) を用いて Google Cloud Run へデプロイできます。  
API キーは `--set-env-vars` の平文ではなく **Secret Manager（`--set-secrets`）** 経由で安全に注入し、実行時サービスアカウントには最小権限の `ai-agent-reader`（`analytics_marts` のみ読み取り可能・静的鍵 JSON 不使用）、`--min-instances 0` によりアイドル時のコストをゼロに抑えます。

**[EN]**  
The Streamlit AI Analytics Demo ([ai_demo/app.py](ai_demo/app.py)) deploys directly to Cloud Run via the root [Dockerfile](Dockerfile) and [.dockerignore](.dockerignore). API keys are mounted securely via **Secret Manager (`--set-secrets`)** rather than plaintext env vars, runtime identity is locked to the least-privilege `ai-agent-reader` Service Account (`analytics_marts` read-only), and `--min-instances 0` ensures scale-to-zero cost efficiency.

> **First-Time `--source .` Cloud Build Permission Tip**: 初回 `gcloud run deploy --source .` 実行時は、デフォルトの Compute Engine サービスアカウント（`<YOUR_PROJECT_NUMBER>-compute@developer.gserviceaccount.com`）に **`roles/cloudbuild.builds.builder`** および **`roles/serviceusage.serviceUsageConsumer`** が付与されている必要があります（必要に応じて事前付与してください）。

```bash
# 1. Cloud Run / Cloud Build / Artifact Registry / Secret Manager API を有効化
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  --project="<YOUR_GCP_PROJECT_ID>"

# 2. (初回のみ) --source . ビルド用にデフォルト Compute Engine SA へ権限付与
gcloud projects add-iam-policy-binding "<YOUR_GCP_PROJECT_ID>" \
  --member="serviceAccount:<YOUR_PROJECT_NUMBER>-compute@developer.gserviceaccount.com" \
  --role="roles/cloudbuild.builds.builder"

gcloud projects add-iam-policy-binding "<YOUR_GCP_PROJECT_ID>" \
  --member="serviceAccount:<YOUR_PROJECT_NUMBER>-compute@developer.gserviceaccount.com" \
  --role="roles/serviceusage.serviceUsageConsumer"

# 3. Secret Manager に LLM API キーを登録（標準入力または環境変数経由で登録し平文履歴を残さない）
printf "%s" "<YOUR_GEMINI_API_KEY>" | gcloud secrets create gemini-api-key \
  --data-file=- --replication-policy="automatic" --project="<YOUR_GCP_PROJECT_ID>"

printf "%s" "<YOUR_DEEPSEEK_API_KEY>" | gcloud secrets create deepseek-api-key \
  --data-file=- --replication-policy="automatic" --project="<YOUR_GCP_PROJECT_ID>"

# 4. ai-agent-reader に Secret 読み取り権限（roles/secretmanager.secretAccessor）を付与
for SECRET_NAME in gemini-api-key deepseek-api-key; do
  gcloud secrets add-iam-policy-binding "$SECRET_NAME" \
    --member="serviceAccount:ai-agent-reader@<YOUR_GCP_PROJECT_ID>.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor" \
    --project="<YOUR_GCP_PROJECT_ID>"
done

# 5. ソースからコンテナビルド＆Cloud Run デプロイ（Secret Manager + 最小権限 SA + Scale-to-Zero）
gcloud run deploy chrono-quest-ai-demo \
  --source . \
  --region asia-northeast1 \
  --project "<YOUR_GCP_PROJECT_ID>" \
  --service-account "ai-agent-reader@<YOUR_GCP_PROJECT_ID>.iam.gserviceaccount.com" \
  --min-instances 0 \
  --allow-unauthenticated \
  --set-env-vars "GCP_PROJECT_ID=<YOUR_GCP_PROJECT_ID>,LLM_PROVIDER=gemini" \
  --set-secrets "GEMINI_API_KEY=gemini-api-key:latest,DEEPSEEK_API_KEY=deepseek-api-key:latest"
```

---

## License & Governance

本リポジトリ内のすべてのコードおよび生成アセットは [AGENTS.md](AGENTS.md) に定義されたデータガバナンス・セキュリティ・プライバシー規約に準拠しています。
