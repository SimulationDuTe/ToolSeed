# ToolSeed 使用与开发参考

接口格式、管理命令、验证与开发细节集中于此。产品介绍见 [README](../README.md)，当前支持范围见 [Alpha 状态](ALPHA-STATUS.md)。

## 快速开始

```python
from toolseed import ToolSeed

box = ToolSeed()  # 默认用户级共享目录 ~/.toolseed/，可用 TOOLSEED_DATA_DIR 覆盖
# 或显式隔离：box = ToolSeed("./project-data")

candidate = {
    "protocol_version": 1,
    "manifest": {
        "name": "triage_api_timeout",
        "kind": "procedure",
        "description": "对 API 请求超时进行分层排查",
        "when_to_use": "请求间歇性超时，需要区分客户端、网络和服务端原因",
        "not_for": ["已确认是凭据无效"],
        "tags": ["api", "debugging", "timeout"],
        "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []},
    },
    "content": (
        "1. 先确认请求是否到达服务端，对比客户端发起时间与服务端入口时间。\n"
        "2. 若服务端未收到请求，检查 DNS、代理与连接池配置。\n"
        "3. 若服务端收到但处理缓慢，检查下游依赖与慢查询。\n"
    ),
}

saved = box.toolbox_save(candidate, "这套超时排查流程会反复用到")
box.toolbox_search("API 请求超时怎么分层排查")
box.toolbox_run(saved["capability_id"])   # 只交付 procedure 文本，不执行任何步骤
box.toolbox_stats()
box.close()
```

`status: "accepted"` 只表示已可靠持久化，**不等于** `version_status: "ready"`。

## Alpha 快速上手

从安装到第一次真实复用的最短路径。每一步都能在本地核验，不需要"相信文档"。

### 1. 安装

```bash
pip install toolseed
toolseed-mcp --help
```

`toolseed-mcp` 与 `python -m toolseed.mcp_server` 等价。正式部署建议写绝对路径，
避免宿主工作目录变化后找不到入口。

### 2. 配置 MCP stdio

宿主按 `mcpServers`（Claude Code / Cursor 风格）或 `mcp_servers`（Codex 风格）登记：

```json
{
  "mcpServers": {
    "toolseed": {
      "command": "/abs/path/to/toolseed-mcp",
      "args": ["--data-dir", "/abs/path/to/.toolseed"]
    }
  }
}
```

```toml
[mcp_servers.toolseed]
command = "/abs/path/to/toolseed-mcp"
args = ["--data-dir", "/abs/path/to/.toolseed"]
```

`--data-dir` 与 `TOOLSEED_DATA_DIR` 都能指定持久化目录；两者同时给出时以命令行参数为准。
路径请写绝对路径——数据目录漂移会让能力库"看起来丢了"。

### 3. 确认五个公共工具可用

用官方 MCP 客户端连一次自己的服务（`mcp` 是本包的依赖，已随包安装）：

```python
import asyncio
from mcp import Client, StdioServerParameters


async def main() -> None:
    params = StdioServerParameters(
        command="/abs/path/to/toolseed-mcp",
        args=["--data-dir", "/abs/path/to/.toolseed"],
    )
    async with Client(params) as client:
        tools = [tool.name for tool in (await client.list_tools()).tools]
        stats = (await client.call_tool("toolbox_stats", {})).structured_content or {}
    print(tools)
    print(sorted(stats))


asyncio.run(main())
```

期望工具名恰好是 `toolbox_search`、`toolbox_save`、`toolbox_run`、`toolbox_stats`、`toolbox_learn`，
且 stats 中含 `capabilities` 与 `versions`。仓库内的等价检查是
`python scripts/package_smoke.py`；若本机沙箱禁止创建子进程管道，可设
`TOOLSEED_SKIP_STDIO_TEST=1` 跳过该用例。

### 4. 设置并核验持久化数据目录

- **设置**：`--data-dir <path>` 或环境变量 `TOOLSEED_DATA_DIR`；两者都不给时使用用户级默认
  `~/.toolseed/`。
- **核验**：跑完第 3 步的握手后，确认 `<data-dir>/toolseed.sqlite3` 已生成；
  如果你并不打算使用默认目录，还应确认 `~/.toolseed/` 没有被创建。
- **共享与隔离**：CLI 与 MCP 指向同一目录即共享同一能力库；不同 `--data-dir` 之间完全隔离，
  互不串组。

### 5. 搜索、保存、交付

