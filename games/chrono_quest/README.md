# Chrono Quest (`chrono_quest`) 租户目录 / Tenant Directory

本目录为多游戏 LiveOps Agent 平台（`liveops-agent`）中首款接入租户游戏 **《Chrono Quest》**（`game_id: chrono_quest`，区域：`asia-northeast1`）的专属业务配置与领域知识库目录，对应 [`games/registry.yaml`](../registry.yaml) 中的租户登记条目。

## 目录结构与用途 / Directory Layout & Usage

- [`config.yaml`](config.yaml)：`chrono_quest` 租户的非敏感业务配置（基准币种 `JPY`、时区 `Asia/Tokyo`、重点关卡 `focus_stages`、运营告警阈值 `alert_thresholds`、日本 App Store 竞品关注词 `appstore_watchlist_keywords` 与知识库目录 `knowledge_base_dir`）。
- [`knowledge_base/`](knowledge_base/)：已从 `ai_demo/` 迁入的租户隔离知识库，包含市场 KPI 基准 [`game_ops_benchmarks.md`](knowledge_base/game_ops_benchmarks.md) 与内部文档目录 [`internal_docs/`](knowledge_base/internal_docs/)（`cs_vip_retention_sop.md`、`event_postmortem_limited_gacha.md`、`liveops_roadmap_next_month.md`、`auto_insights_log.md`）。
- 运行时由 [`ai_demo/tenant_config.py`](../../ai_demo/tenant_config.py) 根据 `GAME_ID` 环境变量（缺省回退 `chrono_quest`）动态校验并解析本目录配置与知识库路径；每个已启用游戏租户在基础设施层均遵循日本区（`asia-northeast1`）「每游戏独立 GCP 项目（Per-Game GCP Project Isolation）」隔离模型。

## 安全与合规红线 / Security & Compliance

- **严禁**在本目录（包括 `config.yaml` 与 `knowledge_base/`）存放任何 GCP Project ID、WIF Provider、Service Account 密钥 JSON、API Key 或其他凭据。
- **严禁**在本目录存放玩家个人敏感信息（PII，如真实邮箱、手机号、支付卡号等）。
- 所有环境敏感配置统一通过 GitHub Environment 与 GCP Secret Manager 在运行时注入。
