# LiveOps Agent V2 設計・開発引継ぎアーカイブ（履歴ドキュメント）

> [!NOTE]
> **アーカイブ済みステータス（Archived — All V2 Milestones Merged & Verified）**  
> 本ドキュメントで計画した **V2-1（PR #44：`APP_EDITION` デュアルビュー＋迎合防止プロンプト＆レッドチーム Eval）**、**V2-2（PR #45：BYOC 向けオプション BQML トグル＆2 経路セルフサービス学習）**、**V2-3（PR #46：マルチプロバイダ BYOK・SSRF 対策トランスポート・日次利用上限および 7 日コストランキング）**、およびリリース仕上げ（**PR #47**：Cloud Run 環境変数ドリフト防止＋`httpx` 明示宣言、`main` @ `7e79618` へマージ済み）は、**すべて実装・独立レビューを経て `main` にマージされ、実環境での検証を完了しています**（当時の検証ベースライン：`625 pytest passed`、オフライン AI Eval `31/31 PASS`）。  
> 本ドキュメントは **V2 設計時の履歴アーカイブ** として保持しています。最新の技術全体像は [`README.md`](../README.md)、非エンジニア向けのビジネス活用ガイドは [`docs/business_overview_ja.md`](business_overview_ja.md)、最新のエンジニアリング引継ぎ状況は [`handover.md`](../handover.md) をご参照ください。

本ドキュメントは、`liveops-agent` プラットフォームの V2 着手時点のベースライン、不変のガバナンス規約、および **V2 プロダクト化ロードマップ** を開発セッション間で引き継ぐために作成された設計記録です。

---

## 1. 着手時点のリポジトリ状況とコアアーキテクチャ概要

- **技術スタック**：Python 3.11 (`uv`) + Streamlit 1.68 (`streamlit[auth]`) + BigQuery / BigQuery ML + dbt-bigquery + Terraform (GCP `asia-northeast1`) + MCP Server (`mcp_server/`) + GitHub Actions OIDC。
- **V2 着手前に検証・稼働済みだった機能（`feat/byoc-onboarding-modal-dialog` 時点）**：
  - 2 タイトル独立 GCP プロジェクト分離：`chrono_quest` と `aether_chronicle` の双方が `enabled: true` となり、実行時環境変数 `TENANT_PROJECT_OVERRIDES` により単一のマルチテナント UI からクロスプロジェクト切替に対応（Project ID のハードコードなし）。
  - Google OIDC ログインおよびアカウント単位 RBAC（`ai_demo/auth.py`、`ai_demo/tenant_registry_store.py`、`ai_demo/tenant_config.py`）：`STATIC_TENANT_ACCESS_MODE=admin_only`、GCS には不可逆ハッシュ `uid_<sha256[:16]>` のみを保存し、一般ユーザーの動的テナントではホスト既定 `GCP_PROJECT_ID` へのフォールバックを禁止。ナレッジベース専用モード（KB-only）にも対応。
  - バックグラウンド非同期 Copilot（`ai_demo/background_jobs.py`）：有界スレッドプール＋`@st.fragment(run_every="2s")` によるオンデマンドポーリング＋Cloud Run `session_affinity = true`。
  - ネイティブ `@st.dialog` による高コントラスト BYOC モーダル＋3 セクション構成の `運用・FinOps`（`ai_demo/app.py`、`ai_demo/onboarding_view.py`）。
- **着手時点の自動テストベースライン**：`uv run python scripts/pre_review_check.py` 全件合格（**521 passed**、ハードコードされた GCP Project ID 検出 0 件、Ruff 違反 0 件）、オフライン AI Eval（`evals/run_eval.py --mode offline --tier full`）**29/29 PASS**。

---

## 2. 不変のレッドライン（[`AGENTS.md`](../AGENTS.md) 厳守事項）

