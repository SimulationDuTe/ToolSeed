# 从任务经验到可复用能力

2026-10-25，本地开发增量，尚未发布。新增 `toolbox_learn`；现有四个工具继续兼容。
这份文档补充 P0 的接口范围，不改变现有版本门禁和交付语义。

后续已加入[复用后更新](REUSE-UPDATES.md)：`toolbox_learn` 还可接收绑定交付记录的反馈，
仅追加观察，或向原能力提出增量修订，不要求重交整份方法。

本轮实现的路径是：**任务中的工具活动 → 宿主提示 → 宿主模型提炼 → 能力入库 → 后续检索与应用**。
Core 不另调模型，也不要求先产生脚本。模型负责判断哪些事实构成经验，以及是否值得保留。

## 能留下什么

`toolbox_learn(experience, context?)` 接受一个经验对象：

- 必填：`problem`、`when_to_use`、`method`、`reuse_reason`、`validation`。
- 可选：`triggers`（可识别的问题线索）、`aliases`（至多 12 个概念别名或中英文等价表述，每项至多 160 字符）、`pitfalls`（尝试/观察/教训）、
  `tool_recipes`（用途/工具线索/用法/检查）、`checks`（下次复用的验证办法）。
- 可选：`name`、`not_for`、`tags`、`applicability`、`source_refs`、`target_capability_id`。
- 完整修订已有能力时，还必须提交实际读取的 `base_version_id` 与 `base_content_hash`。
  基线变化须重新读取并合并；缺少基线的旧版修订调用会被拒绝。2026-10-28 的加固范围见
  [前四项修复](FIRST-FOUR-FIXES.md)。增量 reuse 反馈继续沿用原交付绑定，无需添加这两个字段。

方法、错误边界与工具用法整理为现有 `procedure`，全部参与内容检索。来源和这次验证观察作为
绑定版本哈希的 `experience_learned` 事件追加，同一方法换任务复用不会仅因来源改变而复制一份。
重复提交同一观察返回同一学习事件。搜索卡片和交付结果中的 `learning_summary` 给出最近的
模型观察，明确标注 `source_type=agent`，不会替代独立验证或写成任务成功。

## 写入前查重

`toolbox_learn` 先完成格式、内容门禁和命名空间解析，再在同一个写事务里判断重复，不需要
调用方先做一次公开搜索。内容门禁先于任何精确或疑似查重执行：命中门禁时，
默认 `review` 和 `allow_distinct` 都返回 `POLICY_BLOCKED`，且不写能力、版本或学习事件；
同名合法方法仍进入下面的疑似重复审查。

- 精确重复沿用 `(namespace, name, content_hash)` 身份，返回
  `status=accepted`、`learning_action=existing`，只向原版本追加观察；同一反馈重试保持幂等。
  只改 `validation`、`source_refs` 或 `reuse_reason` 不会产生新版本。
- 同一命名空间的当前可交付版本中，只按两条高置信规则收窄候选：规范化名称相同且适用条件
  一致，或规范化方法正文相同且适用条件、适用场景和排除条件一致。结构化版本比较其存储的
  `method`，旧纯文本版本比较该版本实际存储的 `content`；即使名称和问题描述已改写，同方法
  仍返回 `status=needs_review`、`learning_action=possible_duplicate`。高置信候选先完整过滤，
  排序后最多返回 3 张卡，3 只是输出上限，不会在过滤前截断候选；此分支不创建能力、版本或
  学习事件。
- 候选读库使用附加的精确键表，而不是把固定标题、标签或描述拼成全文词项并集。
  第一组键是 `命名空间 + 归一化名称 + 归一化适用性`；第二组键是
  `命名空间 + 归一化完整方法 + 归一化适用性 + 适用场景 + 排除条件`。文本统一做
  NFC、`casefold()` 和空白折叠，保留数字与符号；键值是规范化 JSON 的 SHA-256 摘要。
  入库、旧库回填和查询共用同一套归一化函数，结构化版本取经校验的 `method`，旧纯文本
  取实际存储的 `content`。旧 v8 库首次可写打开时在事务内建表并全量回填；已有索引的库
  重开时只处理 `dedup_pending`，不会因新增一条而重建已有的 5,000 条。已经打开的新版
  进程在下一次需要查重的 `toolbox_learn` 中，用现有写事务补齐待办，键和待办删除一起
  提交，失败可重试；旧进程继续写库时，即使清空原 `search_pending`，独立待办仍保留。
  查重键和待办只提供候选，当前版本、`ready` 状态、归档、隔离和命名空间仍由版本表检查。
