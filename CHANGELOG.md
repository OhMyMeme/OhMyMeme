# Changelog

本项目使用 Keep a Changelog 结构，版本号遵循语义化版本（0.x 期间 minor 可含破坏性变更）。
更早的流水账见 git 历史。

## [Unreleased]

### Changed

- 开始架构重构：零插件宿主、插件能力模型与扩展点、目录与入口收敛。
  方案见 [docs/architecture-redesign-2026-11.md](docs/architecture-redesign-2026-11.md)。

### Removed

- 历史计划与矩阵文档（`docs/architecture-{review,remediation-plan}-2026-10.md`、
  `docs/plugin-*-plan.md`、`docs/plugin-*-matrix.json`），内容保留在 git 历史。
- 空包 `ohmymeme.cli`、`scripts/merge-dev-to-main.bat`、`src/resources/.gitkeep`。
- 本地未跟踪产物目录（`build/`、`dist/`、`Temp/`、`plugins/*/build/`）。

## [0.6.3]

### Fixed

- 微信导入 helper 的二进制哈希校验与下载地址。
- Telegram WebM→WebP 的循环播放与转换速度（改为有损 q80）。

> 旧 `HISTORY.md` 因历史编码损坏无法直接迁移，0.6.3 之前的明细见 git 历史。
