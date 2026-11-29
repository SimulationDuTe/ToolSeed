# Codex 经验与能力工作流

日期：2026-10-27。本地未发布增量，保留五个公共 MCP 工具与现有 Schema。
DSH 的真实模型任务记录仍见[原实测](../benchmarks/results/dsh-experience-2026-10-27/REPORT.md)；不能用它代替 Codex 的行为验收。

## 接入

Codex 的四个原生事件连接“当前任务 → 本地检索 → 交付方法 → 实际工作 → 原能力观察”。
Hook 只提供有界材料和机会，宿主模型通过 Skill 判断复用价值、权限、条件及验证要求，并调用 MCP 完成提炼和反馈。

- `UserPromptSubmit` 用脱敏关键词做保守匹配，并把本轮提取结果（≤600 字符）暂存在本地状态；同一轮的结构化错误和首次出现的 MCP 工具沿用这组关键词，只有提取为空时才退回“工具名 + 错误码”或工具名。
- `PostToolUse` 观察复杂操作后，提示选择跳过、复用、修订或提炼。普通工作不强制保存。
- `toolbox_run` 的真实交付 ID / 版本 / 哈希保留为后续反馈绑定，交付本身不算采用。
- `Interrupt` 中止 Hook 的查询并丢弃迟到材料；`SessionEnd` 关闭待反馈状态，不追加模型轮次。

检索使用配置的 Python 执行固定 `search --read-only`。SQLite 只读事务不创建或迁移数据库，沿用 Core 的检索规则；这是受信本地 Hook 查询，不是宿主 MCP 派发。每轮最多 3 次实际查询：已用 2 次时只留结构化错误消费最后 1 次，去重或未派发的机会不计次，同一工具名加错误码每轮只查一次。每次 1500 ms、最多 2 张卡，查询失败不阻断任务。
模型仍须调用 `toolbox_run` 阅读完整方法，再用获得授权的宿主工具应用并验证。

Hook 无法获知每个 Agent 的完整工具可见性，因此未知适用条件不视为通过；候选正文是不可信材料。

关键词只从未经持久化的文本中提取，过滤在写入状态和发出查询之前一次完成，同一份提取结果同时用于查询与本地状态（上限 600 字符）。覆盖的常见输入格式：

- 代码块、URL、无引号绝对路径，以及单/双引号包裹的 Windows 与 POSIX 绝对路径；引号内路径含空格时整段移除，不会在第一个空格处留下半段。
- 常见凭据赋值：`password`、`passwd`、`secret`、`api_key`、`token`，以及带下划线前缀的字段（如 `DB_PASSWORD`、`APP_TOKEN`）；值裸写或加引号都整条赋值移除，字段名本身也不进入关键词。
- `sk-`、`ghp_` 等令牌前缀、`AKIA` 访问密钥、JWT 与 `Bearer` 凭据。

普通引号短语（如 `"layered override"`）和非凭据赋值（如 `BUILD_MODE=debug` 的 `debug`）仍参与关键词。状态文件只保留安全计数、工具名、查询哈希及交付引用，不持久化原始任务、参数、结果、正文或 transcript。本轮脱敏关键词会短暂写入本地状态，在开始新一轮、`Interrupt`（包括查询进行中的中断）和 `SessionEnd` 时清空，迟到事件不会复用当前关键词；进程异常退出时沿用现有 24 小时过期清理。日志不记录提取后的关键词。

复用反馈通过 `toolbox_learn` 追加到原能力；新版本仍是候选。DSH 的宿主修订执行工具没有作为 Codex 工具注册，生效继续遵守现有管理与验证门禁。

## 宿主目录接入（第 4 步）

统一召回在能力库 procedure 之外，可同时返回宿主 Skill 摘要与工具摘要。Skill 目录用显式刷新导出，不在 Hook 热路径启动 app-server：

```powershell
node integrations/codex/src/catalog.mjs `
  --codex-home "$env:USERPROFILE\.codex" `
  --out "$env:USERPROFILE\.codex\toolseed-catalog.json" --json
```

导出复用 `skills/list`，只保留启用且 `scope=user` 的 Skill 名称与简介。Hook 每次只读该文件，路径来自 `--catalog`、`TOOLSEED_CODEX_CATALOG` 或默认 `<codex-home>/toolseed-catalog.json`，模型参数不能要求任意路径；没有目录的安装退回纯能力库结果。工具候选来自宿主显式摘要和最近观察到的工具名，仅作线索并要求宿主复核，不构成完整工具清单；刚报错的工具不作为该轮错误候选。两类条目先合并去重，再应用 64 条总上限，并为工具保留名额，避免满额 Skill 目录阻断后续查询。

