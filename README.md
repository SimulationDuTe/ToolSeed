<!-- mcp-name: io.github.SimulationDuTe/toolseed -->
# ToolSeed

[![quality](https://github.com/SimulationDuTe/ToolSeed/actions/workflows/quality.yml/badge.svg)](https://github.com/SimulationDuTe/ToolSeed/actions/workflows/quality.yml)
[![PyPI](https://img.shields.io/pypi/v/toolseed)](https://pypi.org/project/toolseed/)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![SimulationDuTe/ToolSeed MCP server](https://glama.ai/mcp/servers/SimulationDuTe/ToolSeed/badges/score.svg)](https://glama.ai/mcp/servers/SimulationDuTe/ToolSeed)

<video src="https://raw.githubusercontent.com/SimulationDuTe/ToolSeed/main/docs/toolseed-tutorial-30s-vertical-1080x1920-60fps-v2.mp4" width="360" controls poster="https://raw.githubusercontent.com/SimulationDuTe/ToolSeed/main/docs/screenshots/toolseed-capabilities.png"></video>

> Turn agent experience into reusable capabilities — distill procedures, recall them when relevant, apply, and feed results back. Local MCP server for Codex / DSH.

ToolSeed lets your coding agent remember how it solved something once, and reuse that method next time — instead of rediscovering the same fix from scratch. When the agent finishes a task, it distills the working procedure (when it applies, what to watch out for, how to verify it) into a local capability library. On a later task, the agent recalls the matching procedure, applies it, and feeds the outcome back into the same capability. It ships as a local MCP server for Codex and DSH, with all data stored in a local SQLite library.

**让 Agent 把经验变成能力，在合适的时候用起来。**

把任务中的有效方法、错误教训和工具用法，沉淀为带有适用条件与验证检查的能力。
下一次遇到相关问题，召回已有方法，交给宿主 Agent 应用，再把新经验补回原能力。

**解决问题 → 提炼经验 → 按需召回 → 实际应用 → 反馈改进**

- **有用才留**：由模型判断跳过、复用、修订或创建，避免重复积累。
- **积累方法**：保留怎么做、何时适用、踩过什么坑，以及如何验证。脚本是可选产物。
- **边用边改**：观察回到原能力；方法修订经过验证后再生效。

![ToolSeed 能力面板](docs/screenshots/toolseed-capabilities.png)

## 一个真实的例子

2026-10-27 的两轮真实 DSH 任务跑通了完整闭环：任务 A 里模型修好了一个配置解析器（带显式值语义的有序配置合并），自主把方法沉淀成能力；换一个全新的会话、另一套项目代码做任务 B 时，模型自动召回了这个方法，照着修好了另一处实现，又把使用观察补回原来的能力。两轮外部检查各 10 个案例全部通过，库里始终只有 1 个能力、1 个版本，没有重复积累。完整记录见[实测记录](benchmarks/results/dsh-experience-2026-10-27/REPORT.md)。

## 快速开始

需要 Python 3.11+。

```bash
python -m pip install --upgrade toolseed
```

接入宿主（使用其现有能力库目录；把 `v0.5.0` 换成[最新 release](https://github.com/SimulationDuTe/ToolSeed/releases)的 tag）：

```bash
toolseed update codex --ref v0.5.0
# DSH 用户先完全退出 Desktop
toolseed update dsh --ref v0.5.0
```

选择自己的宿主执行一条命令，完成后新建 Codex 聊天或重新打开 DSH。
首次接入、路径配置与其他 MCP 客户端见 [安装说明](docs/UNIFIED-INSTALL.md)和[使用参考](docs/REFERENCE.md)。

## 已经能做什么

本地 MCP 服务提供五个工具：

| 工具 | 用途 |
| --- | --- |
| `toolbox_search` | 检索已有能力；任务开始、出错或工具变化时主动召回 |
| `toolbox_save` | 保存新的能力（方法、适用条件、验证检查） |
| `toolbox_run` | 取出一个能力，交给宿主 Agent 应用 |
| `toolbox_learn` | 从经验中学习：保存方法、失败教训、工具用法；向原能力追加观察或提出修订 |
| `toolbox_stats` | 查看本地能力库与活动统计 |

提供 Codex / DSH 适配，通过 MCP 交付指引，实际操作与权限检查由宿主完成。

![经验与活动视图](docs/screenshots/toolseed-activity.png)

在两轮真实 DSH 模型任务中，观察到了自主提炼、跨会话召回、实际采用与反馈回流。
项目目前为 **Alpha**；案例与支持范围见[实测记录](benchmarks/results/dsh-experience-2026-10-27/REPORT.md)和
[Alpha 状态](docs/ALPHA-STATUS.md)。

## 目前的边界

- **Alpha**：机制已跑通且复用已发生，但净收益尚未被证明；不要把它当成已验证的生产力工具。
- **只支持 Codex / DSH**，其他宿主暂未适配。
- 实测范围是隔离的真实 DSH headless 任务，不是 Desktop UI 会话验收；样本还小，不能证明普遍成功率。

## 了解更多

- [经验学习](docs/EXPERIENCE-LEARNING.md) · [主动召回](docs/PROACTIVE-RECALL.md) · [复用与修订](docs/REUSE-UPDATES.md)
- [接口与开发参考](docs/REFERENCE.md) · [完整升级](docs/FULL-UPDATE.md)
- [宣传演示素材](DEMO.md) · [版本发布](https://github.com/SimulationDuTe/ToolSeed/releases) · [PyPI](https://pypi.org/project/toolseed/)

## 参与贡献

欢迎提 [Issue](https://github.com/SimulationDuTe/ToolSeed/issues) 或 [PR](https://github.com/SimulationDuTe/ToolSeed/pulls)：先看 [Alpha 状态](docs/ALPHA-STATUS.md)了解当前范围，Bug 请附上复现步骤和日志。

## 许可证

[MIT](LICENSE)

---

如果这个项目对你有帮助，欢迎点个 Star ⭐。