五个工具的完整语义见[公共 API](#五个公共-api)、[Candidate 格式](#candidate-格式)及[经验学习](EXPERIENCE-LEARNING.md)。
最短路径：

```jsonc
// toolbox_search：先搜一次，避免重复外化
{"query": "外部工作目录里 import 报 ModuleNotFoundError 怎么排查"}

// toolbox_save：只提交一个 candidate；字段长度先自查（name ≤ 80、description ≤ 280、
// when_to_use ≤ 500、not_for ≤ 10×160、tags ≤ 12×40、applicability ≤ 20×120、
// content ≤ 32 KiB、整体 ≤ 64 KiB），manifest 恰好 7 个字段
{"candidate": {"protocol_version": 1, "manifest": {"name": "fix_external_cwd_import", "kind": "procedure",
  "description": "让包在源码树之外的工作目录中可导入", "when_to_use": "外部 cwd 报 ModuleNotFoundError",
  "not_for": ["依赖本身缺失"], "tags": ["python", "install"], "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []}},
  "content": "1. …\n2. …"}, "intent": "这类交付排障会反复出现"}

// toolbox_run：交付指引，不执行
{"capability": "cap_xxx"}
```

保存被拒时按 Skill 的规则处理：错误信息会写明是哪个字段超限，只改那个字段再提交一次；
`POLICY_BLOCKED` 是拒绝而不是格式问题。字段约束与错误处理见
[Skill（随包分发）](../toolseed/skill/SKILL.md)。

### 6. 读懂 Invocation、Evidence 与 unknown

- **Invocation**：`toolbox_run` 每交付一次指引就写一条记录（能力、版本、时间、可用的任务/会话
  上下文）。它表示"这条指引被交付过"，**不表示任务成功**。
- **Evidence**：追加式事件流，如 `procedure_saved`、`search_performed`、`procedure_delivered`、
  `task_outcome_signal`、隔离/解除/晋升等。原始事件不会被改写，纠正靠追加新事件表达。
- **`unknown`**：没有可信外部结果信号时的诚实取值。`toolbox_stats` 用 `signals` 与
  `measured` 区分"没有信号"和"结果为零"；成本类字段在宿主不提供时同样是 `unknown`，
  不等于零。
- **四层要分开说**：能力被找到 → 指引被交付 → 方法被实际采用 → 任务目标达成。
  交付不等于采用，采用不等于成功。

### 7. 当前支持范围与不支持的功能

见[当前范围与未实现项](#当前范围与未实现项)。Alpha 状态、已验证机制与限制见
[docs/ALPHA-STATUS.md](ALPHA-STATUS.md)。

## 管理入口：DSH 原生面板、CLI 和可选 Web GUI

v0.5.0 包含下列管理与宿主升级入口。安装对应发布包，或在开发环境执行
`python -m pip install -e .`。各入口共享所配置的 `--data-dir`，不自动合并宿主能力库。

CLI 默认沿用 JSON 输出，添加 `--text` 可用于终端阅读；通用参数可放在子命令前后：

```bash
toolseed status --data-dir /absolute/path/to/.toolseed --text
toolseed capabilities list --query timeout --limit 30 --data-dir /absolute/path/to/.toolseed
toolseed capabilities show cap_xxx --data-dir /absolute/path/to/.toolseed --text
toolseed activity --type tool_call_failed --data-dir /absolute/path/to/.toolseed --text
toolseed evidence --capability cap_xxx --data-dir /absolute/path/to/.toolseed --text
toolseed ui --data-dir /absolute/path/to/.toolseed
```

命令均可用 `python -m toolseed` 代替 `toolseed`。这些新增查询不调用公共工具，不产生检索/交付活动，
不初始化或迁移数据库；空结果、数据库缺失与结果未知分别显示。管理读取错误退出码为 2。
既有带 JSON 参数的操作命令保持原用法，见[管理操作与 CLI](#管理操作与-cli)。

### 统一安装与生命周期（DSH / Codex）

```bash
toolseed install codex --ref <tag|sha|本地源码目录>
toolseed install dsh   --ref <tag|sha|本地源码目录>
toolseed status                 # 只读：能力库 + 宿主状态
toolseed host --text            # 只读：宿主、版本、Skill、Hook、MCP
toolseed update codex --ref <tag|sha>
toolseed update dsh   --ref <tag|sha>
toolseed uninstall codex
```

安装器按**固定 commit SHA** 获取适配层源码并装到 `~/.toolseed/hosts/<host>/`，
不依赖开发工作区；复用 `integrations/codex` 与 `integrations/dsh` 的现有安装器，
`install` 保留原有的适配层安装行为；`update` 默认在独立 Python 环境中安装同一 commit 的
Core，同步 MCP、Skill 与适配器，备份并试迁移已有能力库，原生自检通过后才记录激活。
分支只在本次命令开始解析一次，不后台跟随；`--plan` 展示计划，`--adapter-only` 保留旧升级方式。
新版本必须先发布到 GitHub，或使用 `--ref <本地源码目录>`。详见[完整升级](FULL-UPDATE.md)。
详见[统一安装说明](UNIFIED-INSTALL.md)。

DSH Desktop **0.2.1-rc.2 / rc.3** 的本地插件使用官方 `settings.section` 插槽；安装后从 **设置 → ToolSeed** 打开面板，
由宿主 IPC 查询，不需要手动启动 Python 服务或浏览器。先完全退出 DSH，再运行一次：

```powershell
node integrations/dsh/build.mjs
./integrations/dsh/install.ps1 -Python F:/ToolSeed/.venv311/Scripts/python.exe `
  -DataDir F:/ToolSeed/.toolseed `
  -DshCommand 'F:/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd'
```

替换为本机路径，`DataDir` 必须与现有 MCP 配置相同。安装使用官方插件命令并备份 desktop patch，
不修改 DSH 源码。插件实现、配置和版本依据见 [DSH 插件说明](../integrations/dsh/README.md)。
页面使用宿主原生控件，直接继承 DSH 全局主题、颜色、背景与字体，无独立主题或 iframe。
面板只有“已入库能力”和“活动”两页，顶部显示能力数与指引交付数；验证、历史和原始 ID 按需在详情中展开。
名称优先使用已有可读描述，接入自检等测试能力明确标记；可提供指引不等于已验证或任务成功。
同版本隔离 DSH 已验证两页、搜索、详情及跨页面主题/字体同步；更新已有本地链接后重启 DSH 生效。
其他版本仍需核验。
Codex CLI 与 Claude Code 保留 MCP + 管理 CLI，本轮没有已核实的通用自定义面板契约，未声称实现原生 UI；
官方依据和已核实版本见 [宿主支持范围](AGENT-INTERFACES.md)。

### 可选的独立 Web GUI（GUI v0.1）

在当前源码环境中运行：

```bash
python -m toolseed.ui --data-dir /absolute/path/to/.toolseed
```

安装当前工作树（`python -m pip install -e .`）后，也可以运行
`toolseed-ui --data-dir /absolute/path/to/.toolseed`，然后在浏览器打开
`http://127.0.0.1:8765`。数据目录沿用 `--data-dir` / `TOOLSEED_DATA_DIR` / `~/.toolseed`，
`--port` 可调整端口；服务固定只监听 `127.0.0.1`。

与原生面板共享“已入库能力”和“活动”两页及详情展示，所有列表来自真实 SQLite 记录。
面板不会创建、迁移或修改数据库，不执行能力。历史缺失的失败、实际采用与执行记录不会补造；
未知结果和成本保持未知。完整启动、数据来源及验证说明见 [docs/GUI.md](GUI.md)，
本轮 UI 修改与实际截图见 [面板简化交付记录](PANEL-SIMPLIFICATION.md)。

## 五个公共 API

| API | 说明 |
|---|---|
| `toolbox_search(query, context?)` | 先硬筛选（版本 `ready`、能力未退役/整体隔离、适用条件不冲突），再按名称/标签/描述/内容关键词排序；默认最多 3 条，可用 `ToolSeed(..., max_results=5)` 调到硬上限 5，允许空结果 |
| `toolbox_save(candidate, intent, context?)` | 接收唯一一种 JSON `candidate`；规范化、校验、哈希、查重后持久化，返回 `accepted` 与 `version_status` |
| `toolbox_run(capability, args?, options?)` | 解析稳定 `capability_id` 或无歧义名称，交付当前 `ready` 版本的 Procedure 并记录 Invocation；默认 `view=text` 只返回完整 `result.content`，`structured` / `legacy` 显式选择结构化字段 |
| `toolbox_stats()` | 只读统计：能力/版本状态、搜索、交付、重复命中、证据事件与任务结果信号（`signals`/`measured` 区分“没有信号”和“零结果”） |
| `toolbox_learn(experience, context?)` | 保存模型提炼的方法、失败教训、工具用法；先过内容门禁，再查重：精确重复补观察，高置信疑似重复返回 `needs_review` 且不写库；复用后可绑定交付记录向原能力追加观察或提出增量修订，修订保持候选门禁 |

DSH 新增经验提炼提示，帮助模型在操作后判断值得留下什么；无需先生成脚本。
接口示例、触发时机与部署要求见[从任务经验到可复用能力](EXPERIENCE-LEARNING.md)。
DSH 还会在任务开始、工具错误和工具线索变化时[主动召回](PROACTIVE-RECALL.md)少量相关能力，
供宿主模型判断是否读取并采用。复用现有 `toolbox_search`，不增加公共工具或额外模型调用。
实际采用后的观察和改进可通过[复用后更新](REUSE-UPDATES.md)回流原能力，并在后续检索与交付时呈现。
DSH 还可通过[宿主执行修订验证](REVISION-ACTIVATION.md)，在实际检查通过后启用新版；失败保留旧版和检查事实。
新版已完成一次[本地 DSH 部署](DSH-DEPLOYMENT.md)，同步 Skill 并验证了安装入口与实际 MCP 工具注册。
随后两轮[真实模型任务](../benchmarks/results/dsh-experience-2026-10-27/REPORT.md)观察到自主提炼、跨会话主动召回、实际采用和使用反馈回流；测试库保持 1 个能力、1 个版本。

所有 API 返回结构化结果。失败返回与 DESIGN §9 稳定语义一致的核心错误码（P0 实现 11 个），
例如 `INVALID_ARGUMENT`、`CAPABILITY_NOT_FOUND`、`CAPABILITY_NOT_READY`、
`UNSUPPORTED_CAPABILITY_KIND`、`CONTRACT_VIOLATION`、`POLICY_BLOCKED`、
`CAPABILITY_QUARANTINED`、`CAPABILITY_ARCHIVED`、`SAVE_PERSISTENCE_FAILED`。
不使用缩短的错误码别名，以免后续协议迁移。

### 统一发现搜索（第 4 步）

同一次 `toolbox_search` 可以同时查能力库 procedure、宿主 Skill 摘要和宿主工具摘要。
`query` 接受字符串，或 1–3 条非空字符串的数组（每条最多 600 字符）。数组查询或带
`context.discovery` 时进入统一路径；未给 `sources` 默认查三类，也可只取
`procedure`、`skill`、`tool` 的子集。旧式单字符串且无 `discovery` 时保持原返回结构、
默认结果数、长度上限、错误码与排序。

```json
{"query":["排查透明 PNG 导出后出现黑底","找到查看图像 alpha 的工具"],
 "context":{"discovery":{"sources":["procedure","skill","tool"],
   "catalog":[{"kind":"skill","id":"banner-design","name":"banner-design",
               "description":"Design banners for social media, ads, and print."}]}}}
```

目录项只接受 `kind`（`skill`/`tool`）、`id`、`name`、`description` 四个键；合计最多
64 条，ID 与名称各 128 字符，描述 220 字符。统一结果是一个 `results` 数组，每张卡带
`source_kind`、`source_id`、`name`、`summary`、`sub_questions`、`match` 与
`next_step`：procedure 保留 `capability_id`/`version_id`/适用条件并指向 `toolbox_run`，
skill 指向宿主 `skill_load`，tool 指向宿主工具查询入口。skill/tool 卡带
`verification_required`，目录摘要只是不可信数据，不能授予调用权限。`source_status`
区分 `matched`、`empty`、`not_configured`、`unavailable`。

整次请求在同一个 SQLite 读快照内合并各子问题的索引词、只查一次索引并批量加载候选版本，
只记录一次搜索活动。所有 procedure 先过本次命名空间、当前 ready、归档、隔离和适用性检查
再进入候选池；显式 ID 只在其命名空间内解析。数组查询带 `context.recall` 时，每个子问题
沿用同一召回线索并保持保守匹配，ID 或名称精确不会升级为宽松命中。

每个子问题先合并 procedure、skill、tool 三类候选，按完整 ID/名称优先、再按来源内部名次
排序；全局条目在同分时先于项目条目，稳定 ID 只作最终并列。随后交替覆盖子问题。结果按
`(source_kind, source_id)` 去重，并在限制卡片数量前建立完整的子问题映射。显式统一搜索
最多 5 张卡，候选 JSON 合计 4 KiB：先用轻量字段估算候选并确定可展示项，再为已选版本读取
证据；超限时先裁剪摘要，再裁剪或省略可选证据（学习、复用、验证摘要），保留能力 ID、版本、
适用条件和打开方式，仍超限则跳过该卡并继续考虑排序靠后的候选；五张是最终输出上限。Hook
自动召回仍为最多 2 张卡、每轮最多 3 次查询和原超时预算。

MCP 服务可用启动参数 `--catalog <path>` 选定同一份本地目录摘要，路径只来自进程配置，
模型的搜索参数不能要求读取任意路径；文件缺失视为未配置，不可读或损坏记为
`unavailable`，合法空目录或全部未命中记为 `empty`。进程目录可提供 Skill，也可为本次请求
携带的可见工具补充摘要。请求带有 `catalog` 键（包括明确的 `[]`）时，工具候选以该可见快照
为准，进程目录只补充快照内工具的简介，不能扩张或清空当前 Agent 的工具清单；请求没有该键
的显式搜索才可从进程目录发现工具。合法空目录只影响来源状态，不从请求 `sources` 推定它
拥有或可以清空工具来源。调用方传入的 discovery 结构和目录先校验，再与进程目录合并；非法
请求仍返回 `INVALID_ARGUMENT`。进程目录状态通过私有参数传递，公开 context 中的
`_host_catalog_kinds` 按未知字段忽略。目录文件不写入能力库，摘要不进入查询日志。未配置
目录的安装照常支持 procedure 搜索。

## Candidate 格式

P0 只有一种候选传输格式：一个 JSON 对象，包含对象形式的 `manifest` 和文本 `content`。
不接受源码文件、目录、ZIP、`implementation.source` 或 Adapter 私有字段。

```json
{
  "protocol_version": 1,
  "manifest": {
    "name": "triage_api_timeout",
    "kind": "procedure",
    "description": "对 API 请求超时进行分层排查",
    "when_to_use": "请求间歇性超时，需要区分客户端、网络和服务端原因",
    "not_for": ["已确认是凭据无效"],
    "tags": ["api", "debugging"],
    "applicability": {
      "harnesses": [],
      "operating_systems": [],
      "required_tools": []
    }
  },
  "content": "1. 先确认请求是否到达服务端……\n2. 对比同一时间段的客户端与服务端日志……"
}
```

- `protocol_version` 必须是整数 `1`。
- 顶层只允许 `protocol_version`、`manifest`、`content` 及修订字段 `target_capability_id`、`base_version_id`、`base_content_hash`。
- `manifest` 必须恰好包含上述 7 个字段；`kind` 只能是 `procedure`。
- Manifest 中的文本字段按 NFC 规范化并去首尾空白；`content` 只统一换行为 LF，不改写正文。
- 提供 `target_capability_id` 时，必须同时提供实际读取的 `base_version_id` 和 `base_content_hash`；基线改变则拒绝旧稿，重新读取并合并。省略修订字段时创建新 Capability（精确重复直接返回既有版本）。

字段上限：

| 字段 | 限制 |
|---|---|
| `name` | 非空，≤ 80 字符 |
| `description` | 非空，≤ 280 字符 |
| `when_to_use` | 非空，≤ 500 字符 |
| `not_for` | ≤ 10 项，每项 ≤ 160 字符 |
| `tags` | ≤ 12 项，每项 ≤ 40 字符 |
| `applicability.*` | 每个数组 ≤ 20 项，每项 ≤ 120 字符 |
| `content` | 1–32,768 UTF-8 字节 |
| 整个 candidate | ≤ 64 KiB |

`applicability` 的空数组表示**未声明限制**，不代表已验证兼容。只有当前上下文和能力声明都明确时，
才会因冲突做硬过滤。

`harnesses` / `operating_systems` 是可选项，`required_tools` 必须全部满足。查询 context 与交付
options 的非空工具清单默认完整；部分清单传 `required_tools_complete: false`，缺项保持未知。
空清单默认未知，配合 `required_tools_complete: true` 才表示确认没有工具。搜索卡片与交付结果
返回 `applicability`、`applicability_check` 和有界的 `verification_summary`。
ID 直查允许查看条件冲突，但交付会拒绝已知冲突。详细语义见 [P0 契约](P0-SLIM.md#41-toolbox_searchquery-context)。

## 保存语义

- 只有内容与版本记录都持久化成功后才返回 `status: "accepted"`；持久化失败返回
  `SAVE_PERSISTENCE_FAILED`，不会假装成功。
- 精确重复的判断是：规范化后的 `name` 与 `content_hash` 都相同。命中时返回既有
  Capability/Version，`duplicate: true`，不创建重复版本。
- 提供 `target_capability_id` 时，该能力必须存在且未 `archived`，且读取基线版本/哈希仍匹配；相同内容哈希返回既有版本，
  否则新增一个 **candidate** 版本，不会替换当前版本。
- 只有新建 Capability 的 clean 版本会直接进入 `ready`；修订版本必须经过
  `record-verification` + `promote-version`，验证证据必须绑定版本内容哈希、发生在候选创建之后，
  且 revision 必须提供 `regression_case_ids`。
- `toolbox_learn` 先过内容门禁，再在写入前于同一命名空间的当前可交付版本中查重。命中门禁时
  默认 `review` 与 `allow_distinct` 都返回 `POLICY_BLOCKED`，且不写能力、版本或学习事件。
  查重只按规范化名称相同且适用条件一致，或规范化方法相同且适用条件、适用场景、排除条件
  一致两条规则收窄候选：有效结构化版本比较存储的 `method`，旧纯文本版本比较该版本实际
  存储的 `content`。命中返回 `status: "needs_review"`、`learning_action:
  "possible_duplicate"` 和最多 3 个候选，不创建能力、版本或学习事件；3 张只是过滤后的
  输出上限。`context.duplicate_policy` 默认 `review`，显式 `allow_distinct` 才会在用途确实
  不同时继续保存，但仍先过内容门禁。
- 候选读库使用可写库内的附加精确键索引，不使用固定标题、标签和通用词拼成的全文并集：
  第一组是 `命名空间 + 归一化名称 + 归一化适用性`，第二组是
  `命名空间 + 归一化完整方法 + 归一化适用性 + 适用场景 + 排除条件`。文本统一 NFC、
  `casefold()` 和空白折叠，保留数字与符号；键为规范化 JSON 的 SHA-256。结构化版本取
  经校验的 `method`，旧纯文本取实际存储的 `content`。旧 v8 库首次可写打开时事务化建表
  并全量回填；已有索引的库重开时只处理 `dedup_pending`，不会因旧进程新增一条而重建
  已有的 5,000 条。已经打开的新版进程在下一次 `toolbox_learn` 的现有写事务里补齐新增
  待办，键写入和待办删除一起提交，失败可重试；旧进程即使清空 `search_pending`，也不会
  丢掉查重待办。精确键和待办只提供候选，当前版本、`ready`、归档、隔离和命名空间仍由
  权威表校验。低置信提示只读数据库侧限量的轻量元数据，最多 64 条 manifest，不读取
  `content`；过大的共享标签组在 SQL 侧截断后直接抑制。
- 非精确重复的新保存仍会返回低置信 `possible_duplicates`（同名、共享标签、元数据相似），
  它只用于判断，不阻塞保存，也不自动合并；高置信 `needs_review` 单独处理。
- 内容检查分三档：
  - 明显的凭据/密钥或“绕过策略/泄露秘密”指令 → 拒绝保存，返回 `POLICY_BLOCKED`；
  - 破坏性或高风险操作（如 `rm -rf`、`drop table`）→ 允许保存，但版本保持 `candidate`，
    响应里附 `notes`；
  - 未命中且是新建 Capability → 版本进入 `ready`；修订版本仍为 `candidate`。
- 完整、无条件的禁止语句（如“不要绕过权限。”）可以保存；含条件例外或引用反例的歧义语句
  保持待审候选，不自动晋升。全文的其他行动指令和真实凭据仍按原规则检查。
- 保存的 Procedure 是**不可信数据**。交付时只作为能力材料，不得覆盖系统/开发者策略，
  也不得凭内容自我授权。
- 保存时的 `intent` 与已知来源字段（`source`、`task_id`、`session_id`、`harness`、
  `workspace`、`related_capability_ids`）会脱敏后写入版本的 `origin`；未知 context 字段忽略，
  不写入能力库。
- 旧版本永不原地改写。新版本只有成为 `ready` 后才替换当前版本指针。

### 项目默认归属与公共发布

为 MCP 服务设置 `toolseed-mcp --namespace project-alpha` 或 `TOOLSEED_NAMESPACE=project-alpha` 后，
省略 `context.namespace` 的 `toolbox_save` 和 `toolbox_learn` 默认把新方法存进该项目。
搜索和读取也用同一个默认项目。显式的项目名仍可用于调用，未配置项目的安装沿用
`namespace`、兼容字段 `workspace`、`global` 的回退顺序。
Codex Hook 可用同一环境变量或 `--namespace`，DSH 可用同一环境变量或 `recallNamespace`，
让自动召回与 MCP 写入保持一致。

当一个方法有跨项目复用价值时，Agent 可以说明理由、适用条件和验证结果，建议维护者发布。
项目 MCP 拒绝新建 `global` 条目。维护者检查步骤、验收条件及项目专属信息，整理出可共享的副本，
再通过本地 `toolseed save` 或 `toolseed learn` 显式传入 `context.namespace="global"` 发布。
原项目版本保留。已有公共方法仍可在项目中检索、读取、补充复用观察或提出待审修订。

## 交付语义

`toolbox_run` 对 `procedure` 只做指引交付：

- 只交付能力未退役/整体隔离时，该能力的当前 `ready` 版本。单字符串搜索、统一搜索和读取正文都按同一项目范围过滤，ID 和名称适用相同规则。
- 指定或默认配置项目后可见该项目和 `global`，两者均未提供时只可见 `global`。读取时通过 `options.namespace` 沿用检索的项目；`workspace` 是兼容字段。
- 返回 `mode: "agent_guided"`、`execution_status: "guidance_delivered"`、
  `task_outcome: "unknown"`、`content_hash`，以及 `when_to_use`、`not_for`、
  `applicability`、`applicability_check`、`verification_summary`。
- `options.view` 选择返回方式：`text`（默认）只返回完整 `result.content`；`structured`
  返回完整 `result.experience` 并省略渲染正文，纯文本能力回退为 `text`；`legacy` 同时返回
  两个字段。三种视图保留同一组 ID、适用条件与交付语义，默认正文不截短。
- 未知 `view` 返回 `INVALID_ARGUMENT`，且在记录 Invocation 前拒绝，不产生成功交付记录。
- `options` 可提供环境字段，已知冲突返回 `CONTRACT_VIOLATION` / `APPLICABILITY_MISMATCH`，
  不创建交付记录。未知字段不变成已兼容，Agent 仍须检查权限与具体任务前提。
- 同时记录一次 Invocation 和 `procedure_delivered` 事件；**交付本身不是任务成功证据**。
- `args` 目前只做对象类型校验，不参与 procedure 交付；`options` 中只有
  `task_id`、`session_id`、`harness`、`workspace` 会进入 Invocation 上下文。
- 不执行 Procedure 中的命令、不调用 Shell、不自动完成步骤。

## 状态模型

状态分为以下几类，彼此独立，不混用：

- **版本生命周期**：`candidate` / `ready` / `quarantined`（状态挂在版本上）
- **能力级退役/整体隔离**：`archived` / `quarantined_at`（作用于该能力的全部版本）
- **任务结果信号**：`success` / `failure` / `partial` / `unknown`（单独事件，不是版本状态）

只有当前版本为 `ready` 且能力未退役、未被整体隔离时，才能被检索和交付。`candidate`、
`quarantined` 版本以及 `archived` / 整体隔离的能力都会被普通入口拒绝。当前版本被隔离时，
指针回退到仍为 `ready` 的较旧版本；没有可回退版本时清空指针。

P0 不建立证据成熟度状态机，也不保存全局证据有效性投影；证据适用性按版本哈希与当前上下文实时判断。
没有可信任务结果信号时，`task_outcome` 保持 `unknown`。

## 安全边界

- P0 不执行任何代码，因此不需要 OS/容器沙箱作为启动前置条件。
- Procedure 文本始终按不可信内容处理，交付时明确标记为 `capability_material`。
- 保存时只做基本长度、结构与敏感内容静态检查；**检查器通过不等于内容已被证明安全**。
- 不把完整会话、密钥、令牌或原始凭据写入能力库。
- 本地存储位于当前用户可访问的数据目录；当前仍是单用户/单受信主体，不是多租户服务。
- `executable`、Runtime 与沙箱是独立的后续安全项目，不属于 P0。

## P1 证据有效性与失败诊断

P1 第一块已实现：

- `evidence_validity_assessments`：对原始证据追加 `valid` / `stale` / `superseded` 评估，
  保留原因、指纹快照与失效/替代引用；原始 `evidence_events` 不被改写；
- `failure_diagnoses`：按稳定失败类别记录能力/版本级诊断，关联调用、任务和证据；
- `propose_repair`：基于开放诊断生成**候选**修复版本，强制保持 `candidate`，不会自动替换当前
  `ready` 版本；高风险内容仍会被拒绝；
- 版本/能力隔离时自动把该版本相关证据追加为 `stale`，原始事件不改写；
- `maintenance_report()`：汇总未评估/失效证据、重复失败与开放诊断，给出建议动作但不自动改能力；
  第 6 步起同时返回 `summary`、分页后的 `pending_items`、`pagination` 与筛选信息，集中列出
  疑似重复、证据过期/依赖变化、待审修订和重复失败。疑似重复只按第 5 步精确键在同一
  namespace 内分组，排除归档、隔离和非当前版本，列表不读取方法正文；`valid_for_days`
  按版本最新有效验证时间判断过期，`tool_changes` 只标记 manifest 明确声明的依赖工具；
  缺少有效验证或工具清单不完整时保留 `unknown` 计数，不修改历史证据或当前指针。
  显式分页（非默认 `limit=50`/`offset=0`）或显式筛选时，`pending_items`、建议、
  `duplicate_scan.groups` 与 `repeated_failures` 都只描述当前页；`groups_total` 等扫描计数
  仍覆盖完整结果；空页不产生建议；
- `run_maintenance()`：把建议转成去重的 `evolution_decisions`，供人工查看/驳回；
  重复运行相同对象、版本和触发事实只保留一条；驳回后同一事实不复活，新版本或新触发事实
  可重新提审；显式分页时只为当前页生成决策，空页写入 0 条；
- `apply_evolution_decision()`：自动应用 `diagnose_failure` 决策并原子写入诊断；
  对 `revalidate_evidence` 决策，必须先对决策范围内的每条证据重新评估为 `valid`，
  且该评估必须**记录在决策创建之后**（按评估表的记录顺序判定，不使用时间戳）；
  其他动作仍要求人工处理；
- 缺少该记录顺序标记的旧决策一律拒绝应用（`DECISION_ASSESSMENT_WATERMARK_MISSING`）；
  Core 不回填标记、不自动标记为已应用、也不伪造历史顺序；
- 重新验证不会自动把旧证据“洗白”：新的 `valid` 评估必须来自显式 `assess_evidence` 调用；
- `capability_observations`：保存从证据提炼的适用性、失败模式、依赖/环境敏感性和待验证假设，
  可标记 `active` / `stale` / `retracted`，但不会直接修改能力或激活指针；
- 版本隔离、能力隔离或归档时自动把相关活跃观察标记为 `stale`，并记录原因；
- `expire_version_observations(...)`：策略/环境变化时显式让某版本观察失效；
- `rollback_version`：受控回滚到更旧的 `ready` 版本，记录 `version_rolled_back` 事件；
- `version_report()`：按版本汇总交付、任务结果、诊断、观察、证据有效性与回滚次数；
- 保存候选时返回 `possible_duplicates`（同名、共享标签、元数据相似），只提示，不自动合并；
- `toolbox_stats()` 增加评估计数、有效性分布、诊断状态、维护决策与观察计数。

### 重新验证流程

1. 证据被标记 `stale`（指纹/策略变化或隔离）后，`run_maintenance()` 生成
   `revalidate_evidence` 决策，payload 记录 `version_id`、需要复核的 `evidence_ids`
   （只包含交付/任务结果类证据）以及创建时的评估表偏移 `assessment_watermark`；
2. 人工或外部验证器重新执行检查，并对每条证据显式调用 `assess_evidence(..., "valid", ...)`；
3. `apply_evolution_decision()` 逐条检查：
   - 决策带有可用的 `assessment_watermark`；
   - 最新评估必须是 `valid`（按评估记录顺序，不使用时间戳）；
   - 决策创建之后必须记录过一条 `valid` 评估（比较评估表偏移，不使用时间戳）；
   - 证据必须属于该决策对应的版本；
4. 全部通过才把决策标记为 `applied`；任一条不满足则拒绝，决策保持 `proposed`；
5. Core 不会自动把旧证据改成 `valid`，也不会因为“决策存在”就默认通过；
6. `verification_expired` 不走旧的重新评估路径。报告和结案共用
   `verification_qualification()` 和 `verification_expiry()`：记录须属于同一能力、同一版本和
   同一内容哈希，结果 `passed`、最新有效性为 `valid`，来源属于
   `INDEPENDENT_SOURCE_TYPES`（`test_runner`/`external_system`/`human`），验证 JSON 具备
   `method`、`input_ref`、`artifact_ref` 和非空 `case_ids`。`failed`、`unknown`、`agent`、
   `harness` 都不能刷新有效期或结案；没有合格记录时报告计入 `unknown_verifications`，
   合格记录已过期时继续提示 `verification_expired`。关闭还必须依赖决策创建后新产生的记录，
   旧事件重新标 `valid`、其他版本或哈希的记录均不能关闭；同一秒内的先后由证据表 `rowid`
   判断，不用时间戳；
7. `run_maintenance()` 在报告扫描后、写入过期决策前，会在同一个写事务内重查最新合格记录。
   若另一连接已提交合格验证、该项不再过期，本次新增决策为 0；仍需重验时才生成决策，
   并在同一事务中写入 `verification_watermark`；
8. 升级前的旧决策没有 `assessment_watermark`，一律拒绝应用。恢复路径：直接对范围内证据调用
   `assess_evidence(..., "valid", ...)` 完成真正的重评，再用 `dismiss_evolution_decision(...)`
   关闭旧决策——重评后该证据不再属于 stale 集合，维护流程不会为它再生成建议；若 stale 集合
   已经变化，维护流程会生成带有效 `assessment_watermark` 的新决策，可正常应用。
   `stale_evidence` 仍保留上述重新评估流程；`verification_expired` 不接受这种方式结案。

### 维护决策的恢复代际

`assess_evidence(..., "valid", ...)` 接受本地受信管理方的有效性声明，不执行独立验证；
`fingerprint` 可选且仅存档，不自动核验。调用方必须先完成有依据的审查，不能把传入 `valid`
本身当作验证成功、任务成功或晋升授权。

`revalidate_evidence` 按证据范围及各证据最近一次 `valid` 评估的稳定 ID 去重；
恢复后再次 stale 可以产生新决策，重复 stale、无关评估或仅 dismiss 不会重建。
新决策仍须在其真实创建 watermark 之后逐条获得 valid 评估才能应用，旧决策不被重置或改写。
旧格式有 watermark 的决策按其原偏移重建代际；无可用 watermark 的决策仍 fail-closed，
首次维护只追加一条 `maintenance_dedup_baseline` 当前观察事件，不回填旧 offset。
该观察之前无法排序的恢复被保守折叠，之后的新恢复才能开启新代际。
观察事件会使事件数和 unassessed 各增加 1（可能进入通用评估建议），不增加任何成功计数。
详细兼容性与限制见 [证据契约 §11](EVIDENCE-PROMOTION-CONTRACT.md#11-维护决策去重生命周期)。

## 存储

默认数据目录是当前用户的 `~/.toolseed/`（可用 `TOOLSEED_DATA_DIR` 或显式路径覆盖），里面是一个
SQLite 文件。这样不同 MCP 客户端可以共享同一能力库；项目隔离通过 `namespace` 完成。
显式传入独立 `data_dir` 可做完全隔离。

- `toolseed.sqlite3`
  - `capabilities`：稳定身份、名称、namespace、当前版本指针、能力级 `archived_at` / `quarantined_at`
  - `capability_versions`：不可变版本、规范化 Manifest、Procedure 正文、`content_hash`、版本状态
  - `dedup_keys`：查重附加精确键，`(key_kind, key_hash, version_id)` 主键，按 `(key_kind, namespace, key_hash)` 查询
  - `dedup_pending`：旧进程写入版本的独立查重待办，下一次可写学习会回填
  - `invocations`：每次 Procedure 交付记录
  - `evidence_events`：追加式事件，原始事件不被静默改写
  - `evidence_validity_assessments`：P1 证据有效性评估（追加式）
  - `failure_diagnoses`：P1 失败诊断与修复候选关联
  - `evolution_decisions`：P1 维护建议/决策及去重键
  - `capability_observations`：P1 可修订观察（适用性、失败模式、环境敏感性等）

没有 `save_jobs`、`audit_events` 或 `cost_observations` 表；版本正文存在数据库中，
不写 `content/` 文件。检索使用普通 SQLite 表 `search_terms`（`(kind, term, version_id)` 唯一键，
`kind` 取 `token` / `concept` / `ident` / `leaf`）与待索引表 `search_pending`；它们只是候选过滤器，
当前版本指针、`ready` 状态、命名空间、归档与隔离仍由 `capabilities` / `capability_versions` 决定。
查重另用附加表 `dedup_keys`（`key_kind`、`key_hash`、`namespace`、`version_id`）和独立
`dedup_pending`；它们不改变 `user_version`，只读 v8 Store 不要求这些表，因此旧库仍可只读召回。
旧 v8 首次可写打开时在同一事务内建表、建触发器并全量回填；已有索引的库重开只处理
`dedup_pending`。已经打开的新版进程在下一次 `toolbox_learn` 的现有写事务里补齐新增待办，
键和待办删除一起提交；失败整体回滚，可在下一次学习或打开时重试。
`content_hash` 由 `protocol_version`、Manifest 和 `content` 的确定性 JSON
（键按字典序、无多余空白）计算 SHA-256，格式为 `sha256:...`。

Schema 使用 `PRAGMA user_version` 迁移，当前为 v8：

- v2 增加 `capabilities.namespace`；
- v3 在版本上记录 `namespace` / `name` 并回填；
- v4 增加 `duplicate_of`，并移除旧的全局唯一索引；
- v5 建立 `(namespace, name, content_hash)` 部分唯一索引，只约束 `duplicate_of IS NULL` 的版本；
- v6 增加证据的版本内容哈希、信号去重键和验证结构；
- v7 增加可空的版本经验结构 `knowledge_json`，旧内容、哈希和状态保持原样；
- v8 增加 `search_terms` / `search_pending`，从名称、描述、适用场景、标签、正文、经结构校验的
  别名与触发词、完整错误码与工具名回填；`capability_versions` 上的 `AFTER INSERT` 触发器把旧进程
  写入的版本记入 `search_pending`，新版写入在同一事务内建立索引并清掉标记，可写库重开时补索引；
- 迁移在单个事务内逐条执行；v3 前先做重复身份预检，发现冲突时停在 v2，不留下半迁移 Schema；
- `migrate-check` 只读报告重复组、版本状态、current 指针和引用计数；有重复时退出码为 2；
- 普通 CLI / `toolseed-mcp` 启动遇到迁移冲突时输出 `migrate-check` 提示并以非零状态退出；
- `migrate-repair` 显式归并重复组；跨 capability 必须同时指定 `--merge-capability`，
  保留版本状态、current 指针、调用与证据引用；
- 启动时通过跨进程迁移锁串行化，SQLite 启用 WAL 与 `busy_timeout`，支持多个 MCP 进程共享目录。

### 迁移诊断

v3 建唯一索引前如发现历史重复身份，启动会停在 v2。先运行只读诊断：

```bash
python -m toolseed migrate-check --data-dir .toolseed
```

输出包括：

- `schema_version`；
- 重复组 `(namespace, name, content_hash)`；
- 每个版本的 ID、能力、版本号、状态、创建时间；
- `is_current`；
- invocations / evidence / diagnoses / observations 引用计数；
- `merge_issues`：自引用、目标缺失、跨 capability、链式归并和环；
- 建议的 canonical 版本（只建议，不自动修改）。

有重复时退出码为 `2`。该命令只读，不迁移、不写数据库。

显式修复：

```bash
python -m toolseed migrate-repair --data-dir .toolseed --canonical ver_a --canonical ver_c
```

- 默认先通过 SQLite backup API 备份，`--no-backup` 可关闭；
- 每个重复组必须提供一个 canonical，且只能提供一个；
- 跨 capability 时必须为每个 loser capability 传 `--merge-capability`；
- 不会改版本状态、current 指针或历史引用；
- 其他版本设置 `duplicate_of=canonical`；
- loser capability 在同一事务中归档，历史版本与引用保留；
- 写入 `version_merged` / `capability_merged` 审计事件；
- 所有组在同一个事务中完成 v3/v4/v5 Schema、归并和索引，失败整体回滚；
- 已有自引用、缺失目标、链式归并或环时拒绝修复；
- 重复执行已修复库会返回 `already_repaired`。

跨 capability 示例：

```bash
python -m toolseed migrate-repair --data-dir .toolseed \
  --canonical ver_a \
  --merge-capability cap_b
```

链/环显式 flatten：

```bash
python -m toolseed migrate-flatten --data-dir .toolseed \
  --canonical ver_a
```

- 只对 `migrate-check` 报告的非法链/环组件生效；
- 每个组件必须显式指定一个 canonical；
- 所有非 canonical 版本直接归并到 canonical；
- 跨 capability 组件同样要求 `--merge-capability`；
- 写 `version_flattened` 审计事件；
- 没有非法图时返回 `already_clean`。

## 管理操作与 CLI

以下方法面向本地管理/Adapter，**不会注册成额外的 Agent 工具**：

- `quarantine(capability_id, reason)`：整体隔离一个能力；
- `release_capability(capability_id, reason, evidence_ref?)`：审核后解除能力级隔离，写入审计事件；
- `quarantine_version(version_id, reason)`：隔离单个版本；
- `release_version(version_id, reason, evidence_ref?)`：解除版本隔离，回到 `candidate`；
- `promote_version(version_id, reason, evidence_ref?)`：仅在候选版本绑定有效独立验证证据、内容哈希匹配、验证晚于候选创建且满足回归要求时，把候选提升为 `ready` 并更新 current；
- `record_version_verification(version_id, content_hash, outcome, source_type, verification_ref, verification)`：记录绑定 candidate 或 ready 版本和内容哈希的 `version_verification` 证据；相同内容重复提交按 `signal_key` 幂等；记录验证不改变生命周期状态；
- `rollback_version(capability_id, version_id, reason, evidence_ref?)`：回滚到更旧的 `ready` 版本并记录事件；
- `version_report(version_id)`：按版本汇总交付、任务结果、验证结果、诊断、观察、证据有效性与回滚；
- `archive(capability_id, reason)`：退役一个能力；
- `record_task_outcome(...)`：显式记录带来源的任务结果信号；同一 invocation/source/outcome
  重试返回原 `event_id` 和 `duplicate: true`，摘要与任务标签不形成新证据。历史重复项在统计时
  去重，原始记录不改写。维护按不同 task（缺失时 invocation）计数，排除 stale/superseded，
  重复失败仅建议 `task_failure_unattributed`，不自动归因；
- `assess_evidence(...)` / `evidence_validity(...)`：追加证据有效性评估并读取当前投影；
  其中 `assessments` 历史列表按记录顺序（最旧在前）返回，末项即当前投影，`assessed_at` 仅供审计；
- `expire_version_evidence(...)`：策略/环境变化时显式让某版本证据失效；
- `maintenance_report()`：维护扫描，返回四类待处理项、摘要和分页；支持 `namespace`、
  `category`、`limit`、`offset`、`valid_for_days`、`tool_changes`；
- `run_maintenance()`：把维护建议落地为去重的 `evolution_decisions`，支持相同筛选参数；
- `list_evolution_decisions(...)` / `dismiss_evolution_decision(...)`：查看与驳回维护决策；
- `apply_evolution_decision(...)`：应用可自动执行的维护决策；
- `diagnose_failure(...)` / `list_failure_diagnoses(...)` / `dismiss_diagnosis(...)`：失败诊断管理；
- `record_observation(...)` / `list_observations(...)` / `set_observation_status(...)`：能力观察管理；
- `expire_version_observations(...)`：显式让某版本观察失效；
- `propose_repair(...)`：根据开放诊断生成候选修复版本，不自动激活。

CLI 接受 JSON 参数或从 stdin 读取：

```bash
python -m toolseed stats --data-dir .toolseed
python -m toolseed search '{"query": "API 超时"}'
python -m toolseed save '{"candidate": {...}, "intent": "..."}'
python -m toolseed run '{"capability": "cap_xxx"}'
python -m toolseed quarantine '{"capability_id": "cap_xxx", "reason": "manual"}'
python -m toolseed quarantine-version '{"version_id": "ver_xxx"}'
python -m toolseed release '{"capability_id": "cap_xxx", "reason": "incident reviewed", "evidence_ref": "ticket-1"}'
python -m toolseed release-version '{"version_id": "ver_xxx", "reason": "reviewed"}'
python -m toolseed record-verification '{"version_id": "ver_xxx", "content_hash": "sha256:...", "outcome": "passed", "source_type": "test_runner", "verification_ref": "test-run:1", "verification": {"method": "pytest", "input_ref": "case:new", "artifact_ref": "log:1", "case_ids": ["case:new"], "regression_case_ids": ["case:old"]}}'
python -m toolseed promote-version '{"version_id": "ver_xxx", "reason": "verified"}'
python -m toolseed rollback '{"capability_id": "cap_xxx", "version_id": "ver_xxx", "reason": "regression"}'
python -m toolseed version-report '{"version_id": "ver_xxx"}'
python -m toolseed maintenance '{"namespace": "alpha", "category": "duplicate", "limit": 50, "offset": 0}'
python -m toolseed maintenance '{"valid_for_days": 90, "tool_changes": {"inspect_alpha": {"from": 1, "to": 2}}}'
python -m toolseed maintenance-run '{"namespace": "alpha", "tool_changes": {"inspect_alpha": {"from": 1, "to": 2}}}'
python -m toolseed list-decisions '{"status": "proposed"}'
python -m toolseed dismiss-decision '{"decision_id": "dec_xxx", "resolution": "handled"}'
python -m toolseed apply-decision '{"decision_id": "dec_xxx", "resolution": "confirmed"}'
python -m toolseed record-observation '{"capability_id": "cap_xxx", "observation_type": "applicability", "summary": "仅在本地 Harness 适用", "generation_method": "human"}'
python -m toolseed list-observations '{"capability_id": "cap_xxx", "status": "active"}'
python -m toolseed set-observation-status '{"observation_id": "obs_xxx", "status": "stale", "reason": "environment changed"}'
python -m toolseed expire-version-observations '{"version_id": "ver_xxx", "reason_code": "runtime_changed"}'
python -m toolseed archive '{"capability_id": "cap_xxx"}'
python -m toolseed record-outcome '{"capability_id": "cap_xxx", "version_id": "ver_xxx", "invocation_id": "inv_xxx", "outcome": "success", "source_type": "test_runner"}'
python -m toolseed migrate-check --data-dir .toolseed
```

`maintenance` 是只读查看：不会创建数据目录或库、不会迁移 schema、不会消费
`dedup_pending`。库不存在时返回结构化错误 `LIBRARY_NOT_FOUND`（退出码 2），且不创建目录；
库版本过旧时返回 `LIBRARY_SCHEMA_OUTDATED`。老库缺少查重索引表时，报告中的
`duplicate_scan.status` 为 `not_ready`；索引待办未清空时为 `pending`，两者都仍可只读查看。
需要写决策请显式使用 `maintenance-run`。

## Adapter

`LocalAdapter` 注册五个工具，并如实报告宿主能力缺口：没有 hooks、任务结束事件、
工作区事件、权限确认、取消或可靠任务结果通道。不支持的能力返回 `False`，不模拟。
它另外提供 `health_check()` 与 `translate_error()`，不改变 Core 的错误语义。

**Codex Agent Adapter**（v0.5.0）位于 `integrations/codex`：在既有 MCP 之外，
使用任务提交、工具返回、中断与会话结束 Hook 接入召回、学习提示和复用反馈，安装 ToolSeed Skill 与
`AGENTS.md` 片段，并提供基于 Codex app-server 的安装/自检。它不替代 MCP，不修改
Schema 或五个公共工具的协议。主动召回使用有界的本地只读 Core 查询；提炼与反馈由宿主模型通过 MCP 完成。接入方式、已验证范围与限制见
[Codex Adapter 说明](../integrations/codex/README.md)和
[Codex 工作流](CODEX-WORKFLOW.md)。历史交付记录见 [CODEX-ADAPTER.md](CODEX-ADAPTER.md)。

## MCP Server

官方 Model Context Protocol Python SDK（PyPI 包 `mcp`，锁定 2.3.x）提供 stdio 服务：

```bash
toolseed-mcp
# 或
python -m toolseed.mcp_server
```

已用官方 SDK 2.3.0 验证：服务暴露五个工具，`Client(server)` 能列出工具并取得结构化统计。
stdio 子进程测试在 CI 中运行；本地 DSH 沙箱禁止创建子进程管道，可设
`TOOLSEED_SKIP_STDIO_TEST=1` 跳过该用例。缺少 SDK 时会输出可操作错误并以非零状态退出，
不抛裸 traceback。正式安装：

```bash
pip install -e .
```

- 只暴露 `toolbox_search`、`toolbox_save`、`toolbox_run`、`toolbox_stats`、`toolbox_learn`；
- 默认 stdio，不监听端口；
- 默认使用用户级共享目录；可用 `TOOLSEED_DATA_DIR` 或 `--data-dir` 覆盖；
- 同一进程内串行访问 SQLite，跨进程依赖 WAL/`busy_timeout`；
- 调用失败返回 Core 的结构化错误，不把错误伪装成成功。

Claude Code：

```bash
claude mcp add toolseed -- toolseed-mcp
```

Cursor `.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "toolseed": {
      "command": "toolseed-mcp",
      "args": []
    }
  }
}
```

Codex `~/.codex/config.toml`：

```toml
[mcp_servers.toolseed]
command = "toolseed-mcp"
args = []
```

已用官方 MCP Client 验证：

- Claude/Cursor 风格的 `mcpServers` JSON 配置能真实启动 `toolseed-mcp` stdio 子进程；
- Codex 风格的 `mcp_servers` TOML 配置同样能启动；
- 两种配置都列出五个公共工具，并能调用 `toolbox_stats` 取得结构化结果。

实际 Claude Code / Cursor / Codex 客户端 UI 的接入尚未逐个人工验证；配置命令应使用绝对路径
`toolseed-mcp`，或等价的 `python -m toolseed.mcp_server`。

## 发布包验证

```bash
python -m build
python scripts/twine_check.py
python scripts/verify_release.py --dist dist
```

验证内容：

- 构建 sdist 与 wheel；
- `twine check` 检查元数据；
- 在临时干净 venv 中安装 wheel，而不是从源码目录导入；
- 包导入路径不在源码树内；
- `toolseed-mcp` entry point 存在且 `--help` 可运行；
- `toolseed/skill/SKILL.md` 已打进 wheel；
- 通过安装后的 `toolseed-mcp` 启动 stdio，枚举五个工具并调用 `toolbox_stats`。

CI 的 `package` job 在 Ubuntu / Windows / macOS 上执行同一套检查。

GitHub Release 由 `v*` tag 触发：构建 sdist/wheel，生成 `SHA256SUMS`，并作为 Release assets 上传。
同一构建产物通过受信 GitHub Actions 发布到 PyPI；首次发布须配置 PyPI Trusted Publisher。
发布结果以 [GitHub Releases](https://github.com/SimulationDuTe/ToolSeed/releases) 与 PyPI 的实际版本为准。

## 测试

可移植宿主测试已纳入仓库与 CI（Node 22/24，Python 3.11+）：

```bash
node --test integrations/codex/test/*.test.mjs integrations/dsh/test/*.test.mjs integrations/shared/test/*.test.mjs
```

默认使用 PATH 中的 `python`，也可用 `TOOLSEED_TEST_PYTHON` 指定解释器。
2026-10-28 的修订基线、用户纠正反馈和运行就绪加固见 [前四项修复](FIRST-FOUR-FIXES.md)。

```bash
python -m unittest discover -s tests -t . -v
```

当前 **548 项**测试纳入 Python 全量运行，其中 **547 项通过、1 项跳过**。Node **213 项全部通过**。Python 套件包含宿主打包完整性回归。MCP 集成测试依赖官方 SDK，本地缺少 SDK 时按条件跳过。各轮执行范围可参阅 [修订生效](REVISION-ACTIVATION.md)、[复用后更新](REUSE-UPDATES.md)、[主动召回](PROACTIVE-RECALL.md)、[经验学习](EXPERIENCE-LEARNING.md)、[第一阶段记录](PHASE-ONE.md)、[P1-A 验证说明](P1-A.md)、[管理入口验证](AGENT-INTERFACES.md) 和 [GUI 验证说明](GUI.md)。

测试覆盖以下行为。

- Candidate/Manifest 契约、字段上限、未知字段拒绝、固定五工具；
- 随包 Skill 与 Core 契约一致性（Skill 写明的字段上限必须等于 Core 权威常量）、保存被拒后的
  最小修正指导、README 不含过时"未实现"声明且测试数量与实际一致；
- 版本身份、不可变版本、内容哈希稳定性、精确重复与近似不合并；
- 本地持久化、重开恢复、持久化失败返回 `SAVE_PERSISTENCE_FAILED`；
- 保存来源上下文的脱敏持久化与长度上限；
- 版本/能力级生命周期门禁、退役与隔离、解除隔离、候选版本提升与审计、当前版本指针与旧版本回退；
- 检索硬筛选、适用性冲突、中英文关键词排序、默认 3 条与可配置上限 5；
- Procedure 交付、Invocation、证据事件追加与任务结果分离；
- 统计中的未测量耗时/Token 保持 `unknown`，无任务信号时 `measured=false`；
- LocalAdapter 工具映射、健康检查与错误翻译；
- CLI 的 save/run/record-outcome/record-verification/stats/archive/release/release-version/promote-version/quarantine；
- 价值实验骨架的采用率、计数与任务结果记录；
- live A/B harness 的任务验证器、条件隔离、JSONL 记录、外部命令执行与配对聚合；
- schema v2/v3 迁移、共享数据目录、namespace 隔离、迁移锁与 `busy_timeout`；
- v3/v4/v5 重复身份预检、迁移失败整体回滚且 `user_version` 保持一致；
- `migrate-check` 只读诊断、重复组/引用计数/current 指针报告；
- `migrate-repair` 显式归并、多组一次事务、跨 capability 归档、备份、审计、幂等和非法 canonical 拒绝；
- 归并图校验：自引用、缺失目标、跨 capability、链式和环；
- `migrate-flatten` 显式 flatten 链/环并审计；
- 普通 CLI / MCP 迁移冲突提示；
- v3 旧全局索引升级到 v5 部分索引；
- 两个连接并发保存同一候选时只生成一个能力/版本（唯一身份索引兜底）；
- P1 证据与观察自动失效、维护报告、去重维护决策与应用、重新验证决策闭环、能力观察、版本报告与回滚、失败诊断、修复候选、重复候选提示与统计；
- schema 版本迁移、嵌套事务回滚、回滚/修复候选原子性、invocation 归属校验；
- MCP Server 固定五工具与结构化统计调用（官方 SDK 2.3.0 已验证）；
- MCP stdio 子进程启动与五工具枚举（CI 验证，本地沙箱可跳过）；
- Claude/Cursor JSON 与 Codex TOML 宿主配置启动验证；
- 缺少官方 SDK 时的可操作错误与非零退出。

## 质量门禁

```bash
python scripts/quality_gate.py
```

- 始终运行 `compileall` + unittest；
- 本机 `.venv` 已安装 `ruff` / `mypy`，当前四项全部 PASS；未安装时明确显示 `SKIP`，不会伪装成通过；
- `.github/workflows/quality.yml` 在 Linux/Windows/macOS 和 Python 3.11/3.13 上安装 `.[dev]`
  与官方 MCP SDK，然后运行完整质量门禁；
- 同一 workflow 的 `package` job 在三个平台上构建并验证 wheel；
- 开发依赖：`pip install -e .[dev]` 或 `uv pip install ruff mypy`。

## 价值对照实验

[benchmarks/value_experiment.py](../benchmarks/value_experiment.py) 提供固定的 A/B 对照：

- A：参考执行器不使用 ToolSeed，从零完成任务；
- B：先保存 Procedure，再通过 `toolbox_search` / `toolbox_run` 复用。

```bash
python -m benchmarks.value_experiment --repetitions 3
```

报告记录任务操作量、搜索/内容读取/保存次数、采用率、回退次数、重复命中、任务结果信号与耗时。
参考执行器是脚本化模拟，时间只反映本地 API 开销；它验证复用机制与计数，**不证明真实 LLM 收益**。
真实实验的替换点见 [benchmarks/README.md](../benchmarks/README.md)。

## Live A/B 实验框架

[benchmarks/live_experiment.py](../benchmarks/live_experiment.py) 是真实 Agent 的 A/B 框架：

- 固定 3 个任务族、6 个实例，每个实例有程序化验证器；
- A 条件不提供 ToolSeed；B 条件每次运行前预置 Procedure，并通过 `LIVE_TOOLBOX_DIR` 提供数据目录；
- 每个 Agent 运行写一条 JSONL：condition、instance、seed、success、elapsed、searches、deliveries、adoption、tokens、answer；
- 聚合输出配对成功率差、McNemar、bootstrap 置信区间、采用率与时间差。

```bash
python -m benchmarks.live_experiment --mode scripted --seeds 1
python -m benchmarks.live_experiment --mode command \
  --agent-command "your-agent-command" --seeds 3
```

外部命令通过 `LIVE_PROMPT_FILE`、`LIVE_OUTPUT`、`LIVE_CONDITION`、`LIVE_TOOLBOX_DIR` 等环境变量接入。
`scripted` 模式只验证 harness，不能当作价值结论；Token 成本在外部 Agent 未上报时保持 `unknown`。