1. **`main` / `master` への直接プッシュ禁止**：すべての変更は最新の `main` から意味のある機能ブランチ（`feat/...`、`fix/...`、`docs/...`）を切って進めること。
2. **ハードコード禁止・PII 永続化禁止**：
   - コード、YAML、Terraform、テスト、ドキュメントのいずれにも、実在の GCP Project ID、実メールアドレス、API キー、OAuth シークレットを記載しないこと。
   - GCS の `config.json` やテレメトリ JSONL に平文のメールアドレス・カード番号等の個人情報を残さないこと（`uid_<16hex>` または `mask_pii_data()` によるマスキング後のみ記録）。
3. **Streamlit 1.68 自然な日本語 UI 規約**：
   - 画面上のすべての表示文言を自然な日本語に統一すること（中国語の簡体字や不自然な訳語を残さない）。
   - 非推奨・非安全パラメータ（`use_container_width`、`unsafe_allow_html`）を使用しないこと。
   - すべてのグラフおよびテーブル（`st.echarts_chart`、`st.dataframe`、`st.table`）に `alt=` を明示すること。
4. **循環インポート防止**：
   - Cloud Run コンテナ内で `streamlit run ai_demo/app.py` を実行する際、`/app` が `sys.path` に含まれないケースがあるため、`ai_demo/` 配下のモジュールはパッケージインポート（`from ai_demo import ...`）とモジュール直接インポート（`import ...`）の両方に対応させること。また、`tenant_config.py` のトップレベルで `streamlit` や `auth.py` に依存しないこと。
5. **コミット前の必須品質ゲート（すべて `exit_code == 0`）**：
   ```powershell
   uv run python scripts/pre_review_check.py
   uv run ruff format --check .
   uv run pre-commit run --all-files
   ```
   （`evals/` やプロンプトを変更した場合は `$env:GCP_PROJECT_ID="ci-dummy-project"; uv run python evals/run_eval.py --mode offline --tier full --output-dir reports` を追加実行。`infra/terraform/` を変更した場合は `terraform fmt -check -recursive infra/terraform` と `terraform validate` を追加実行すること。）

---

## 3. V2 段階的実装プラン（3 つの独立 PR に分割して順次検証・マージ）

### PR V2-1：`feat/user-dev-edition-and-anti-sycophancy`（最優先）
1. **ユーザー版（業務向けシンプルビュー）vs. 開発者版（フル機能ビュー）のデュアルビュー**：
   - 環境変数 `APP_EDITION`（`auto` デフォルト | `user` | `developer`）を追加：
     - `auto` モード：OIDC 有効時、一般ユーザーは**ユーザー版**へ、`ADMIN_EMAILS` 管理者は**開発者版**（サイドバーからワンクリックでユーザー版プレビューに切替可能）へ自動振り分け。OIDC 無効時は既存のオフラインテストとの互換性維持のため開発者版を維持。
   - **ユーザー版で非表示にする項目**：
     - 上部タブから `運用・FinOps` を非表示化（`ダッシュボード` と `AI コパイロット` のみに集約）。
     - サイドバーからモデル切替、ReAct/Fast モード選択、`Tool Backend`、`GCP Project` デバッグカードを非表示化。
     - AI 回答エリアの `エージェント思考・ツール実行ログ`（SQL / Tool Trace / 生データ表）および `Trace ID / Tokens` フッターをデフォルト非表示とし、見やすい日本語の業務結論のみを表示。
2. **迎合防止（Anti-Sycophancy）プロンプト強化＆レッドチーム Eval**：
   - `ai_demo/react_liveops_agent.py` と `ai_demo/text_to_sql_demo.py` のシステムプロンプトに厳格な迎合防止ルールを組み込む：
     - 予断や前提を含む誘導的な質問に対しても、まず実データ（BigQuery / KB）で独立検証する。データがユーザーの前提と矛盾する場合は丁寧かつ明確に反証データを示し、誤った前提に同調しない。サンプルや根拠が不十分な場合は必ず `データ不足のため断定できません` と明言する。
     - 重要な要因分析・施策提案は **「根拠データ」** と **「反証・注意点・データ制約」** の両面構成で出力する。
     - 分析推論の温度パラメータを低く固定する（`temperature <= 0.2`）。
   - `evals/datasets/liveops_eval_cases.yaml` に「誤った前提へ誘導する」レッドチームケースを 2 件以上追加し、`evals/run_eval.py --mode offline --tier full` で 100% PASS を確認する。

