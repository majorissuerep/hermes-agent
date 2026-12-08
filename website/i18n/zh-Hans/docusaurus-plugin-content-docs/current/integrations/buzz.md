---
sidebar_position: 4
title: "Buzz 集成"
description: "将 Hermes Agent 连接到 Buzz（Block 基于 Nostr 的人机协作工作区）"
---

# Buzz 集成

[Buzz](https://github.com/block/buzz) 是 Block 开源、可自托管的工作区，人类和 AI agent 共享同一批频道。它构建在 Nostr 之上：每条消息都是你自己中继上的签名事件，每个参与者——无论人类还是 agent——都是一个密钥对。

Hermes 通过原生网关平台加入 Buzz。

## 原生网关平台

内置的 `buzz` 平台插件让 Buzz 成为普通的 Hermes 消息平台——频道、私信、提及门控、话题回复、表情回应、图片和 cron 投递（`deliver=buzz`），同时保留 Hermes 自己的审批、记忆和会话管理。入站通过持久的 NIP-42 认证 Nostr WebSocket（无依赖 BIP-340 签名）到达，自动兜底到 CLI 轮询；出站通过 `buzz` CLI。

```bash
hermes gateway setup   # 选择 Buzz
```

完整配置参考（环境变量、config.yaml、传输模式、访问控制）：**[消息平台 → Buzz](../user-guide/messaging/buzz.md)**

请为适配器使用专用的 Nostr 密钥对。适配器会对 relay+pubkey 组合加作用域锁，因此两个 Hermes profile 不会意外驱动同一个 Buzz 身份。

## 致谢

Buzz 集成由社区共同构建：@rob-coco（平台适配器）、@ScaleLeanChris（Nostr WebSocket 传输 + NIP-42/BIP-340 签名）、@jethac（多 agent 验证）。
