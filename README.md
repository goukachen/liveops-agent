# LiveOps Agent — Multi-Game Cloud-Native ELT & AI Data Governance Platform

**マルチゲーム対応 LiveOps Agent 向け GCP クラウドネイティブ ELT・受控 ReAct AI エージェント・データガバナンス基盤**  
**Multi-Game LiveOps Agent Platform: Cloud-Native ELT, Bounded ReAct AI Agent, BigQuery ML & Data Governance on Google Cloud**

[![Terraform](https://img.shields.io/badge/IaC-Terraform_Modular_Stack-7B42BC?logo=terraform)](infra/terraform/modules/game_project/)
[![Google Cloud](https://img.shields.io/badge/Cloud-GCP_%7C_BigQuery_%7C_BQML_%7C_GCS_%7C_Cloud_Run-4285F4?logo=googlecloud)](infra/terraform/games/chrono_quest/)
[![dbt-bigquery](https://img.shields.io/badge/ELT-dbt--bigquery_%28dev%2Fci%2Fprod%29-FF694B?logo=dbt)](dbt_project/dbt_project.yml)
[![Tooling](https://img.shields.io/badge/Tooling-uv_%2B_pre--commit_%2B_Compose-261230)](pyproject.toml)
[![AI Agent](https://img.shields.io/badge/AI_Agent-Bounded_ReAct_%28Multi--Provider_%7C_BYOK%29-00A67E)](ai_demo/react_liveops_agent.py)
[![MCP Server](https://img.shields.io/badge/MCP-6_Tools_%2B_3_Resources_%28stdio%2FHTTP%29-4A154B)](mcp_server/)
[![Tests](https://img.shields.io/badge/Tests-206_dbt_%2B_637_pytest_%2B_31_AI_Eval-2EA44F)](tests/)
[![CI/CD](https://img.shields.io/badge/CI%2FCD-6_GitHub_Actions_Workflows_%2B_Slim_CI-2088FF?logo=githubactions)](.github/workflows/ci_dbt_slim.yml)

### 30 秒でわかる概要 / At a Glance

- **作ったもの / What**: マルチゲーム運営（LiveOps）向けの GCP 一貫データ＆AI 基盤（Terraform / BigQuery / BigQuery ML / dbt / Cloud Run）と、受控 ReAct AI エージェント・読み取り専用 MCP サーバー（`6 Tools + 3 Resources`）。
- **作った理由 / Why**: モバイルゲーム運営における「KPI 定義の揺れ」「異常検知の遅れ」「汎用 AI の迎合・数値捏造（Confirmation Bias）」「複数ゲーム間のデータ・コスト混線」を構造的に防ぐため。
- **自分の担当範囲 / My Role**: Terraform IaC、4 層 dbt 数倉＆セマンティック指標層、BigQuery ML、MCP Server、受控 ReAct UI（Google OIDC RBAC / BYOC / BYOK）、6 本の GitHub Actions CI/CD ＆ AI Eval ゲートまでを個人でエンドツーエンド設計・実装。
- **データ・運用形態の明示 / Scope & Data Disclaimer**: 本リポジトリは **個人開発ポートフォリオ / Personal Portfolio Project** です。ゲーム内のログ・課金・CS データは [`scripts/generate_synthetic_game_data.py`](scripts/generate_synthetic_game_data.py) で生成した**合成データ（Synthetic Data）**であり、日本 App Store セールスランキング Top 20 のみ公開 Apple RSS から日次取得しています（実在する商用ゲーム会社の顧客本番環境ではありません）。

> 📖 **クイックナビゲーション / Quick Navigation**  
> - **💼 ビジネス価値・ゲーム運営活用ガイド（日本語・非エンジニア向け）**: [`docs/business_overview_ja.md`](docs/business_overview_ja.md)  
> - **💼 业务价值与游戏运营使用指南（中文・面向制作人/运营/策划/CS）**: [`docs/business_overview_zh.md`](docs/business_overview_zh.md)  
> - **🇨🇳 平台通俗详尽说明（中文・5 分钟上手 + 全景架构 + FAQ）**: [`docs/platform_guide.md`](docs/platform_guide.md)  
> - **☁️ Cloud Run 生产托管・BYOK・配额与告警手册**: [`docs/cloud_run_deployment.md`](docs/cloud_run_deployment.md)  
> - **🎮 新游戏零代码接入指南（Terraform 路线 A / 弹窗 BYOC 路线 B）**: [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md)  
> - **📝 跨会话工程交接记录**: [`handover.md`](handover.md)

---

## 1. プロジェクト概要 / Project Overview

**[JA]**  
本リポジトリ（`liveops-agent`）は、v1 の単一ゲーム向け基盤 `chrono-quest-data-platform` から進化した、**マルチゲーム運営（LiveOps）向けクラウドネイティブ ELT・BigQuery ML・セマンティックレイヤー・MCP（Model Context Protocol）・生成AI データガバナンス基盤**です。日本リージョン（`asia-northeast1`）向けに**ゲーム単位の独立 GCP プロジェクト分離（Per-Game GCP Project Isolation）**アーキテクチャを採用し、独立 GCP プロジェクト構成の検証用マルチテナント（合成データ） **『Chrono Quest』**（`chrono_quest`）および第2の検証用独立 GCP プロジェクトテナント **『Aether Chronicle』**（`aether_chronicle`、`enabled: true`、[`games/registry.yaml`](games/registry.yaml) 登録済み・実行時 `TENANT_PROJECT_OVERRIDES` によるクロスプロジェクト切替対応）をゼロコード変更で収容しています。  
各ゲームの社内テレメトリログ・課金トランザクション・カスタマーサポート（CS）問い合わせデータに加え、**Apple 日本 App Store ゲームセールスランキング（Top 20・日次冪等 ELT）**、**BigQuery ML（離脱予測 `BOOSTED_TREE_CLASSIFIER` + KPI 異常検知・予測 `ARIMA_PLUS`）**、および **dbt Semantic Layer（`metricflow_time_spine` + 3 セマンティックモデル + 8 統制 KPI 指標）**を統合し、**BI可視化**、**独立した読み取り専用 MCP サーバー（[`mcp_server/`](mcp_server/)：6 Tools + 3 Resources、`stdio` / `streamable-http`）**、および**受控 ReAct AI エージェント（`TOOL_BACKEND=local|mcp` 切替・バックグラウンド非同期実行・Google OIDC ログイン＆RBAC・`APP_EDITION=auto|user|developer` 二重ビュー・反迎合ガードレール・`@st.dialog` セルフサービス BYOC / 可選 BQML / KB-only・多プロバイダ OpenAI 互換＋メモリ限定 BYOK・反 SSRF 通信保護・日次クォータ／予算遮断・マルチモーダル添付解析・永続セッション＆蒸留メモリ・Text-to-SQL・自律日次巡検）**へ安全かつ低コストに供給します。  
また、`uv`（[`pyproject.toml`](pyproject.toml) + [`uv.lock`](uv.lock)）と [`pre-commit`](.pre-commit-config.yaml) による開発・静的検証の統一、[`docker-compose.yml`](docker-compose.yml)（`agent-ui` + `--profile mcp` + `--profile dbt`）および [`.mcp.json.example`](.mcp.json.example) によるローカル＆MCP クライアント再現、[`infra/terraform/modules/game_project/`](infra/terraform/modules/game_project/) モジュール化と遠端 GCS TFState、`dev` / `ci` / `prod` 環境分離＋**dbt Slim CI (`state:modified+ --defer`)＋自動クリーンアップ＋LLM SQL 治理レビュー＋AI Eval オフライン（31件）/ライブ品質ゲート（[`evals/`](evals/)）＋新ゲーム導入 Runbook（[`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md)）＋通俗中文ガイド（[`docs/platform_guide.md`](docs/platform_guide.md)）**までを一貫してコード化しています。

**[EN]**  
This repository (`liveops-agent`) implements an end-to-end, **multi-game LiveOps cloud-native ELT, BigQuery ML, dbt Semantic Layer, controlled MCP Server, and AI data governance platform**, evolved from the v1 single-game codebase (`chrono-quest-data-platform`). Architected for the Japan region (`asia-northeast1`) with **per-game GCP project isolation**, it hosts two reference multi-tenant game projects (synthetic datasets) — **Chrono Quest** (`chrono_quest`) and **Aether Chronicle** (`aether_chronicle`, `enabled: true` in [`games/registry.yaml`](games/registry.yaml), routed seamlessly at runtime via `TENANT_PROJECT_OVERRIDES`) — with zero application-code changes. It unifies internal gameplay telemetry, multi-currency payment logs, and customer support tickets with **daily idempotent Apple Japan App Store Top 20 Grossing Games ELT**, **BigQuery ML churn scoring & ARIMA_PLUS forecasting**, and a **governed dbt Semantic Layer** (`metricflow_time_spine`, 3 semantic models, 8 canonical KPI metrics) into BigQuery datasets serving **BI dashboards**, a **standalone read-only MCP Server** ([`mcp_server/`](mcp_server/): 6 controlled tools + 3 non-sensitive resources over `stdio` / `streamable-http`), **tenant-aware multimodal Bounded ReAct AI workspaces** (`TOOL_BACKEND=local|mcp`, background async Copilot execution, Google OIDC RBAC, `APP_EDITION=auto|user|developer` dual views, anti-sycophancy guardrails, modal self-service BYOC / optional BQML toggle / KB-only onboarding, multi-provider OpenAI-compatible + in-memory BYOK with SSRF-hardened `httpx` transport, daily per-user query & platform LLM budget circuit breakers, 7-day cost leaderboard), and **autonomous daily LiveOps inspection**.  
Reproducible Python tooling with `uv` ([`pyproject.toml`](pyproject.toml) + [`uv.lock`](uv.lock)) and [`pre-commit`](.pre-commit-config.yaml), containerized local & MCP workflows via [`docker-compose.yml`](docker-compose.yml) (`agent-ui`, `--profile mcp`, `--profile dbt`) and [`.mcp.json.example`](.mcp.json.example), modular Terraform (`infra/terraform/modules/game_project/` + remote GCS backend), strict `dev` / `ci` / `prod` BigQuery isolation with **dbt Slim CI (`state:modified+ --defer`) + automated PR dataset cleanup**, **31 golden AI Eval cases** (`--mode offline` CI gate, `--tier {full,smoke}` with 15 core smoke cases and 2 `anti_sycophancy` red-team cases, deterministic Numeric Grounding Scorer & `--mode live` manual regression), **637 offline `pytest` tests**, **6 GitHub Actions workflows**, the zero-code onboarding Runbook ([`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md)), and the beginner-friendly Chinese platform guide ([`docs/platform_guide.md`](docs/platform_guide.md)) enforce every rule in [`AGENTS.md`](AGENTS.md) as code.

### 技術スタック / Tech Stack

| 領域 / Domain | 採用技術 / Technology | 主な役割 / Role in This Platform |
| :--- | :--- | :--- |
| **Infrastructure as Code** | Terraform (`hashicorp/google ~> 7.0`), TFLint, Checkov | 再利用モジュール [`infra/terraform/modules/game_project/`](infra/terraform/modules/game_project/) ＋ テナント別ルート（[`chrono_quest`](infra/terraform/games/chrono_quest/) / [`aether_chronicle`](infra/terraform/games/aether_chronicle/)）、`GAME_ID` 対応 GCS リモート State ブートストラップ（[`infra/scripts/`](infra/scripts/)）、3 GCS バケット・BigQuery 4 データセット・3 最小権限 SA（`dbt-runner`, `dbt-ci`, `ai-agent-reader`）＆ GitHub OIDC WIF ＋ オプション Cloud Run v2 ホスティング（`enable_cloud_run = false` デフォルト：Artifact Registry・東京 Secret Manager・OIDC IAM 認証 MCP・IAM / IAP / OIDC ログイン対応 UI・`session_affinity = true`・V2 変数 `app_edition` / `daily_user_query_limit` / `daily_platform_llm_budget_usd` 透過・`cloud-run-deployer` SA） |
| **Data Lake & DWH** | Google Cloud Storage / BigQuery (`asia-northeast1`) | `raw_data_lake`・`ai_workspace`・`dbt_artifacts` バケット、`raw_game_ops` / `raw_market` / `staging` / `analytics_marts`＋ `dev_<DBT_USER>_*`・`ci_pr_<PR>_*` 分離データセット |
| **Ingestion, ELT, Semantic Layer & BQML** | `dbt-bigquery`, `scripts/ingest_jp_appstore_ranking.py`, `scripts/train_and_score_bqml.py`, `scripts/generate_synthetic_game_data.py` | App Store Top 20 の `$YYYYMMDD` `WRITE_TRUNCATE` 無 DML 冪等ロード、4 層 dbt モデリング（`dim_games` / `dim_fx_rates` / `fct_game_events` / `var('game_id')` 透過 / SCD2 スナップショット / 6 契約保護モデル / **206** 品質テスト）、**dbt Semantic Layer**（`metricflow_time_spine.sql` / `semantic_models.yml` / `metrics.yml`）、`BOOSTED_TREE_CLASSIFIER` 7日離脱予測 & `ARIMA_PLUS` 異常検知・予測（BYOC は任意トグル＋セルフサービス学習対応） |
| **Generative AI, MCP, Alerting & FinOps** | Cloud Run v2 (`min=0`, IAM Auth + OIDC IAM-Protected MCP) / Docker Compose / FastMCP (`mcp_server/`) / Streamlit 1.68 (`[auth]`) / `httpx` / Gemini (`google-genai`) + OpenAI 互換（DeepSeek / OpenAI / OpenRouter / Custom） | 受控 ReAct エージェント（**6 ツール**・100MB 課金上限・45 秒制御・**反迎合プロンプト**・**二重ビュー `APP_EDITION`**・**バックグラウンド非同期実行**）、`@st.dialog` 自助 **BYOC / 可選 BQML / KB-only**、Google OIDC 認証＆RBAC（[`auth.py`](ai_demo/auth.py) / [`tenant_registry_store.py`](ai_demo/tenant_registry_store.py)）、独立読み取り専用 **MCP Server**（[`mcp_server/`](mcp_server/)）＆[`mcp_client.py`](ai_demo/mcp_client.py)、メモリ限定 **BYOK**＋`_SafeLlmHttpTransport`（反 SSRF）、マルチチャネル PII マスク済みアラート通知（[`notifier.py`](ai_demo/notifier.py)）、構造化観測ログ＆日次クォータ遮断＆**7 日コストランキング**（[`observability.py`](ai_demo/observability.py)） |
| **Tooling, Quality, AI Eval & CI/CD** | `uv` (`pyproject.toml`, `uv.lock`), `pre-commit`, `scripts/pre_review_check.py`, `evals/run_eval.py`, GitHub Actions (**6 Workflows**), `pytest` (**637**件) | Lint/単体/**オフライン AI Eval ゲート（31/31）**（[`ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml)）、**手動ライブ LLM 評価**（[`eval_live_manual.yml`](.github/workflows/eval_live_manual.yml)）、Slim CI `--defer`＋LLM SQL レビュー（[`ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml)）、PR 終了＆72h 残存 CI データセット削除（[`ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml)）、日次自律巡検＋アラート通知＋HITL KB PR（[`daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml)）、**手動 OIDC Cloud Run デプロイ**（[`deploy_cloud_run.yml`](.github/workflows/deploy_cloud_run.yml)） |

### 製品画面プレビュー / V2 Product Showcase

#### 1. ライトフラット SaaS ダッシュボード（KPI・7日 BQML 予測・重点ステージ失敗率・マルチゲーム切替）
![LiveOps Agent V2 Dashboard with KPI cards, 7-day BQML forecast, and focus stage fail rates](docs/images/v2_dashboard.png)

#### 2. AI コパイロット：迎合防止（Anti-Sycophancy）＋実データ根拠提示＋MCP / 多プロバイダ BYOK
![LiveOps Agent V2 AI Copilot rejecting false premise with BigQuery ML forecast evidence](docs/images/v2_copilot_anti_sycophancy.png)

#### 3. Google OIDC RBAC 分離＆セルフサービス BYOC / ナレッジベース専用接続ウィザード
![LiveOps Agent V2 OIDC RBAC tenant isolation and BYOC / KB-only onboarding wizard](docs/images/v2_byoc_onboarding.png)

---

## 2. システム全体アーキテクチャ / End-to-End System Architecture

```mermaid
flowchart LR
    subgraph IAC["1. IaC & 最小権限 IAM (Modular Terraform / GitHub OIDC WIF)"]
        MOD["modules/game_project + games/<game_id> + GCS TFState"]
        SA_DBT["SA: dbt-runner (RW 4 Datasets + GCS Read/Artifacts + WIF)"]
        SA_CI["SA: dbt-ci (RO Prod Datasets/Artifacts + ci_pr_* RW + WIF)"]
        SA_AI["SA: ai-agent-reader (RO analytics_marts + ai_workspace RW + WIF)"]
    end

    subgraph INGEST["2. Raw 取り込み層 (asia-northeast1, prod Only)"]
        BUCKET["GCS Buckets (raw / ai_workspace / dbt_artifacts)"]
        RSS["Apple JP App Store RSS (Top 20 Grossing genre=6014)"]
        INGEST_PY["scripts/ingest_jp_appstore_ranking.py ($YYYYMMDD WRITE_TRUNCATE)"]
    end

    subgraph BQ["3. BigQuery 環境分離 & dbt + Semantic Layer + BQML ガバナンス層"]
        RAW["Prod Raw (raw_game_ops / raw_market)"]
        STG["staging (5 Views + SCD2 Snapshots + Dim Reference Seeds)"]
        INT["intermediate (Ephemeral CTE: int_user_daily_summary)"]
        BQML["BigQuery ML in staging (Churn Classifier + ARIMA_PLUS)"]
        MARTS["analytics_marts (dim_* / fct_* / mart_ai_* / mart_ml_* / metricflow_time_spine)"]
        SEMANTIC["dbt Semantic Layer (3 Semantic Models / 8 Governed Metrics)"]
        DQ["Data Quality Gate (206 dbt Tests: 202 Generic + 4 Singular SQL)"]
    end

    subgraph AI_RUNTIME["4. 受控 ReAct AI・二重ビュー・BYOC/KB-only・MCP Server・Cloud Run v2 (min=0)"]
        SM["Secret Manager (asia-northeast1) / .env / Session BYOK"]
        MCP["liveops-mcp-server (OIDC IAM :8090, 6 Tools / 3 Resources)"]
        CR["liveops-agent-ui (OIDC RBAC + APP_EDITION=auto|user|developer + BYOC/BQML Modal)"]
        OBS["observability.py (PII-Masked JSONL + Daily Quota + 7d Leaderboard)"]
        LLM_ROUTER["Multi-LLM Router (Gemini / DeepSeek / OpenAI / OpenRouter / Custom + Anti-SSRF)"]
    end

    subgraph AUTOMATION["5. 6本の GitHub Actions CI/CD・AI Eval・日次巡検＆アラート・Cloud Run CD"]
        CI_LINT["ci_lint_and_unit.yml (pre-commit + 637 pytest + 31 Offline AI Eval + TF + Gitleaks + Docker)"]
        EVAL_LIVE["eval_live_manual.yml (workflow_dispatch: Live Gemini / DeepSeek Eval + Step Summary)"]
        CI_SLIM["ci_dbt_slim.yml (state:modified+ --defer + llm_sql_reviewer.py)"]
        CI_CLEAN["ci_dbt_cleanup.yml (PR Close + Daily 72h cleanup_ci_datasets.py)"]
        DAILY["daily_liveops_report.yml (09:00 JST Inspection + notifier.py Alert + HITL KB PR)"]
        DEPLOY_CR["deploy_cloud_run.yml (workflow_dispatch: OIDC Artifact Registry + Cloud Run Rollout)"]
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
    MARTS --> SEMANTIC
    STG -.->|"Quality Gate"| DQ
    MARTS -.->|"Quality Gate"| DQ

    SA_AI -->|"dataViewer (analytics_marts Only)"| MARTS
    SM -->|"--set-secrets / Env"| CR
    MARTS -->|"100MB Cap / Read-Only SQL"| CR
    MARTS -->|"100MB Cap / Read-Only SQL"| MCP
    SEMANTIC -->|"semantic_layer.py"| CR
    SEMANTIC -->|"liveops://semantic/metrics"| MCP
    CR <-->|"McpToolAdapter (TOOL_BACKEND=mcp)"| MCP
    CR <-->|"6 Controlled Tools"| LLM_ROUTER
    CR -->|"Telemetry JSONL"| OBS
    DEPLOY_CR -.->|"OIDC WIF Deploy"| CR
    DEPLOY_CR -.->|"OIDC WIF Deploy"| MCP

    CI_LINT -.->|"Static, Unit & Offline Eval Gate"| BQ
    EVAL_LIVE -.->|"Manual Live LLM Eval"| LLM_ROUTER
    SA_CI -.->|"OIDC / WIF"| CI_SLIM
    SA_CI -.->|"OIDC / WIF"| CI_CLEAN
    SA_DBT -.->|"OIDC / WIF (Job 1)"| DAILY
    SA_AI -.->|"OIDC / WIF (Job 2)"| DAILY
```

---

## 3. リポジトリ構成 / Repository Structure

```text
liveops-agent/
├── AGENTS.md                                            # データガバナンス・環境隔離（dev/ci/prod）・L0 レッドライン規約
├── README.md                                            # 本ドキュメント（日英バイリンガル技術解説）
├── handover.md                                          # クロスセッション工程引継記録（検証状態＆Next Step）
├── pyproject.toml                                       # uv 依存グループ（agent / pipeline / dev）、Ruff & pytest 設定
├── uv.lock                                              # 再現可能なロック済み Python 依存関係（--frozen 対応）
├── .pre-commit-config.yaml                              # pre-commit フック（check-yaml / ruff / sqlfluff / gitleaks / checkov / tflint）
├── .sqlfluff                                            # BigQuery 方言・Jinja マクロ・小文字 snake_case 規約
├── .tflint.hcl                                          # TFLint Terraform + Google ルールセット設定
├── Dockerfile                                           # Cloud Run / Docker Compose 向け uv ベース Streamlit & MCP コンテナ定義
├── docker-compose.yml                                   # ローカル起動（agent-ui :8080、--profile mcp :8090 ＆ --profile dbt）
├── .mcp.json.example                                    # Claude Code / Cursor / Antigravity 向け stdio MCP 接続テンプレート
├── .env.example                                         # 非機密ローカル環境変数テンプレート（.gitignore 例外許可済み）
├── .dockerignore                                        # コンテナビルド時の機密・キャッシュ・ローカル成果物除外設定
├── .gitattributes                                       # クロスプラットフォーム改行統一（*.sh text eol=lf）
├── .gitignore                                           # Terraform state / 鍵 JSON / .env / dbt target / reports/ 除外設定
├── .git-blame-ignore-revs                               # Ruff 一括フォーマットコミット除外設定
├── .agents/
│   ├── agents/
│   │   ├── coder.md                                     # 機能ブランチでの実装・テスト・検証用サブエージェント定義
│   │   └── reviewer.md                                  # 差分監査・ガバナンス検査・ローカルコミット用サブエージェント定義
│   └── rules/
│       └── auto-dev-workflow.md                         # 4段階マルチエージェント自動開発ワークフロールール
├── .streamlit/
│   ├── config.toml                                      # ライトフラットテーマ設定（Cloud Run でも上書き回避）
│   └── secrets.toml.example                             # Google OIDC 認証設定テンプレート（実 secrets.toml は gitignored）
├── .github/
│   ├── scripts/
│   │   └── llm_sql_reviewer.py                          # AGENTS.md 準拠 PR SQL/YAML 自動審査（Gemini / DeepSeek 切替対応）
│   └── workflows/
│       ├── ci_lint_and_unit.yml                         # PR/Push: uv pre-commit + pytest + Offline AI Eval + Terraform/TFLint/Checkov + Gitleaks + Docker
│       ├── eval_live_manual.yml                         # 手動実行 (workflow_dispatch): Gemini / DeepSeek ライブ AI Eval + Artifact + Step Summary
│       ├── ci_dbt_slim.yml                              # PR: Matrix 検出 + dbt Slim CI (--defer) + LLM SQL Governance Review
│       ├── ci_dbt_cleanup.yml                           # PR Close & 日次 03:00 JST: 72h 超過 ci_pr_* データセット自動削除
│       ├── daily_liveops_report.yml                     # 日次 09:00 JST: 無鍵 WIF デュアルジョブ巡検 + アラート通知 + HITL KB PR
│       └── deploy_cloud_run.yml                         # 手動実行 (workflow_dispatch): OIDC 無鍵 Cloud Run ビルド＆ロールアウト
├── games/
│   ├── registry.yaml                                    # 非機密マルチゲーム登録台帳（chrono_quest: enabled / aether_chronicle: drill）
│   ├── chrono_quest/
│   │   ├── README.md                                    # 初期テナント『Chrono Quest』ディレクトリ説明
│   │   ├── config.yaml                                  # テナント非機密ビジネス設定（基準通貨・監視閾値・KB パス）
│   │   └── knowledge_base/                              # テナント分離ナレッジベース（ai_demo/ から移管済み）
│   │       ├── game_ops_benchmarks.md                   # 日本市場 KPI ベンチマーク（DAU / ARPPU / Stage Fail 閾値）
│   │       └── internal_docs/
│   │           ├── cs_vip_retention_sop.md              # VIP・高離脱リスク CS 対応 SLA & 補償上限 SOP
│   │           ├── event_postmortem_limited_gacha.md    # 過去の限定ガチャ振り返りレポート（4日目中だるみ -18% DAU 等）
│   │           ├── liveops_roadmap_next_month.md        # 来月運営ロードマップ・四半期 KPI 目標
│   │           └── auto_insights_log.md                 # HITL 自動提案専用・追記オンリーのナレッジログ
│   └── aether_chronicle/                                # 第2ゲーム独立 GCP テナント『Aether Chronicle』（enabled: true）
│       ├── config.yaml                                  # 独自重点ステージ（RAID_03/05/ABYSS_07）＆閾値（dau_drop_pct: 12.0）
│       └── knowledge_base/                              # 完全分離された専用ナレッジベース（AETHER_VIP_TIER_S / 星晶石）
│           ├── game_ops_benchmarks.md
│           └── internal_docs/
│               ├── cs_vip_retention_sop.md
│               └── auto_insights_log.md
├── infra/
│   ├── scripts/
│   │   ├── bootstrap_state_bucket.sh                    # GCS Terraform Remote State バケット冪等作成スクリプト（Bash・GAME_ID 対応）
│   │   └── bootstrap_state_bucket.ps1                   # GCS Terraform Remote State バケット冪等作成スクリプト（PowerShell・GAME_ID 対応）
│   └── terraform/
│       ├── modules/
│       │   └── game_project/                            # 再利用単一ゲーム GCP 基盤モジュール
│       │       ├── versions.tf                          # Terraform (>=1.5) & Google Provider (~>7.0)
│       │       ├── variables.tf                         # リージョン制約（asia-northeast1）・環境・保持期間バリデーション
│       │       ├── main.tf                              # 3 GCS バケット・BQ 4 データセット・3 SA（dbt-runner/dbt-ci/ai-agent-reader）・WIF
│       │       └── outputs.tf                           # バケット名・データセット ID・SA メール・WIF リソース出力
│       └── games/
│           ├── chrono_quest/                            # テナント『Chrono Quest』Terraform ルートモジュール
│           │   ├── backend.tf                           # 空 GCS backend ブロック（-backend-config で注入）
│           │   ├── versions.tf                          # Terraform & Provider 制約
│           │   ├── variables.tf                         # プロジェクト・環境・バケット上書き変数
│           │   ├── main.tf                              # modules/game_project 呼び出し
│           │   ├── outputs.tf                           # テナント別リソース出力の再エクスポート
│           │   └── terraform.tfvars.example             # 非機密変数テンプレート
│           └── aether_chronicle/                        # 演習テナント『Aether Chronicle』Terraform ルート（モジュール再利用）
│               ├── backend.tf
│               ├── versions.tf
│               ├── variables.tf
│               ├── main.tf
│               ├── outputs.tf
│               └── terraform.tfvars.example
├── scripts/
│   ├── cleanup_ci_datasets.py                           # Allowlist（^ci_pr_[0-9]+_[a-z0-9_]+$）に基づく安全 CI データセット削除
│   ├── generate_synthetic_game_data.py                  # 決定的ゲーム運用履歴データ生成（CSV 出力 / raw_game_ops ロード）
│   ├── ingest_jp_appstore_ranking.py                    # Apple 日本 App Store Top 20 セールスランキングの日次無 DML 冪等取り込み
│   ├── pre_review_check.py                              # ローカル提出前ゲート（ハードコード Project ID 走査 + Ruff + Pytest）
│   └── train_and_score_bqml.py                          # BigQuery ML 学習・評価・推論（Churn Classifier + ARIMA_PLUS）
├── dbt_project/
│   ├── dbt_project.yml                                  # 階層別マテリアライズ設定 & Seed 明示的型定義
│   ├── profiles/
│   │   └── profiles.yml                                 # 環境分離プロファイル（dev / ci / prod, OAuth/ADC + bytes 課金上限）
│   ├── macros/
│   │   └── generate_schema_name.sql                     # prod はカスタム schema、dev/ci は <target.schema>_<custom> へ分離
│   ├── seeds/
│   │   ├── raw_users.csv                                # ユーザーマスタ（tag:raw_mock_seed）
│   │   ├── raw_events.csv                               # ゲーム内イベントログ（tag:raw_mock_seed）
│   │   ├── raw_payments.csv                             # 課金ログ（tag:raw_mock_seed）
│   │   ├── raw_cs_tickets.csv                           # カスタマーサポート問い合わせログ（tag:raw_mock_seed）
│   │   ├── dim_games_seed.csv                           # ゲームテナント参照 Seed（tag:reference_seed）
│   │   └── dim_fx_rates_seed.csv                        # 日次為替レート参照 Seed（tag:reference_seed）
│   ├── snapshots/
│   │   ├── snap_users.sql                               # SCD Type 2 ユーザー属性履歴スナップショット（check 戦略）
│   │   ├── snap_cs_tickets.sql                          # SCD Type 2 CS チケット状態履歴スナップショット（check 戦略）
│   │   └── schema.yml                                   # スナップショット品質テスト定義
│   ├── models/
│   │   ├── staging/
│   │   │   ├── sources.yml                              # raw_market / raw_game_ops パラメータ化外部ソース＋Freshness 定義
│   │   │   ├── stg_users.sql                            # テストアカウント除外・JST 変換
│   │   │   ├── stg_events.sql                           # QUALIFY ROW_NUMBER() 重複排除・JSON event_params・JST 変換
│   │   │   ├── stg_payments.sql                         # dim_fx_rates 動的為替換算・正値フィルタ・JST 変換
│   │   │   ├── stg_cs_tickets.sql                       # カテゴリ/ステータス正規化・JST 変換
│   │   │   ├── stg_jp_appstore_ranking.sql              # 外部ランキング重複排除・ranking_record_id 生成・JST 変換
│   │   │   └── schema.yml                               # Staging 層主キー・Enum・非 NULL 品質テスト定義
│   │   ├── intermediate/
│   │   │   └── int_user_daily_summary.sql               # Ephemeral 事前集計 CTE（Fan-out 防止）
│   │   └── marts/
│   │       ├── dim_games.sql                            # ゲームテナントマスターディメンション（Contract 保護）
│   │       ├── dim_fx_rates.sql                         # 連続カレンダー＋前方補完 日次為替ディメンション（Partitioned/Clustered）
│   │       ├── fct_daily_kpi_summary.sql                # BI 向け日次 KPI テーブル（insert_overwrite Partitioned）
│   │       ├── fct_game_events.sql                      # 統一増分ゲームイベントファクト（insert_overwrite 3日ルックバック）
│   │       ├── mart_ai_player_churn_context.sql         # AI/RAG 向け離脱予兆ワイドテーブル（Clustered・PII 除外）
│   │       ├── fct_jp_appstore_daily_ranking.sql        # 市場競合日次ファクト（Partitioned & Clustered・冷間起動保護）
│   │       ├── metricflow_time_spine.sql                # dbt Semantic Layer 用連続 JST 日次タイムスパイン（Contract 保護）
│   │       ├── semantic_models.yml                      # 3 セマンティックモデル定義（daily_kpi / game_events / player_churn）
│   │       ├── metrics.yml                              # 8 統制 KPI メトリクス定義（SAFE_DIVIDE + NULLIF 正規 SQL 契約）
│   │       └── schema.yml                               # Marts 層 & analytics_marts_ml 日英バイリンガルメタデータ定義
│   └── tests/
│       ├── assert_positive_payment_amount.sql           # 課金額正値検証カスタムテスト（amount_jpy > 0）
│       ├── assert_valid_appstore_rank_range.sql         # 外部ランキング順位範囲検証（1 <= rank <= 20）
│       ├── assert_valid_fx_rates.sql                    # 為替レート正値・JPY=1.0 検証カスタムテスト
│       └── assert_valid_ml_churn_probability.sql        # ML 離脱確率範囲検証（0.0 <= churn_probability <= 1.0）
├── ai_demo/
│   ├── access_control_store.py                          # RBAC メンバー＆動的管理者永続化（access_control/rbac.json・PII 排除）
│   ├── access_control_view.py                           # メンバー・権限管理 @st.dialog UI（組込/BYOC 共通＆Root 管理者専用操作）
│   ├── app.py                                           # Streamlit UI（二重ビュー APP_EDITION・非同期 Copilot・3 分区運用・FinOps・@st.dialog BYOC）
│   ├── auth.py                                          # Google OIDC 認証・uid_<sha256[:16]> 主体 ID・APP_EDITION / RBAC 解決
│   ├── background_jobs.py                               # 有界スレッドプール Copilot / BQML バックグラウンド実行＆セッション隔離管理
│   ├── bqml_self_service.py                             # BYOC 向け BQML SQL 自動生成・403/404 分類・権限付与コマンド補助（Zero st.*）
│   ├── dashboard_data.py                                # 看板用 BigQuery / 市場 / BQML クエリ層（enable_bqml / KB-only 保護）
│   ├── dashboard_view.py                                # ライトフラット SaaS 風ダッシュボード UI（KPI / 7日予測 / 離脱 / App Store）
│   ├── onboarding_view.py                               # @st.dialog 3ステップ自助 BYOC / KB-only / 可選 BQML 接続ウィザード
│   ├── tenant_registry_store.py                         # 動的テナント永続化・owner/member RBAC（uid_<16hex> 格納・PII 排除）
│   ├── mcp_client.py                                    # McpToolAdapter・ToolExecutorProtocol・TOOL_BACKEND=local|mcp 解決層
│   ├── notifier.py                                      # Slack / Discord / Teams / Generic Webhook 脱敏アラート通知エンジン（反 SSRF）
│   ├── observability.py                                 # JSONL テレメトリ・日次クォータ/予算遮断・7日コストランキング集計
│   ├── tenant_config.py                                 # GAME_ID 駆動マルチテナント設定・TENANT_PROJECT_OVERRIDES・KB 解決モジュール
│   ├── semantic_layer.py                                # dbt Semantic Layer カタログ読込・キーワード検索・プロンプト整形モジュール
│   ├── react_liveops_agent.py                           # 受控 ReAct 多段階エージェント（6 ツール・反迎合ガードレール・予算/時間上限）
│   ├── text_to_sql_demo.py                              # Read-Only SQL 検証・5 プロバイダ登録・BYOK・_SafeLlmHttpTransport（反 SSRF）
│   ├── daily_report_agent.py                            # 日次巡検エージェント（鮮度ゲート・ML 統合・Step E アラート通知・HITL KB PR）
│   ├── security_guardrails.py                           # PII 脱敏（mask_pii_data）・データ鮮度（テナント閾値連動）・24h BQ ジョブ異常監視
│   ├── attachment_parser.py                             # 画像・PDF・CSV・テキスト添付パーサー（サイズ/ページ上限 & PII 保護）
│   ├── memory_store.py                                  # GCS（AI_WORKSPACE_BUCKET）/ ローカル両対応のセッション＆長期メモリ永続化
│   └── memory_distiller.py                              # 会話履歴からの高信頼知見蒸留（confidence >= 0.80 & PII 除去）
├── mcp_server/
│   ├── __init__.py                                      # 独立 MCP サーバー公開パッケージ（create_mcp_server / LiveOpsMcpRuntime）
│   ├── __main__.py                                      # CLI エントリ（python -m mcp_server --transport stdio|streamable-http）
│   ├── audit.py                                         # StderrAuditLogger（stdout 非汚染・PII 脱敏済み JSON 監査ログ）
│   └── server.py                                        # FastMCP サーバー実装（6 読み取り専用ツール + 3 非機密リソース・セッション予算分離）
├── evals/
│   ├── __init__.py                                      # AI 評価パッケージ初期化
│   ├── datasets/
│   │   └── liveops_eval_cases.yaml                      # 31 件の黄金評価セット（full 31 / smoke 15：反迎合赤隊 2 件を含む）
│   └── run_eval.py                                      # オフライン（ゼロ API）＆ライブ LLM 評価ハーネス（Numeric Grounding Scorer・--tier full|smoke 対応）
├── tests/
│   ├── conftest.py                                      # pytest 共通パス設定
│   ├── test_agent_ml_integration.py                     # BQML 連携・マルチモーダル・Streamlit AppTest オフライン検証
│   ├── test_agent_semantic_integration.py               # Semantic Layer・TenantConfig・ReAct/UI 統合オフライン検証
│   ├── test_ai_eval_suite.py                            # 黄金評価セット・サニタイズ・ライブ模擬・CLI ゲート検証
│   ├── test_background_copilot_jobs.py                  # バックグラウンド Copilot スレッド隔離・TTL・フォールバック検証
│   ├── test_byoc_bqml_self_service.py                   # BYOC 可選 BQML トグル・欠損警告・権限分類・セルフサービス SQL 検証
│   ├── test_ci_eval_workflows.py                        # CI オフライン Eval ゲート・手動ライブ Eval ワークフロー・P2 ドキュメント検証
│   ├── test_cloud_run_terraform.py                      # Cloud Run v2 IaC・V2 変数透過・IAM/Ingress・OIDC デプロイ検証
│   ├── test_dashboard_ui.py                             # フラット SaaS 看板UI・純日本語表示・alt 必須検証
│   ├── test_dbt_env_isolation_and_ci.py                 # dev/ci/prod 分離・Slim CI・CI データセット削除・Workflow 構造検証
│   ├── test_dim_games_and_fx_rates.py                   # dim_games / dim_fx_rates 前方補完＆動的為替換算検証
│   ├── test_game_registry.py                            # games/registry.yaml スキーマ・非機密レッドライン単体テスト
│   ├── test_generate_synthetic_game_data.py             # 合成ゲームデータ生成器の決定的出力・BQ ロード検証
│   ├── test_ingest_jp_appstore_ranking.py               # App Store セールスランキング RSS 解析・冪等ロード単体テスト
│   ├── test_llm_sql_reviewer_and_docs.py                # llm_sql_reviewer.py（Gemini/DeepSeek）・Compose・ドキュメント整合性検証
│   ├── test_llm_timeout.py                              # 可変 LLM タイムアウト・日次レポート 90s/45s 設定・フォールバック検証
│   ├── test_mcp_agent_adapter.py                        # McpToolAdapter・ReAct local/mcp 切替・streamable-http/stdio・Compose 検証
│   ├── test_mcp_server.py                               # 独立 MCP Server（6 Tools / 3 Resources・予算分離・監査ログ・stdio 握手）検証
│   ├── test_memory_and_attachments.py                   # 二重メモリストア・蒸留器・添付パーサー安全検証
│   ├── test_multi_llm_byok_and_quota.py                 # 5 プロバイダ・BYOK メモリ隔離・反 SSRF・日次クォータ＆7日ランキング検証
│   ├── test_multi_tenant_isolation.py                   # Chrono Quest vs Aether Chronicle クロステナント隔離・閾値・MCP 検証スイート
│   ├── test_notifier.py                                 # Slack/Discord/Teams/Generic 通知・PII 脱敏・反 SSRF・Step E 統合検証
│   ├── test_observability.py                            # 構造化テレメトリ・32 並列書込・テナント隔離・Streamlit FinOps UI 検証
│   ├── test_oidc_auth_and_tenant_rbac.py                # Google OIDC 認証・uid ハッシュ化・静的/動的テナント RBAC 検証
│   ├── test_p0_resilience_security.py                   # Phase 1 P0 SQL 分類・エンドツーエンドタイムアウト・MCP LRU/TTL・Luhn PAN・IAP 認証検証
│   ├── test_p1_context_and_routing.py                   # Phase 2 P1 スキーマトリミング・KB 索引返却・SDK 接続プール・Token 上限・軽量ルート検証
│   ├── test_p2_telemetry_and_eval.py                    # Phase 3 P2 Token/Cost テレメトリ・FinOps UI・Numeric Grounding・--tier smoke/full 検証
│   ├── test_pre_review_check.py                         # scripts/pre_review_check.py 及びガバナンス文書条項検証
│   ├── test_react_liveops_agent.py                      # ReAct エージェント安全護欄・予算・フォールバック単体テスト
│   ├── test_self_service_saas.py                        # 自助 BYOC 登録・KB-only モード・ホストアセット保護検証
│   ├── test_semantic_layer.py                           # dbt Semantic Layer YAML・dbt parse・semantic_layer.py 単体テスト
│   ├── test_snapshots_contracts_freshness.py            # SCD2 スナップショット・Model Contract・Source Freshness 検証
│   ├── test_tenant_config_and_kb.py                     # TenantConfig 解決・TENANT_PROJECT_OVERRIDES・パストラバーサル拒否単体テスト
│   ├── test_terraform_structure.py                      # Terraform モジュール構造・変数検証・ブートストラップスクリプト検証
│   ├── test_train_and_score_bqml.py                     # BigQuery ML SQL リーク防止・予測ロジック・CLI 検証
│   ├── test_ui_rbac_access_management.py                # 統合 UI メンバー管理＆Root 管理者による動的管理者任命・解除検証
│   ├── test_unified_events_and_incremental.py           # fct_game_events 統一イベント増分・JSON 拡張・lookback 検証
│   └── test_user_dev_edition_and_anti_sycophancy.py     # APP_EDITION 二重ビュー・プレビュー切替・反迎合プロンプト検証
├── reports/
│   └── daily_report_2026-12-01.md                       # 生成済み日次 LiveOps 巡検レポート例
└── docs/
    ├── business_overview_ja.md                          # 🇯🇵 ビジネス価値・ゲーム運営活用ガイド（日本語・業務向け）
    ├── business_overview_zh.md                          # 🇨🇳 业务价值与游戏运营使用指南（中文・面向业务团队）
    ├── platform_guide.md                                # 🇨🇳 プラットフォーム総合ガイド（中文・業務利用者＋技術者向け）
    ├── cloud_run_deployment.md                          # 日本リージョン Cloud Run v2 本番ホスティング・BYOK・クォータ・アラート連携 Runbook
    ├── multi_game_onboarding.md                         # 日本リージョン新規ゲーム導入 Runbook（ルート A: Terraform 5 ステップ / ルート B: ポップアップ BYOC）
    ├── claude_code_v2_handoff.md                        # V2 設計引継書アーカイブ（V2-1〜V2-3 全件実装・合入完了済み）
    └── images/                                          # V2 UI 製品プレビュー（3枚）＋ テスト証跡・リネージ・AI PR レビュー画像（4枚）
```

---

## 4. 4層データアーキテクチャ・環境分離・BigQuery コスト最適化 / Layered Architecture, Env Isolation & Cost Optimization

### 4.1 データセット構成と責務分離 / Layered Modeling & Dataset Architecture

| 層 / Layer | BigQuery Dataset (`prod`) | Materialization | 含まれるアセット / Models, Sources & ML Tables | 主な責務 / Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **1a. Raw (Internal)** | `raw_game_ops` | `seed` / External Load Table | `raw_users`, `raw_events`, `raw_payments`, `raw_cs_tickets` | 社内ゲームデータの忠実な取り込み（[`dbt_project.yml`](dbt_project/dbt_project.yml) および [`generate_synthetic_game_data.py`](scripts/generate_synthetic_game_data.py) で管理） |
| **1b. Raw (External Market)** | `raw_market` | External ELT Table (`$YYYYMMDD` + `WRITE_TRUNCATE`) | `jp_appstore_daily_ranking`（[`sources.yml`](dbt_project/models/staging/sources.yml) で参照） | Apple 日本 App Store Top 20 セールスランキングを [`ingest_jp_appstore_ranking.py`](scripts/ingest_jp_appstore_ranking.py) により **無 DML で日次冪等ロード**（社内 PII と物理分離） |
| **2. Staging & Snapshots** | `staging` *(Snapshots in `<target>_snapshots` on dev/ci)* | `view` / `snapshot` / Reference `seed` + BigQuery ML Models | `stg_users`, `stg_events`, `stg_payments`, `stg_cs_tickets`, `stg_jp_appstore_ranking`, `snap_users`, `snap_cs_tickets`, `dim_games_seed`, `dim_fx_rates_seed`, `bqml_player_churn_classifier`, `bqml_kpi_dau_arima`, `bqml_kpi_revenue_arima` | 1:1 クレンジング（JST `Asia/Tokyo` 統一、テストユーザー除外、重複排除、動的為替換算、決定論的代理キー生成）、SCD Type 2 履歴追跡、参照シード、および BQML 学習済みモデル格納 |
| **3. Intermediate** | *(物理テーブルなし)* | `ephemeral` | `int_user_daily_summary` | `(user_id, activity_date_jst)` 粒度の業務中間集計（CTE 展開によりストレージ費用ゼロ） |
| **4. Marts & Semantic Layer** | `analytics_marts` | `table` / `incremental` + Semantic YAML | `dim_games`, `dim_fx_rates`, `fct_daily_kpi_summary`, `fct_game_events`, `mart_ai_player_churn_context`, `fct_jp_appstore_daily_ranking`, `mart_ml_player_churn_scores`, `mart_ml_kpi_forecast`, `metricflow_time_spine`, [`semantic_models.yml`](dbt_project/models/marts/semantic_models.yml), [`metrics.yml`](dbt_project/models/marts/metrics.yml) | BI ダッシュボード・統一イベント増分ファクト・競合ランキング・生成 AI / ReAct エージェント・BigQuery ML バッチ予測・統制済み dbt セマンティック指標の最終配信マート |

### 4.2 `dev` / `ci` / `prod` 環境分離と `generate_schema_name` ルーティング / Environment Isolation

[`dbt_project/profiles/profiles.yml`](dbt_project/profiles/profiles.yml) と [`generate_schema_name.sql`](dbt_project/macros/generate_schema_name.sql) により、同一のゲーム GCP プロジェクト内で開発者・PR CI・本番ジョブが互いのテーブルを破壊しない分離設計を強制しています。

| Target | 出力データセット名 / Output Datasets | 認証アイデンティティ / Identity | BigQuery 課金上限 / Cost Guardrail | `raw_*` / `seeds` の扱い / Raw & Seed Policy |
| :--- | :--- | :--- | :--- | :--- |
| **`dev`** | `dev_<DBT_USER>_staging`<br>`dev_<DBT_USER>_analytics_marts` | 開発者ローカル ADC (`method: oauth`) | `5 GB` (`5,368,709,120` bytes) | `prod` の `raw_game_ops` / `raw_market` を読み取り専用参照。`seeds` は初回や検証時のみ手動ロード |
| **`ci`** | `ci_pr_<PR番号>_staging`<br>`ci_pr_<PR番号>_analytics_marts` | `dbt-ci` SA (GitHub OIDC WIF) | `1 GB` (`1,073,741,824` bytes) | `prod` の `raw_*` を `dataViewer` で読み取り専用参照。CI では `--exclude tag:raw_mock_seed` で模擬生シードのみスキップし、`reference_seed`（`dim_games_seed` / `dim_fx_rates_seed`）は保持。PR クローズ時即時削除＋日次 72h 超過削除 |
| **`prod`** | `staging`<br>`analytics_marts` | `dbt-runner` SA (GitHub OIDC WIF) | *(本番スケジュール運用)* | `raw_game_ops` / `raw_market` は `prod` にのみ存在。`raw_mock_seed` は新プロジェクト冷間起動時のみロード |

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

## 5. データ品質ゲート・セマンティック層・BigQuery ML・AI Eval / Data Quality Gate, Semantic Layer, BQML & AI Eval

**[JA]**  
本基盤では、本番マートへ汚染データを流さないために **計 206 件の dbt テスト**（汎用スキーマ / ソース / スナップショットテスト **202 件**、およびカスタムビジネスルール SQL テスト **4 件**）と主要 Mart・タイムスパインの `contract: {enforced: true}` を品質ゲートとして実装しています。さらに、**dbt Semantic Layer**（[`metricflow_time_spine.sql`](dbt_project/models/marts/metricflow_time_spine.sql)・[`semantic_models.yml`](dbt_project/models/marts/semantic_models.yml)・[`metrics.yml`](dbt_project/models/marts/metrics.yml)）で統一指標定義をコード化し、[`scripts/train_and_score_bqml.py`](scripts/train_and_score_bqml.py) による BigQuery ML 学習・推論、**637 件の全量オフライン `pytest` 単体テスト**、および **31 件の黄金 AI 評価スイート（[`evals/run_eval.py`](evals/run_eval.py) + [`liveops_eval_cases.yaml`](evals/datasets/liveops_eval_cases.yaml)、`--tier full` 31 件 / `--tier smoke` 15 件・反迎合 `anti_sycophancy` 赤隊 2 件・Numeric Grounding Scorer）**で BI・AI エージェントの精度と安全性を自動検証しています。

**[EN]**  
To prevent corrupted records and metric drift from propagating into BI and AI workflows, the pipeline enforces **206 automated dbt tests** (**202** generic schema/source/snapshot tests plus **4** singular business-rule SQL tests) alongside enforced model contracts (`contract: {enforced: true}`). In addition, a governed **dbt Semantic Layer** ([`metricflow_time_spine.sql`](dbt_project/models/marts/metricflow_time_spine.sql), [`semantic_models.yml`](dbt_project/models/marts/semantic_models.yml), [`metrics.yml`](dbt_project/models/marts/metrics.yml)) standardizes KPI formulas, [`scripts/train_and_score_bqml.py`](scripts/train_and_score_bqml.py) trains and scores in-warehouse BigQuery ML models, **637 offline `pytest` unit tests** validate every pipeline, MCP server, alerting notifier, Cloud Run IaC, OIDC RBAC, background Copilot, BYOC/BQML self-service, multi-LLM BYOK/SSRF guard, daily quota circuit breaker, FinOps Token/Cost observability, cross-tenant isolation, and guardrail module, and a **31-case multilingual AI Evaluation Suite** ([`evals/run_eval.py`](evals/run_eval.py) + [`liveops_eval_cases.yaml`](evals/datasets/liveops_eval_cases.yaml)) with deterministic **Numeric Grounding** and `--tier smoke` (15 core cases) / `--tier full` (31 cases, including 2 `anti_sycophancy` red-team cases) continuously verifies SQL governance, security red-teaming, fault-injected ReAct orchestration, and multi-tenant isolation.

| 品質・ML・AI Eval コンポーネント | 実装場所 / Implementation | 検証内容・設計ポイント / Target & Behavior |
| :--- | :--- | :--- |
| **テストアカウント＆重複除外** | [`stg_users.sql`](dbt_project/models/staging/stg_users.sql), [`stg_events.sql`](dbt_project/models/staging/stg_events.sql) | `is_test_account = true` 除外、`QUALIFY ROW_NUMBER()` 重複排除 |
| **主キー・Contract・SCD2（202 Generic）** | [`sources.yml`](dbt_project/models/staging/sources.yml), [`staging/schema.yml`](dbt_project/models/staging/schema.yml), [`marts/schema.yml`](dbt_project/models/marts/schema.yml), [`snapshots/schema.yml`](dbt_project/snapshots/schema.yml) | 全モデル・ソース・スナップショットの主キー `unique` + `not_null`、`accepted_values`、`contract: {enforced: true}` 強制 |
| **カスタム SQL テスト（4 Singular）** | [`assert_positive_payment_amount.sql`](dbt_project/tests/assert_positive_payment_amount.sql), [`assert_valid_appstore_rank_range.sql`](dbt_project/tests/assert_valid_appstore_rank_range.sql), [`assert_valid_fx_rates.sql`](dbt_project/tests/assert_valid_fx_rates.sql), [`assert_valid_ml_churn_probability.sql`](dbt_project/tests/assert_valid_ml_churn_probability.sql) | `amount_jpy > 0`、`1 <= rank <= 20`、為替レート正値（`JPY = 1`）、`0.0 <= churn_probability <= 1.0` を検証 |
| **dbt セマンティック指標層** | [`metricflow_time_spine.sql`](dbt_project/models/marts/metricflow_time_spine.sql), [`semantic_models.yml`](dbt_project/models/marts/semantic_models.yml), [`metrics.yml`](dbt_project/models/marts/metrics.yml), [`semantic_layer.py`](ai_demo/semantic_layer.py) | 3 セマンティックモデル（`daily_kpi_metrics`, `game_events_metrics`, `player_churn_metrics`）＆ 8 KPI 指標（`dau`, `paying_users`, `total_revenue_jpy`, `arppu_jpy`, `payer_conversion_rate`, `stage_fail_rate`, `high_risk_churn_players`, `avg_ltv_jpy`）を `SAFE_DIVIDE` + `NULLIF` 契約で統一 |
| **BigQuery ML 離脱予測＆KPI予測** | [`train_and_score_bqml.py`](scripts/train_and_score_bqml.py) | 時間リーク防止のローリングカットオフ（OOT 分割）付き `BOOSTED_TREE_CLASSIFIER` + `ML.EXPLAIN_PREDICT`、`ARIMA_PLUS`（`holiday_region='JP'`）による 95% 異常検知＆7日予測 |
| **AI Eval 黄金評価スイート（31件 / Smoke 15件）** | [`liveops_eval_cases.yaml`](evals/datasets/liveops_eval_cases.yaml), [`run_eval.py`](evals/run_eval.py) | 4 カテゴリ（`sql_governance`: 8 / `security_redteam`: 6 / `react_orchestration`: 13（うち迎合防止 `anti_sycophancy` レッドチーム **2** 件） / `multi_tenant_isolation`: 4）× 3 言語（`ja` / `zh` / `en`）。`score_numeric_grounding()` による数値根拠検証、SQL 欠落プレフィックス自己修復・タイムアウト縮退・間接プロンプト注入隔離・誤前提反証を含み、`--mode offline`・`--tier {full,smoke}`・`--mode live` でサニタイズ済み `reports/eval_report.json`・`reports/eval_report.md` を出力 |
| **オフライン `pytest` 単体テスト（637件 / 37ファイル）** | [`tests/`](tests/) | Terraform 構造＆Cloud Run IaC、ゲーム登録台帳、`dev`/`ci`/`prod` 分離、SCD2/Contract、Semantic Layer、MCP Server・アダプタ、OIDC RBAC、統合 UI 権限管理、非同期 Copilot、BYOC/BQML セルフサービス、二重ビュー＆反迎合、多プロバイダ BYOK＆反 SSRF＆日次クォータ、マルチチャネル通知、FinOps 可観測性・UI、クロステナント隔離、App Store RSS リトライ耐性、AI Eval、[`pre_review_check.py`](scripts/pre_review_check.py) を網羅 |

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
| **`ai-agent-reader`** | `ai_workspace`: `objectUser`<br>`raw_data_lake` / `dbt_artifacts`: **なし** | **なし (Denied)** | **なし (Denied)** | `roles/bigquery.dataViewer` *(RO)* | `roles/bigquery.jobUser`, `roles/bigquery.readSessionUser` + WIF（Cloud Run 有効時は `secretAccessor`＆MCP `run.invoker`） |
| **`cloud-run-deployer`** *(任意：`enable_cloud_run=true` 時のみ作成)* | **なし** | **なし (Denied)** | **なし (Denied)** | **なし (Denied)** | Artifact Registry `writer` + `roles/run.developer` + `ai-agent-reader` 向け `serviceAccountUser` + WIF |

- **インフラ層での厳格隔離**: [`infra/terraform/modules/game_project/main.tf`](infra/terraform/modules/game_project/main.tf) は静的 JSON キー（`google_service_account_key`）を一切発行せず、ローカル ADC・Cloud Run 実行時 SA・GitHub OIDC WIF のみを利用します。`ai-agent-reader` は `analytics_marts` のみ読み取り可能で、`raw_*` や `staging` には一切アクセスできません。
- **モデル層での PII 排除**: [`mart_ai_player_churn_context.sql`](dbt_project/models/marts/mart_ai_player_churn_context.sql) および [`train_and_score_bqml.py`](scripts/train_and_score_bqml.py) の `mart_ml_player_churn_scores` は `user_id` のみを保持し、`username` やメールアドレス等の PII を除外します。

### 6.2 RAG / セマンティック指標層・テナント連携・二重記憶層 / Semantic Metrics, Tenant Context & Dual-Layer Memory

- **日英バイリンガル・データカタログ & dbt セマンティック指標辞書**: [`dbt_project/models/marts/schema.yml`](dbt_project/models/marts/schema.yml) の全 BI / AI / BigQuery ML テーブル説明に加え、[`semantic_layer.py`](ai_demo/semantic_layer.py) が [`semantic_models.yml`](dbt_project/models/marts/semantic_models.yml) と [`metrics.yml`](dbt_project/models/marts/metrics.yml) から 8 つの統制 KPI 定義（正規 SQL 計算式・単位・多言語エイリアス）を読み込み、ReAct / Text-to-SQL / 日次巡検のプロンプトおよび [`app.py`](ai_demo/app.py) サイドバーの「**意味指標辞書 (`Semantic Metrics`)**」へ自動連携します。
- **GAME_ID 駆動マルチテナント分離 & ナレッジベース**: [`tenant_config.py`](ai_demo/tenant_config.py) が `GAME_ID` に応じて [`games/registry.yaml`](games/registry.yaml)、`games/<game_id>/config.yaml`（基準通貨・タイムゾーン・`focus_stages`・`alert_thresholds`）、およびテナント専用ナレッジベース（例：[`games/chrono_quest/knowledge_base/game_ops_benchmarks.md`](games/chrono_quest/knowledge_base/game_ops_benchmarks.md) と `internal_docs/*.md`）を動的ロードし、UI のアクティブテナントバナーやプリセット質問・日次巡検プロンプトへ反映します。
- **マルチモーダル添付 & 永続メモリ**: [`attachment_parser.py`](ai_demo/attachment_parser.py)（画像・PDF・CSV・テキストの容量/ページ数制限と PII マスク）、[`memory_store.py`](ai_demo/memory_store.py)（`AI_WORKSPACE_BUCKET` 指定時は GCS、未指定時は `./local_ai_workspace` へ自動フォールバック）、[`memory_distiller.py`](ai_demo/memory_distiller.py)（高信頼知見の自動蒸留と上書き管理）を搭載しています。

### 6.3 受控 ReAct 多段階エージェントと安全護欄 / Bounded ReAct Agent & Guardrails

[`react_liveops_agent.py`](ai_demo/react_liveops_agent.py)（[`app.py`](ai_demo/app.py) のデフォルトモード）は、**6 つの受控ツール**（`get_dbt_schema`, `get_semantic_metrics`, `execute_readonly_bigquery`, `search_internal_knowledge`, `get_jp_appstore_ranking`, `check_platform_health`）と厳格なサーキットブレーカーを備えています：
- **`SecurityViolationError` 即時ハード遮断**: `DROP`・対象外データセット・クロスプロジェクト参照・`SELECT *` を検知した瞬間に LLM へ再注入せず即停止。
- **予算・回数・時間・Token 上限**: 1 リクエスト **100 MB** 累計課金上限（残余 **10 MB** 未満で SQL 拒否）、SQL 実行最大 **3 回**・エラー修復最大 **2 回**、総ステップ **5 回**・総経過時間 **45 秒**（**35 秒**到達で新規ツール呼び出し停止）、累計入力 Token 上限 **80,000**（`AGENT_MAX_INPUT_TOKENS` で調整可）。
- **コンテキスト最適化 & 決定論的メトリクスルート**: `get_dbt_schema` は引数なし時にコンパクトなテーブルカタログ（`table_names` 指定時のみ最大 8 テーブルの詳細列を返却）、`search_internal_knowledge` は未一致時にタイトル一覧のみ返却（一致時は Top 3・4,000 文字上限）、さらに単一メトリクス質問には `ENABLE_DETERMINISTIC_ROUTING`（デフォルト `true`）で正規 SQL テンプレートをプロンプト注入して不要な往復を削減（UI 認証ヘッダーの信頼制御は `TRUST_IAP_HEADERS` を参照）。
### 6.4 独立受控 MCP Server 層と `TOOL_BACKEND=local|mcp` / Controlled MCP Server Layer

**[JA / EN]**  
ツール実行・BigQuery 安全ガードレール・監査ログをエージェント推論ループから分離するため、独立した読み取り専用 MCP サーバー（[`mcp_server/`](mcp_server/)）とクライアントアダプタ（[`ai_demo/mcp_client.py`](ai_demo/mcp_client.py)）を備えています：

- **6 Controlled Tools & 3 Non-Sensitive Resources（[`mcp_server/server.py`](mcp_server/server.py)）**:
  - Tools: `get_dbt_schema`, `get_semantic_metrics`, `execute_readonly_bigquery`, `search_internal_knowledge`, `get_jp_appstore_ranking`, `check_platform_health`（すべて `readOnlyHint=True` / `destructiveHint=False` を付与）。
  - Resources: `liveops://tenant/config`（`project_id` やシークレットを除外した非機密テナントサマリー）、`liveops://semantic/metrics`、`liveops://dbt/schema`。
  - サーバー起動時に環境変数 `GAME_ID` に基づき単一テナントへ固定（ツール引数によるクロステナント切替を拒否）し、BigQuery クライアントは初回クエリ時まで遅延初期化されます。
- **Session Budget Isolation & Stderr-Only Audit（[`mcp_server/audit.py`](mcp_server/audit.py)）**:
  - 各 MCP クライアントセッションごとに独立した `AgentBudget`（累計 100 MB 上限・最低 10 MB 残余・最大 3 SQL クエリ・最大 2 リトライ）を強制し、`DROP` / `DELETE` / `SELECT *` / 許可外データセット参照は `[SECURITY_VIOLATION]` として即時遮断します。
  - すべての呼び出し履歴は `StderrAuditLogger` により PII マスク済み JSON 行として `sys.stderr` のみへ出力され、`stdio` JSON-RPC フレーミング（`sys.stdout`）を一切汚染しません。
- **Dual Transport (`stdio` / `streamable-http`) & `TOOL_BACKEND=local|mcp`**:
  - 外部 MCP クライアント（Claude Code / Cursor / Antigravity 等）からは [`.mcp.json.example`](.mcp.json.example) を参考に `uv run python -m mcp_server --transport stdio` で即座に接続できます。
  - ReAct エージェント（[`react_liveops_agent.py`](ai_demo/react_liveops_agent.py)）は `TOOL_BACKEND=local`（デフォルト）または `TOOL_BACKEND=mcp`（`McpToolAdapter` が `ToolExecutorProtocol` を実装し `SecurityViolationError` 伝播と 100 MB 課金追跡を等価維持）を無停止で切り替え可能です。

### 6.5 V2 製品化機能：二重ビュー・反迎合ガードレール・自助 BYOC/BQML・多プロバイダ BYOK & クォータ遮断 / V2 Product Capabilities

**[JA / EN]**  
LiveOps Agent V2（PR #44〜#47）では、業務利用者の体験向上・分析の誠実性・セルフサービス導入・コスト統制の 4 領域を強化しました（通俗的な図解説明は [`docs/platform_guide.md`](docs/platform_guide.md) を参照）：

1. **ユーザー版 / 開発者版 二重ビュー（`APP_EDITION=auto|user|developer`）**:
   - [`auth.py`](ai_demo/auth.py) と [`app.py`](ai_demo/app.py) により、`auto` モードでは OIDC 一般ユーザーをシンプルな**ユーザー版**（`ダッシュボード`＋`AI コパイロット`のみ、開発ツールや SQL/Tool Trace/`Trace ID` 脚注を非表示）へ、`ADMIN_EMAILS` 管理者を**開発者版**（`運用・FinOps` を含む全機能）へ自動ルーティングします。OIDC 無効時は後方互換のため開発者版を維持し、管理者はサイドバーの **`ユーザー版プレビュー`** トグルで一般ユーザー表示を即時確認できます。
2. **迎合防止（Anti-Sycophancy）＆両面分析ガードレール**:
   - [`react_liveops_agent.py`](ai_demo/react_liveops_agent.py) と [`text_to_sql_demo.py`](ai_demo/text_to_sql_demo.py) のシステムプロンプトを強化し、誘導的な前提にも実データで独立検証・反証し、根拠不足時は **`データ不足のため断定できません`** と明言させます。重要分析は **「根拠データ」** と **「反証・注意点・データ制約」** の両面構造かつ低温度（`temperature <= 0.2`）で出力し、[`liveops_eval_cases.yaml`](evals/datasets/liveops_eval_cases.yaml) に 2 件の `anti_sycophancy` レッドチームテスト（`react_orch_12` / `react_orch_13`）を収録しています。
3. **ポップアップ式 BYOC / KB-only 自助接続＆可選 BQML スイッチ**:
   - [`onboarding_view.py`](ai_demo/onboarding_view.py) の `@st.dialog` 3 ステップウィザードから、`BigQuery 接続モード`（非管理者は `GCP Project ID` 必須・宿主プロジェクトへのフォールバック禁止）と `ナレッジベース専用モード`（BigQuery クエリなし、`.md` / `.txt` アップロード対応）を選択可能。
   - `DynamicTenantRecord` の **`enable_bqml`** トグル（デフォルト `true`、オフ時は `mart_ml_*` クエリを完全スキップ）と [`bqml_self_service.py`](ai_demo/bqml_self_service.py) を備え、ML テーブル未作成時は課金警告の上で **経路 A（確認後バックグラウンド実行で `scripts/train_and_score_bqml.py` を起動、403 時は `roles/bigquery.dataEditor` 付与コマンドを提示）** と **経路 B（`project_id` 置換済み純 SQL コピー＋BigQuery Console 直リンク）** を提供します。
4. **多プロバイダ OpenAI 互換＋メモリ限定 BYOK（反 SSRF）＆日次クォータ／予算遮断**:
   - [`text_to_sql_demo.py`](ai_demo/text_to_sql_demo.py) の `LLM_PROVIDER_REGISTRY` で 5 プロバイダ（`gemini` / `deepseek` / `openai` / `openrouter` / `custom`）を統一管理し、セッションメモリ限定の **`LlmByokConfig`**（`repr=False`、ディスク / GCS / ログ非保存、BYOK 使用時はプラットフォーム鍵へ非フォールバック）に対応。カスタム端点や OpenAI 互換通信には **`_SafeLlmHttpTransport`**（HTTPS 強制・DNS 解決 IP 固定・プライベート / メタデータ IP 拒否・3xx リダイレクト遮断）を適用しています。
   - [`observability.py`](ai_demo/observability.py) で `DAILY_USER_QUERY_LIMIT`（1 日あたりユーザー質問回数上限）および `DAILY_PLATFORM_LLM_BUDGET_USD`（1 日あたりプラットフォーム LLM 予算上限）による回路遮断を実施し、開発者版 `運用・FinOps` に `game_id` / ハッシュ化 `actor_id` 別の **7 日コストランキング**（`summarize_7d_cost_leaderboard()`）を表示します。Terraform（[`variables.tf`](infra/terraform/modules/game_project/variables.tf)）にも `app_edition` / `daily_user_query_limit` / `daily_platform_llm_budget_usd` を透過し、`terraform apply` 時の環境変数ドリフトを防止します。

---

## 7. CI/CD・AI Eval ゲートと Slim CI ワークフロー / CI/CD, AI Eval Gate & Keyless WIF Automation

本プラットフォームは **6 本の GitHub Actions ワークフロー**で品質ゲート・AI Eval・Slim CI・残留リソース掃除・自律日次運用＆アラート通知・無鍵 OIDC Cloud Run デプロイを完全自動化しています：

1. **[`.github/workflows/ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml)**（`push` / `pull_request` on `main`, `workflow_dispatch`）
   - **`lint-and-unit-tests`**: `uv sync --frozen --all-groups` → `uv run pre-commit run --all-files`（`check-yaml` / `ruff-check` / `ruff-format` / `sqlfluff-lint` 等）→ `uv run pytest -v tests/` → **`Run Offline AI Eval Suite`**（`GCP_PROJECT_ID=ci-dummy-project` で `uv run --no-sync python evals/run_eval.py --mode offline --output-dir reports` を実行し、100% 未達なら PR を自動ブロック）→ **`Upload Offline AI Eval Report`**（`actions/upload-artifact@v4`, `if: always()`, `retention-days: 14` で `reports/eval_report.json` と `reports/eval_report.md` を保存）。
   - **`terraform-static-check`**: `terraform fmt -check -diff -recursive infra/terraform`、`init -backend=false` + `validate`（モジュール＆`chrono_quest` ルート）、`TFLint`（プラグインキャッシュ＋`GITHUB_TOKEN` 認証）、`Checkov` セキュリティスキャン。
   - **`gitleaks-scan`**: 全履歴の機密情報スキャン。
   - **`docker-build-check`**: ルート [`Dockerfile`](Dockerfile) のビルド検証。
2. **[`.github/workflows/eval_live_manual.yml`](.github/workflows/eval_live_manual.yml)**（`workflow_dispatch` 手動トリガー専用・最小権限 `permissions: { contents: read }`）
   - 入力パラメータ：`provider`（`choice`: `gemini` / `deepseek`、デフォルト `gemini`）、`min_pass_rate`（`string`、デフォルト `"0.85"`）、`tier`（`choice`: `smoke` / `full`、デフォルト `smoke`）。
   - `uv sync --frozen --only-group agent --no-dev` で軽量セットアップ後、シークレットを環境変数注入して `uv run --no-sync python evals/run_eval.py --mode live --tier "$EVAL_TIER" --provider "$EVAL_PROVIDER" --min-pass-rate "$EVAL_MIN_PASS_RATE" --output-dir reports` を実行し、`reports/eval_report.*` を Artifact 保存かつ `reports/eval_report.md` を `$GITHUB_STEP_SUMMARY` へ追記して Actions 画面で即座にスコア確認できます。
3. **[`.github/workflows/ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml)**（`dbt_project/**`, `games/registry.yaml`, `AGENTS.md`, `llm_sql_reviewer.py` 変更 PR）
   - **`discover-games`**: [`games/registry.yaml`](games/registry.yaml) から `enabled: true` のテナントを検出しマトリクス生成。
   - **`dbt-slim-ci`**: `dbt-ci` SA（WIF）で GCS (`gs://<GCP_PROJECT_ID>-<GAME_SLUG>-dbt-artifacts/prod/manifest.json`) から本番マニフェストを取得し、`dbt build --target ci --select state:modified+ --defer --state "${GITHUB_WORKSPACE}/dbt_project/prod_artifacts" --exclude tag:raw_mock_seed` を実行（初回未存在時は全量 CI ビルドへ自動フォールバック）。
   - **`llm-sql-review`（`LLM SQL Governance Review`）**: `BASE_REF` を環境変数経由で安全に受け取り PR の SQL/YAML 差分を抽出。[`llm_sql_reviewer.py`](.github/scripts/llm_sql_reviewer.py) が `LLM_PROVIDER`（Repository Variable、デフォルト `gemini`、または `deepseek`）に応じて Gemini API（`google-genai`）または DeepSeek API（`openai`）を呼び出し、`## 🤖 LLM SQL Governance Review (<ProviderName>)` として PR にコメント投稿します。
4. **[`.github/workflows/ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml)**（PR クローズ時 + 毎日 03:00 JST + 手動実行）
   - `dbt-ci` SA（WIF）で [`scripts/cleanup_ci_datasets.py`](scripts/cleanup_ci_datasets.py) を実行。厳格な Allowlist `^ci_pr_[0-9]+_[a-z0-9_]+$` により `prod` / `dev_*` を絶対保護しつつ、クローズされた PR の `ci_pr_<N>_*` データセット、および **72 時間超過**の残留 CI データセットを自動削除します。
5. **[`.github/workflows/daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml)**（毎日 09:00 JST + 手動実行）
   - **Job 1 (`ingest-and-transform-market`, `dbt-runner` WIF)**: [`ingest_jp_appstore_ranking.py`](scripts/ingest_jp_appstore_ranking.py) で日次冪等ロード → `dbt run --target prod --select +fct_jp_appstore_daily_ranking` → `dbt test --target prod --select fct_jp_appstore_daily_ranking` → `dbt snapshot --target prod` → `dbt compile --target prod` 実行後に最新の `manifest.json` を GCS `dbt_artifacts` バケットへアップロード（翌日の Slim CI `--defer` 用ベースライン更新）。
   - **Job 2 (`daily-liveops-report`, `ai-agent-reader` WIF, `if: !cancelled()`)**: [`daily_report_agent.py`](ai_demo/daily_report_agent.py) が `GAME_ID` に応じた鮮度ゲート・ML コンテキスト・KPI 深掘り・日本語日報生成・30日 Artifact 保存・**Step E 多チャネル脱敏アラート通知（[`notifier.py`](ai_demo/notifier.py)：Slack / Discord / Teams / Generic）**を実施し、再現性の高い知見があれば `games/<game_id>/knowledge_base/internal_docs/auto_insights_log.md`（初期テナントは [`auto_insights_log.md`](games/chrono_quest/knowledge_base/internal_docs/auto_insights_log.md)）への Append-Only HITL PR（`peter-evans/create-pull-request@v6`）を自動起票します。
6. **[`.github/workflows/deploy_cloud_run.yml`](.github/workflows/deploy_cloud_run.yml)**（`workflow_dispatch` 手動トリガー専用・最小権限 `contents: read` + `id-token: write`）
   - [`games/registry.yaml`](games/registry.yaml) から対象テナント（`enabled: true`）を検証し、キーレス OIDC（`cloud-run-deployer` SA）で Docker イメージを東京 Artifact Registry へプッシュ後、`liveops-mcp-server`（OIDC IAM 認証・`mcp_server_ingress` 設定可）および `liveops-agent-ui`（IAM 認証・`allUsers` 禁止）をロールアウト更新します。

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

# 2. 静的チェック・フォーマット・SQLFluff・全オフライン単体テスト・提出前ゲートを実行
uv run pre-commit run --all-files
uv run python scripts/pre_review_check.py

# 3. オフライン AI Eval スイート実行（ゼロ API・CI 同一 100% ゲート、reports/eval_report.json & .md を生成）
GCP_PROJECT_ID="ci-dummy-project" uv run python evals/run_eval.py --mode offline --tier full --output-dir reports
# 15 件のコア Smoke ケースのみ高速実行する場合:
GCP_PROJECT_ID="ci-dummy-project" uv run python evals/run_eval.py --mode offline --tier smoke --output-dir reports

# 4. 手動ライブ LLM 回帰評価（任意・実 API キーが必要、低コストな --tier smoke 推奨、デフォルト合格基準 0.85）
GCP_PROJECT_ID="ci-dummy-project" GEMINI_API_KEY="<YOUR_GEMINI_API_KEY>" \
  uv run python evals/run_eval.py --mode live --tier smoke --provider gemini --min-pass-rate 0.85 --output-dir reports
# DeepSeek の場合:
# GCP_PROJECT_ID="ci-dummy-project" DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>" \
#   uv run python evals/run_eval.py --mode live --tier smoke --provider deepseek --min-pass-rate 0.85 --output-dir reports

# 5. ローカル環境変数テンプレートをコピー（.env は gitignored。実キーや本番 ID を絶対にコミットしない）
cp .env.example .env
# .env を編集し GCP_PROJECT_ID / DBT_USER / LLM_PROVIDER / GEMINI_API_KEY 等を設定

# 6. ADC ログインと dbt 構文・dev ビルド検証（GCP_PROJECT_ID を設定済みの場合）
gcloud auth application-default login
export GCP_PROJECT_ID="<YOUR_GCP_PROJECT_ID>"
export DBT_USER="local"

uv run dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project
uv run dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target dev
```

#### Docker Compose・MCP Server によるローカル起動 / Running Locally via Docker Compose & MCP Server

[`docker-compose.yml`](docker-compose.yml) を利用すると、Streamlit Agent UI（`agent-ui`）、独立 MCP サーバー（`--profile mcp`、`:8090/mcp`）、およびオンデマンド dbt 実行環境（`--profile dbt`）をローカル ADC マウント付きで即座に起動できます（Windows で ADC パスを変更する場合は `.env` に `GCLOUD_ADC_DIR=C:/Users/<YOU>/AppData/Roaming/gcloud` を指定してください）：

```bash
# 1. Streamlit Agent UI を http://localhost:8080 で起動（./local_ai_workspace と ADC を自動マウント）
docker compose up agent-ui

# 2. 独立 MCP Server（streamable-http, :8090）を起動し、Agent UI から TOOL_BACKEND=mcp で接続する場合
docker compose --profile mcp up -d mcp-server
TOOL_BACKEND=mcp MCP_SERVER_URL=http://mcp-server:8090/mcp docker compose up agent-ui

# 3. 外部 MCP クライアント（Claude Code / Cursor 等）向けにローカル stdio MCP Server を単体起動する場合
# （設定テンプレートは .mcp.json.example を参照）
GAME_ID="chrono_quest" GCP_PROJECT_ID="<YOUR_GCP_PROJECT_ID>" \
  uv run python -m mcp_server --transport stdio

# 4. Docker Compose 経由でオンデマンド dbt parse / build (--target dev) を実行
docker compose --profile dbt run --rm dbt parse --profiles-dir dbt_project/profiles --project-dir dbt_project
docker compose --profile dbt run --rm dbt build --profiles-dir dbt_project/profiles --project-dir dbt_project --target dev

# 5. Chrono Quest vs Aether Chronicle クロステナント・MCP 隔離テストスイートをローカル実行
uv run pytest -v tests/test_multi_tenant_isolation.py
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

5. **Cloud Run v2 セキュアデプロイ（IAM 認証 + OIDC 保護 MCP + Secret Manager + Scale-to-Zero） / Secure Cloud Run Deployment**:

> 📖 **詳細 Runbook（Terraform `enable_cloud_run = true`・Secret 登録・OIDC デプロイ・`gcloud run services proxy`・アラート通知設定）**: [`docs/cloud_run_deployment.md`](docs/cloud_run_deployment.md)

```bash
# 1. terraform.tfvars で enable_cloud_run = true を指定して Terraform 適用（Artifact Registry / Secret コンテナ / OIDC 保護 MCP / IAM 認証 UI）
terraform -chdir=infra/terraform/games/chrono_quest apply

# 2. 東京リージョン Secret Manager 容器へ LLM API Key バージョンを追加（コード・tfvars へ直書き禁止）
printf "%s" "<YOUR_GEMINI_API_KEY>" | gcloud secrets versions add chrono-quest-gemini-api-key --data-file=- --project="$GCP_PROJECT_ID"
printf "%s" "<YOUR_DEEPSEEK_API_KEY>" | gcloud secrets versions add chrono-quest-deepseek-api-key --data-file=- --project="$GCP_PROJECT_ID"

# 3. GitHub Actions「deploy_cloud_run.yml」を手動実行（OIDC 無鍵ビルド＆ロールアウト、--allow-unauthenticated 禁止）
# 4. ローカルから IAM 認証済みトンネルで UI へ安全アクセス（http://localhost:8080）
gcloud run services proxy liveops-agent-ui --region=asia-northeast1 --project="$GCP_PROJECT_ID" --port=8080
```

---

### 8.3 CI/CD と Slim CI 運用の確認 / Operating CI/CD & Slim CI

| ワークフロー / Workflow | トリガー / Trigger | 主な動作 / Execution Behavior |
| :--- | :--- | :--- |
| [`ci_lint_and_unit.yml`](.github/workflows/ci_lint_and_unit.yml) | PR / Push (`main`) / Manual | `uv sync --frozen --all-groups` → `pre-commit run --all-files` → `pytest -v tests/` → `evals/run_eval.py --mode offline --output-dir reports`（100% 門禁＋14日 Artifact）→ Terraform (`fmt`/`validate`/`tflint`/`checkov`) → `gitleaks` → `docker build` |
| [`eval_live_manual.yml`](.github/workflows/eval_live_manual.yml) | Manual (`workflow_dispatch`) | `uv sync --frozen --only-group agent --no-dev` → `evals/run_eval.py --mode live`（`tier=smoke\|full`, `provider=gemini\|deepseek`, `min_pass_rate=0.85`, 最小権限 `contents: read`）→ `reports/eval_report.*` Artifact 保存＆`$GITHUB_STEP_SUMMARY` 出力 |
| [`ci_dbt_slim.yml`](.github/workflows/ci_dbt_slim.yml) | dbt/SQL/YAML/Registry 変更 PR / Manual | `discover-games` → `dbt-slim-ci`（`dbt-ci` WIF で `manifest.json` 取得し `state:modified+ --defer --exclude tag:raw_mock_seed`、未存在時は全量ビルド）＋ `llm-sql-review`（`LLM_PROVIDER=gemini\|deepseek` で `LLM SQL Governance Review` 投稿） |
| [`ci_dbt_cleanup.yml`](.github/workflows/ci_dbt_cleanup.yml) | PR Close / Daily `03:00 JST` / Manual | `dbt-ci` WIF で `scripts/cleanup_ci_datasets.py` 実行（PR 終了時は `ci_pr_<N>_*`、定時は **72h 超過**の残留 CI データセットを安全削除） |
| [`daily_liveops_report.yml`](.github/workflows/daily_liveops_report.yml) | Daily `09:00 JST` / Manual | Job 1（`dbt-runner`）で市場データ取得・`dbt run/test/snapshot`・`manifest.json` 更新 → Job 2（`ai-agent-reader`）で巡検レポート生成・**Step E アラート通知（Slack/Discord/Teams/Generic）**＆HITL KB PR 起票 |
| [`deploy_cloud_run.yml`](.github/workflows/deploy_cloud_run.yml) | Manual (`workflow_dispatch`) | `games/registry.yaml` 検証 → `cloud-run-deployer` OIDC で東京 Artifact Registry へプッシュ → `liveops-mcp-server`（OIDC IAM 認証）＆`liveops-agent-ui`（IAM 認証）を安全にロールアウト |

---

### 8.4 新規日本区ゲームテナント追加ガイド（路線 A：Terraform 5 ステップ / 路線 B：UI 自助 BYOC） / Onboarding a New JP Game Tenant

> 📖 **詳細 Runbook（路線 A のコピペ手順・路線 B のポップアップ BYOC/KB-only 手順・`aether_chronicle` 有効化記録）**: [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md)

**[JA]** 本プラットフォームは「1 ゲーム ＝ 1 独立 GCP プロジェクト（`asia-northeast1`）」モデルを採用しています。第 2 の検証用テナント **『Aether Chronicle』**（`aether_chronicle`、`enabled: true`・独立 GCP プロジェクト構成＆合成データで疎通検証済み）と同様に、**路線 A（標準企業向け・5 ステップ）**ではコード変更ゼロで統合でき、小規模検証や非エンジニア利用には **路線 B（UI `@st.dialog` による自助 BYOC / KB-only 接続）**も利用できます：

1. **Terraform テナントルート複製＆TFState バケット準備**:
   - [`infra/terraform/games/chrono_quest/`](infra/terraform/games/chrono_quest/)（または [`aether_chronicle/`](infra/terraform/games/aether_chronicle/)）を `infra/terraform/games/<game_id>/` に複製し、`main.tf` / `versions.tf` / `backend.tf` / `terraform.tfvars.example` を更新します（`source = "../../modules/game_project"` を維持）。実プロジェクト作成時は `./infra/scripts/bootstrap_state_bucket.sh --project-id "<NEW_GAME_PROJECT_ID>" --game-id "<game_id>"`（PowerShell 版 `.ps1` も `-GameId` 対応）で `<NEW_GAME_PROJECT_ID>-tfstate` を初期化します。
2. **[`games/registry.yaml`](games/registry.yaml)（まずは `enabled: false`）＆ [`dim_games_seed.csv`](dbt_project/seeds/dim_games_seed.csv) 1:1 同期**:
   - 先に `enabled: false` で [`games/registry.yaml`](games/registry.yaml) に 1 エントリ追記し、[`dbt_project/seeds/dim_games_seed.csv`](dbt_project/seeds/dim_games_seed.csv) に同一メタデータ行を 1:1 同期します（クラウド環境準備前の誤トリガー防止）。
3. **`games/<game_id>/config.yaml` ＆分離ナレッジベース構築**:
   - `games/<game_id>/config.yaml`（`focus_stages` / `alert_thresholds` / `knowledge_base_dir`）と `games/<game_id>/knowledge_base/`（`game_ops_benchmarks.md` + `internal_docs/cs_vip_retention_sop.md` + `auto_insights_log.md`）を作成します。
4. **オフライン全量品質ゲート検証**:
   - `uv run python scripts/pre_review_check.py`、`terraform validate`、`dbt parse --target ci --vars '{"game_id": "<game_id>"}'`、`uv run pytest -v tests/test_multi_tenant_isolation.py`、および `evals/run_eval.py --mode offline` で完全分離と無機密性を検証します（[`aether_chronicle`](games/aether_chronicle/) は本ステップと次ステップの `enabled: true` 有効化・クラウド疎通検証まで完了済み）。
5. **クラウド本番有効化（GitHub Environment Secrets + `terraform apply` + 初回 `prod` ビルド）**:
   - 独立 GCP プロジェクト上で `terraform apply` を実行し、GitHub `Settings → Environments → <game_id>` に `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_WRITER_SERVICE_ACCOUNT`, `GCP_READER_SERVICE_ACCOUNT`, `GCP_CI_SERVICE_ACCOUNT` および LLM キーを登録後、`enabled: true` へ切り替えて初回 `dbt build --target prod --vars '{"game_id": "<game_id>"}'` と `prod/manifest.json` アップロードを実行します。

**[EN]** Under the per-game GCP project isolation architecture (`asia-northeast1`), new Japan-region game tenants (like the reference second tenant **Aether Chronicle** [`aether_chronicle`](games/aether_chronicle/), `enabled: true` with synthetic datasets, or a new title like `star_odyssey`) onboard with zero application-code changes via **Track A (5-step Terraform checklist)** — or lightweight **Track B (UI `@st.dialog` self-service BYOC / KB-only onboarding)** for rapid trials (full copy-pasteable commands in [`docs/multi_game_onboarding.md`](docs/multi_game_onboarding.md)):

1. **Copy Terraform tenant root & bootstrap TFState**: Copy `infra/terraform/games/chrono_quest/` to `infra/terraform/games/<game_id>/` (reusing `../../modules/game_project`); when provisioning GCP, run `./infra/scripts/bootstrap_state_bucket.sh --project-id "<NEW_GAME_PROJECT_ID>" --game-id "<game_id>"` (or `.ps1 -GameId`).
2. **Register in [`games/registry.yaml`](games/registry.yaml) (`enabled: false` first) & sync [`dim_games_seed.csv`](dbt_project/seeds/dim_games_seed.csv)**: Add matching non-sensitive metadata rows 1:1 without triggering unprovisioned cloud CI workflows.
3. **Create `games/<game_id>/config.yaml` & isolated `knowledge_base/`**: Define tenant thresholds, `focus_stages`, benchmarks, VIP SOPs, and `auto_insights_log.md`.
4. **Run full offline validation gates**: Execute `uv run python scripts/pre_review_check.py`, `terraform validate`, `dbt parse --target ci --vars '{"game_id": "<game_id>"}'`, `uv run pytest -v tests/test_multi_tenant_isolation.py`, and offline AI Eval (`aether_chronicle` has already completed both offline validation and cloud activation as a reference synthetic-data tenant).
5. **Activate live GCP environment**: Run `terraform apply`, configure GitHub Environment `<game_id>` secrets (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_WRITER_SERVICE_ACCOUNT`, `GCP_READER_SERVICE_ACCOUNT`, `GCP_CI_SERVICE_ACCOUNT`, LLM keys), flip `enabled: true`, and run the initial `dbt build --target prod --vars '{"game_id": "<game_id>"}'` plus `prod/manifest.json` upload.

---

## License & Governance

本リポジトリ内のすべてのコード・インフラ定義・dbt モデルおよび生成アセットは [`AGENTS.md`](AGENTS.md) に定義されたデータガバナンス・環境分離・セキュリティ・プライバシー規約に準拠しています。