- 高置信候选先完整过滤和排序，最多返回 3 张卡；3 只是输出上限，不会在过滤前截断候选，
  该分支不创建能力、版本或学习事件。
- 低置信提示只通过数据库侧限量的轻量查询读取能力字段、`version_id`、`manifest_json`、
  `content_hash` 和 `status`，不读取 `content` 或 `knowledge_json`，最多加载 64 条
  manifest；共享标签组先在 SQL 侧最多取 65 个版本，超过 64 个即不进入提示评分。新建、
  `allow_distinct` 和复用后提修订都不再全量加载候选正文。`toolbox_save` 仍保留旧的
  全量提示契约。仅共享标签、关键词或普通词面相似不阻断写入，也不写入搜索事件。
- `context.duplicate_policy` 默认 `review`；确认用途确实不同时可传 `allow_distinct`，
  显式保存独立条目，但仍执行内容门禁、精确去重和版本校验。非法值返回结构化参数错误。

已有 `target_capability_id` 的完整修订仍要求版本和哈希绑定；`reuse` 路径仍区分追加观察与
提出 amendment。疑似重复提示不替代原方法读取、交付记录或验证。

## 交付视图

`toolbox_run` 通过 `options.view` 选择返回方式，三种视图都保留能力 ID、版本 ID、内容哈希、
Invocation ID、适用条件、排除范围、`execution_status=guidance_delivered` 和
`task_outcome=unknown`：

| 视图 | 返回 |
| --- | --- |
| `text`（默认） | `result.content` 是完整方法正文，不重复返回结构化正文 |
| `structured` | 有结构化经验时返回完整 `result.experience`，省略渲染版正文；纯文本能力回退为完整 `result.content`，并标明实际是 `text` |
| `legacy` | 保留旧返回形状，同时提供 `result.content` 和已有的 `result.experience` |

未知视图返回 `INVALID_ARGUMENT`，不会产生成功交付记录。默认正文不会为缩小体积而截短；
需要结构化字段的调用方显式选择 `structured` 或 `legacy`。

2026-10-28 后续增量将新学习的结构保留在版本 `knowledge_json` 中，交付时通过显式
`options.view=structured`（或兼容的 `legacy`）提供 `result.experience`；只接受与正文精确对应的结构。推荐方法、观察、应对、工具用法、别名和检查继续审查。
仅在结构化 `pitfalls.attempt` 中出现的高影响操作可作为明确标注、引用的反例保留，
先进入候选态，再经过既有独立验证与提升门禁；正文随意写“反例”不获得豁免。
旧版本内容和状态不回写，不从旧正文猜测结构；需要改善旧错误材料时读取原版本并提交完整定向修订。
Schema v7 迁移、审查状态与召回边界详见 [后三项修复](LAST-THREE-FIXES.md)。

```json
{
  "experience": {
    "problem": "导出的精灵 PNG 出现实色背景",
    "when_to_use": "编辑器看似透明，但交付文件的透明度未确认",
    "method": "检查原图 alpha；导出透明 PNG；重新打开导出文件并检查背景与主体像素。",
    "reuse_reason": "避免在后续精灵交付中重复把编辑器预览当成导出验证。",
    "validation": "已检查一次导出，背景 alpha 为零且主体完整；其他导出器尚未验证。",
    "pitfalls": [{
      "attempt": "仅查看编辑器棋盘格",
      "observed": "棋盘格可见，但导出文件仍有实色背景",
      "lesson": "验证必须覆盖实际导出文件"
    }],
    "checks": ["重新打开交付 PNG，检查背景 alpha 与主体完整性"],
    "not_for": ["不支持透明通道的格式"]
  },
  "context": {"task_id": "sprite-export-1", "harness": "dsh"}
}
```

