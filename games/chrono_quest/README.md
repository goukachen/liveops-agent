# Chrono Quest (`chrono_quest`) 租户目录 / Tenant Directory

本目录为多游戏 LiveOps Agent 平台（`liveops-agent`）中首款接入租户游戏 **《Chrono Quest》**（`game_id: chrono_quest`，区域：`asia-northeast1`）的专属配置与知识库占位目录，对应 [`games/registry.yaml`](../registry.yaml) 中的租户登记条目。

## 目录用途与演进规划 / Purpose & Roadmap

- 本目录用于存放 `chrono_quest` 租户的专属业务配置、KPI 基准与领域知识库（后续将在 P1 / P3 阶段从现有共享目录逐步迁入，实现平台核心逻辑与游戏租户配置的解耦）。
- 每个已启用游戏租户在基础设施层均遵循日本区（`asia-northeast1`）「每游戏独立 GCP 项目（Per-Game GCP Project Isolation）」隔离模型。

## 安全与合规红线 / Security & Compliance

- **严禁**在本目录存放任何 GCP Project ID、WIF Provider、Service Account 密钥 JSON、API Key 或其他凭据。
- **严禁**在本目录存放玩家个人敏感信息（PII，如真实邮箱、手机号、支付卡号等）。
- 所有环境敏感配置统一通过 GitHub Environment 与 GCP Secret Manager 在运行时注入。
