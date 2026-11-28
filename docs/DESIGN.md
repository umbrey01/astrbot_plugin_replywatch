# 设计说明

本文件记录 replywatch 的技术实现，面向开发者。日常使用请见根目录 README。

## 结构

```
replycheck/          判定核心，仅依赖标准库，可脱离 AstrBot 运行
├── model.py         EvalContext / CheckResult / Observation
├── rules.py         默认值、合并、夹紧
├── checks.py        检查项注册表（27 项）
├── features.py      特征提取（LaTeX / emoji / 颜文字）
├── evaluate.py      编排与合并
├── repair.py        修复器注册表（10 项）与复检
├── stats.py         聚合与归因
└── report.py        纯文本渲染

main.py              AstrBot 适配层：取数、调用核心、落盘、指令
```

## 检查项

core 组默认生效，适用于全部场景。

| 类别 | 检查项 |
|---|---|
| 完整性 | `finish_reason_length`、`tail_dangling` |
| 结构 | `code_fence_unclosed`、`bracket_unbalanced`、`html_tag_present`、`json_invalid` |
| 长度 | `too_short`、`too_long` |
| 内容 | `refusal_like`、`placeholder_left`、`repeat_loop`、`punct_flood` |
| 传输 | `escape_residue`、`html_entity_residue`、`zero_width` |
| 平台 | `cq_code`、`message_too_long` |
| 性能与成本 | `slow_response`、`token_budget` |

非 core 组须在 `enabled_groups` 中显式开启。

| 分组 | 检查项 | 适用场景 |
|---|---|---|
| `code` | `python_syntax_error` | 机器人输出代码 |
| `leak` | `thought_leak`、`role_marker_leak` | 正文混入思考过程或对话标记 |
| `structure` | `markdown_table_broken`、`list_structure_broken`、`echo_question`、`multi_option_unresolved` | 需核查排版完整性 |
| `style` | `emoji_bound`、`latex_forbidden`、`kaomoji_forbidden` | 人格设定对风格有要求 |

另有三个默认关闭的 core 检查项，须在 `enabled_checks` 中逐个指定：`tail_no_terminal`、`length_outlier`、`custom_patterns`。

## 开关优先级

```
disabled_checks 点名    关闭（优先级最高）
enabled_checks 非空     仅执行白名单内的检查项
core 分组               依据各项 default_enabled
其他分组                须出现在 enabled_groups 中
```

## 修复层

修复层对可安全变换的问题就地修正，默认全部关闭。

| 检查项 | 修复动作 | 安全性 |
|---|---|---|
| `zero_width` | 删除零宽字符 | 高 |
| `cq_code` | 删除 `[CQ:...]` | 高 |
| `html_entity_residue` | 解码 HTML 实体（跳过代码块） | 高 |
| `escape_residue` | 还原字面量 `\n`（跳过代码块） | 高 |
| `punct_flood` | 收敛连续标点 | 高 |
| `thought_leak` | 删除 `<thought>…</thought>` | 中 |
| `role_marker_leak` | 去除行首角色标记 | 中 |
| `emoji_bound`、`kaomoji_forbidden` | 按配置删除 | 中 |
| `code_fence_unclosed` | 补全围栏 | 中 |

以下问题不予修复：截断、空回复、拒答、超长。此类问题属生成缺陷，就地修改等同于编造内容。

### 三项约束

1. 仅执行不产生新信息的变换，包括删除、解码与补全。
2. 修复器为纯函数且幂等，同一文本连续处理两次，第二次不产生动作。
3. 修复后复检：若判定变差或命中增多，放弃修复并保留原文。

第三项对应一类实际情形：删除 emoji 后回复仅剩「好」，将触发 `too_short`，此类修复会被自动放弃。

### 配置示例

```json5
{
  "repair": {
    "zero_width": true,   // 仅启用该项
    "cq_code": true,
    "*": false            // 其余一律关闭
  }
}
```

## 设计约束

| 约束 | 实现方式 |
|---|---|
| 零框架依赖 | `replycheck/` 仅引用标准库 |
| 检查项平等 | 注册表加装饰器注册，不设主检查项 |
| 失败隔离 | `evaluate()` 逐项兜底，异常降级为 `unknown` |
| 规则可覆盖 | `merge_rules()` 合并与夹紧，非法输入回落默认值 |
| 成本可选 | 默认仅执行零成本检查，模型类检查由宿主层接入 |
| 结果可迁移 | 记录带 `"v": 1` 版本号 |

## 输出形态

| 输出 | 形态 | 用途 |
|---|---|---|
| `Observation.to_record()` | 单行 JSONL | 机器读取与归档 |
| `report.render_summary()` | 纯文本 | 聊天窗口展示，不使用 Markdown 表格 |
| `report.render_detail()` | 分段文本 | 单条记录详情 |

渲染层不硬编码 emoji：终端与日志常用 GBK 编码，emoji 会触发 `UnicodeEncodeError`。需要装饰时由调用方传入 `prefix`。

## 本地验证

无需 AstrBot、无需 API Key：

```powershell
cd <插件目录>
python demo.py
```

输出包含九条样本的逐条判定、按渠道的聚合统计与修复预览。

## 后续计划

- 模型感测：接口已预留，由宿主注入判定结果
- 日报与导出：当前仅提供查询指令，未生成独立报告文件