### PR V2-2：`feat/byoc-bqml-toggle-and-self-service-training`
1. **BYOC テナント向けオプション BQML スイッチ**：
   - `DynamicTenantRecord` に `enable_bqml: bool = True` を追加（既存の `config.json` と後方互換）。
   - 無効時はダッシュボード・エージェント双方で `mart_ml_*` クエリおよび予測カードを完全にスキップし、BigQuery スキャンコストを削減。
2. **ML テーブル未作成時の警告＋2 経路セルフサービス有効化**：
   - BQML が有効にもかかわらず対象プロジェクトに `mart_ml_player_churn_scores` / `mart_ml_kpi_forecast` が存在しない場合、課金に関する注意書きを含めた分かりやすい日本語の警告を表示する：
     - **ルート A（バックグラウンド自動学習）**：課金および書き込みへの同意チェック後、`ai_demo/background_jobs.py` 経由で `scripts/train_and_score_bqml.py` をバックグラウンド実行（`analytics_marts` の `roles/bigquery.dataEditor` 不足時は 1 行の権限付与コマンドを提示）。
     - **ルート B（読み取り専用コンプライアンス利用者向け）**：折りたたみ領域に `project_id` 置換済みの BigQuery ML SQL のワンクリックコピー機能と BigQuery Console 直リンクを提供。

### PR V2-3：`feat/multi-llm-provider-byok-and-quota-guard`
1. **マルチプロバイダ選択（プラットフォーム共有キー＋メモリ限定 BYOK）**：
   - `ai_demo/text_to_sql_demo.py` に OpenAI 互換を含む統一プロバイダレジストリを抽象化（Gemini / DeepSeek / OpenAI / OpenRouter / カスタムエンドポイント）。デフォルトではサーバー側キーが設定済みのプロバイダのみを表示。
   - セッションメモリ限定の BYOK 入力を提供（`st.session_state` のみに保持し、ディスク・GCS・ログには一切保存しない。カスタム `base_url` には `ai_demo/notifier.py` と同等の HTTPS 強制＋SSRF 対策を適用）。
2. **プラットフォーム利用上限（サーキットブレーカー）＆コスト内訳ビュー**：
   - `ai_demo/observability.py` を拡張し、任意の上限環境変数 `DAILY_USER_QUERY_LIMIT`・`DAILY_PLATFORM_LLM_BUDGET_USD` を追加。上限到達時は翌日の自動リセットまたは BYOK への切替を案内。
   - 開発者版 `運用・FinOps` に `game_id` / `actor_id`（ハッシュ化 ID）別の 7 日コストランキング表を追加。

---

## 4. 主要ファイル一覧

- エントリポイント・画面構成：`ai_demo/app.py`
- 認証・OIDC ゲート：`ai_demo/auth.py`
- マルチテナント設定・クロスプロジェクトルーティング：`ai_demo/tenant_config.py`
- 動的テナント永続化・RBAC：`ai_demo/tenant_registry_store.py`
- BYOC 接続ウィザードモーダル：`ai_demo/onboarding_view.py`
- バックグラウンド非同期タスク管理：`ai_demo/background_jobs.py`
- ダッシュボード集計・描画：`ai_demo/dashboard_data.py`、`ai_demo/dashboard_view.py`
- ReAct エージェント & Text-to-SQL：`ai_demo/react_liveops_agent.py`、`ai_demo/text_to_sql_demo.py`
- 可観測性・テレメトリ：`ai_demo/observability.py`
- BQML 学習スクリプト：`scripts/train_and_score_bqml.py`
- 評価スイート・提出前品質ゲート：`evals/datasets/liveops_eval_cases.yaml`、`evals/run_eval.py`、`scripts/pre_review_check.py`