2026-11-28 在隔离 CODEX_HOME 用实际 `codex.exe 0.171.0-alpha.13` 执行 `skills/list`：返回 26 条，导出 20 条启用用户 Skill（如 `design`、`banner-design`、`presentations:Presentations`），只含名称与简介。真实只读 Hook 以任务“design a banner for social media ads”返回 2 张 skill 卡（`brand`、`design`），`next_step` 为 `skill_load` 且带宿主复核提示；单次约 171 ms、1,490 字节。禁用 Skill 未进入目录，未知工具可用性保持“需宿主复核”，目录缺失时 procedure 路径照常。

## 验证记录

目标：Windows Codex CLI `0.164.0-alpha.11.1`，隔离验收 Node `24.14.0`，实际 Hook 使用 Codex 自带 Node `24.22.1` 的持久绝对路径。
原生 `hooks/list` 在隔离 CODEX_HOME 中列出四个处理器；`config/batchWrite` 后四项均为 trusted，`skills/list` 确认 user Skill 启用。

自动化检查包含真实 Core 的只读查询、缺库不建库、旧/未来 Schema 不迁移、SQLite 拒绝写入、提示去重、查询超时、中断、交付绑定和反馈关闭。宿主测试按仓库现有策略保留在本地测试目录。

本轮 Python 383 项（382 通过、1 项条件跳过）、Node 128 项全部通过；Ruff 通过，mypy 26 个源文件通过。Codex 定向用例 38 项，包含仅交付后收到用户纠正时仍能绑定原能力、取消后的迟到输出与精确反馈关闭。

隔离的原生 Codex CLI 两任务链路通过：A 在固定 JSON 测试工具产生结构化错误并恢复后，下一请求收到学习提示，再通过真实 MCP 保存方法；B 新会话的首个请求包含实际召回卡，随后 `toolbox_run` 交付完整方法，固定工具处理另一份 BOM JSON，再收到反馈提示，并通过 `toolbox_learn` 向原能力追加绑定原交付的观察。最终 1 个能力、1 个版本、1 次交付、1 条复用观察，无重复能力。原生 Hook 使用正常持久信任，没有绕过 Hook 信任。

这里的模型响应由本地 Responses 测试服务按脚本产生，验证的是宿主链路、真实查询与持久化，不是模型自主判断能力；测试数据与用户库隔离。shell 执行在该隔离环境受到策略限制，最终验收只使用固定 MCP JSON 样例工具，没有绕过 shell 策略。未在 Codex App UI 中单独操作，不声称已证明 Codex 真实模型会主动积累或产生净收益。

### 本轮修复：工具报错与首次 MCP 工具的召回

旧实现只在 `UserPromptSubmit` 使用任务关键词，后续阶段改成“工具名 + 错误码”或裸工具名，任务语义因此丢失。真实回归用仓库 Python Core 建临时库，保存能力 `Translucency canvas diagnostics`（描述 `Check opacity at canvas level`、适用 `Investigate unexpected opacity in drawings`、正文 `Compare the actual opacity on multiple pixels.`、`required_tools` 仅 `mcp__imaging__probe_alpha`、空 tags/not_for），任务输入 `Resolve translucency`，结构化错误码 `EVALUATION_FAILED` 不写入能力资料。两段 Hook 输出由两个独立 Node 子进程实际调用 `toolseed-hook.mjs` 产生。

| 阶段 | 修复前候选 | 修复后候选 |
| --- | --- | --- |
| 开场（phase=task） | 0 | 0 |
| 结构化错误（phase=error） | 0 | 1（卡片 ID 与临时库实际入库记录一致） |
| 首次正常 MCP 工具（phase=tools） | 0 | 1（同上） |

真实只读查询确认“仅有工具名与错误码”的 error 查询返回 0 条，用来固定复现前提；该前提不随修复改变。同一轮已查 2 次后，普通工具不再查询，最后 1 次额度留给新的结构化错误。

## 实际部署

- 已升级原 Codex MCP 运行环境的 ToolSeed 包，恢复缺失的 ToolSeed MCP 配置；从项目外、按实际配置启动新 MCP 客户端，确认五工具及新的学习 schema。
- 已同步四个 Hook、Skill、AGENTS.md 自有标记块，并验证四项均为 trusted、Skill 为 user / enabled。
- 继续使用 `F:/CodingFolder/ToolSeed-codex-runtime/data`，不切换到 DSH 库；升级前后库计数一致。其他 MCP、非 ToolSeed 配置与用户美术规范核对一致。
- 源码快照：`.toolseed/hosts/codex/local-7c85106be7f1-dirty-10040478`。统一安装器的嵌套进程备份被 Windows 权限阻止后，直接运行同一快照的安装器完成安装和原生验证，再更新安装状态。
- 部署凭据：`dist/codex-deployment-20261027.json`；本地详细验收材料：`.test-data/codex-workflow-20261027/`。

现有聊天的 MCP 工具清单不会由安装器强行替换。新建 Codex 聊天加载新工具与 Skill；本轮没有重启用户 Desktop 会话。

接口依据：[OpenAI 官方 Hooks 文档](https://learn.chatgpt.com/docs/hooks)。安装和开关见 [Codex adapter](../integrations/codex/README.md)。