也可通过 `toolseed learn '<JSON>'` 或 LocalAdapter 调用。完整字段上限由工具 schema 和
[随包 Skill](../toolseed/skill/SKILL.md) 提供。这里的 `validation` 是必要的实际观察说明，
Core 能校验结构，不能证明模型声明属实。

## 何时让模型想起提炼

DSH 插件新增默认启用的 `learning: true`，普通经验提炼在每回合正常获准的下一推理步骤中最多提示一次：

1. 工具失败后出现正常返回，提示模型判断是否已经形成有用教训。
2. 至少六次正常返回、涉及至少三种工具，提示检查是否形成可复用流程。
3. 工具操作后收到用户补充，提示结合原文判断是否包含应保留的纠正。

信号只说明活动发生，不认定恢复、因果或成功。插件不保存原始参数、输出或用户文字，只保留
有限的工具标识和计数；每段最多 64 次活动、16 种工具、256 个去重标识。用户补充线索可带入
同一 Agent 的下一回合；其他未处理线索在回合切换时丢弃，重启不恢复。不额外唤醒空闲 Agent，
因此任务结束后没有下一步骤时，仍需模型在结束前主动提炼。

模型在 **跳过、复用已有、修订已有、新建** 之间判断。做任务前主动检索可用于找可复用方法；
已经得到可验证、可复用的方法后，可直接调用 `toolbox_learn`，由工具在写入前查重。
`needs_review` 允许比较候选、修改原项、明确另建或跳过。修订时提交完整方法并指定目标 ID；
沿用候选验证晋升流程，不静默覆盖当前方法。
工具不可见、调用失败或没有值得保存的经验时继续原任务。

## 使用与边界

- MCP 服务需重启以发现第五个工具；DSH 插件重载后启用学习提示。面板与 MCP 使用同一数据目录。
- `learning: false` 关闭学习提示；同时设置 `opportunities: false` 才是仅保留管理面板。
- 随项目 Skill 已更新；已安装到用户目录的旧 Skill 需通过现有安装流程同步。本次未改用户配置。
- Codex 可以调用新工具；本轮自动学习提示接入 DSH。Codex 的观察器仅补充识别 `toolbox_learn`，
  不宣称已具有 DSH 的新触发机制。
- 后续已接入 DSH 的[主动召回](PROACTIVE-RECALL.md)，在任务开始、工具错误和工具线索变化时自动检索。
  语义检索、脚本附件及执行、跨会话未提炼经验队列仍未实现。
  实际复用继续走 `search → 检查适用条件 → run → 宿主实际应用`。

本轮验证涵盖经验保存、精确去重、来源追加、失败教训及工具用法检索、版本与适用条件门禁、
原子回滚、公开 MCP schema/stdio 及 DSH 事件提示。脚本驱动宿主测试只能证明接线可用，
不能证明真实模型会稳定提炼或主动采用。

本地结果：Python 335 项，334 通过、1 项按条件跳过（缺失 SDK 分支）；Node 76 项全部通过；
Ruff、Mypy（23 个源文件）与 Skill 校验通过。真实 DSH 0.2.1-rc.2 / MCP 集成中，脚本驱动
以 9 个步骤完成提炼入库和另一任务的检索、交付与示例应用；真实模型调用为零。
可用以下命令复跑这个隔离测试，数据库创建在 `tests/.data/learning-host-*`：

```powershell
$env:ELECTRON_RUN_AS_NODE = '1'
& 'F:/DeepSeek Harness/DeepSeek Harness.exe' --expose-internals `
  'F:/ToolSeed/integrations/dsh/test/host-learning.mjs' `
  'F:/DeepSeek Harness/resources/app.asar' 'F:/ToolSeed/.venv/Scripts/python.exe' | Out-String
exit $LASTEXITCODE
```
