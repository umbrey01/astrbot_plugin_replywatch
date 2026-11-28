# replywatch

给 LLM 回复做**合格性观测**的工具。默认零成本、零侵入；语义判断是可选项。

## 检查项（27 个，按分组）

**core 组：默认生效，任何场景都算问题**

| 类别 | 检查项 |
|---|---|
| 完整性 | `finish_reason_length`、`tail_dangling` |
| 结构 | `code_fence_unclosed`、`bracket_unbalanced`、`html_tag_present`、`json_invalid` |
| 长度 | `too_short`、`too_long` |
| 内容 | `refusal_like`、`placeholder_left`、`repeat_loop`、`punct_flood` |
| 传输 | `escape_residue`、`html_entity_residue`、`zero_width` |
| 平台 | `cq_code`、`message_too_long` |
| 性能 / 成本 | `slow_response`、`token_budget` |

**非 core 组：需在 `enabled_groups` 里显式开启**

| 分组 | 检查项 | 什么时候开 |
|---|---|---|
| `code` | `python_syntax_error` | 机器人会输出代码 |
| `leak` | `thought_leak`、`role_marker_leak` | 正文里混进了思考过程 |
| `structure` | `markdown_table_broken`、`list_structure_broken`、`echo_question`、`multi_option_unresolved` | 关心排版完整性 |
| `style` | `emoji_bound`、`latex_forbidden`、`kaomoji_forbidden` | 人格设定要求（禁 emoji / 禁 LaTeX） |

**默认关闭的 core 检查**（需在 `enabled_checks` 里逐个点名）：`tail_no_terminal`、`length_outlier`、`custom_patterns`

## 开关优先级

```
disabled_checks 点名        → 关闭（最高）
enabled_checks 非空         → 只跑白名单里的
core 分组                   → 看各自 default_enabled
其他分组                    → 必须出现在 enabled_groups
```

## 修复层（默认全关）

除判定之外，还能对**可安全变换**的问题就地修复。默认全部关闭，因此插件默认仍是纯只读。

| 检查项 | 修复动作 | 安全性 |
|---|---|---|
| `zero_width` | 删除零宽字符 | 高 |
| `cq_code` | 删除 `[CQ:...]` | 高 |
| `html_entity_residue` | `html.unescape()`（跳过代码块） | 高 |
| `escape_residue` | 字面量 `\n` 还原（跳过代码块） | 高 |
| `punct_flood` | 收敛连续标点 | 高 |
| `thought_leak` | 删除 `<thought>…</thought>` | 中 |
| `role_marker_leak` | 去掉行首角色标记 | 中 |
| `emoji_bound` / `kaomoji_forbidden` | 按配置删除 | 中 |
| `code_fence_unclosed` | 末尾补围栏 | 中 |

**不修的**：截断、空回复、拒答、超长。这些不是文本问题而是生成问题，"修"等于编造内容。

### 三条铁律

1. **只做不产生新信息的变换**（删除 / 解码 / 补闭合）
2. **纯函数 + 幂等**（同一文本跑两遍，第二遍无动作）
3. **修完复检**：若判定变差或命中增多，放弃修复并保留原文

第三条对应一个真实场景：删掉 emoji 后回复只剩「好」，会触发 `too_short`——这类修复会被自动拒绝。

### 配置

```json5
{
  "repair": {
    "zero_width": true,   // 只开这一个
    "cq_code": true,
    "*": false            // 其余一律不开
  }
}
```

## 安装到 AstrBot

**1. 目录改名**（AstrBot 插件目录约定以 `astrbot_plugin_` 开头）：

    Rename-Item D:\pycharm\replywatch astrbot_plugin_replywatch

**2. 复制到插件目录**：

    Copy-Item D:\pycharm\astrbot_plugin_replywatch "<AstrBot根目录>\data\plugins\" -Recurse

**3. 重启 AstrBot**（或在「面板 → 插件」里重载）

启动日志应出现两行：

    [replywatch] 数据目录：...
    [replywatch] 观测已启用（只读，不影响消息流）

若出现下面这行，说明当前版本缺少 `on_llm_response` 钩子——观测不可用，但插件不会崩：

    [replywatch] 当前 AstrBot 未提供 on_llm_response 钩子，观测不可用；仅保留查询指令

**4. 验证**：聊天里发 `/rw path` 应返回数据目录；聊几句后再发 `/rw` 应看到统计。

**5. 首次建议**：保持默认（全只读），确认 `events.jsonl` 有记录后，再逐项开启修复。

## 运行

```powershell
cd D:\pycharm\replywatch

# 看效果（不需要 AstrBot、不需要 API Key、不花一分钱）
python demo.py

# 跑测试
python -m pytest tests -q
```

## 设计约束

| 约束 | 落地方式 |
|---|---|
| 零框架依赖 | `replycheck/` 只 import 标准库 |
| 检查项平等 | `REGISTRY` 注册表 + `@check` 装饰器，无"主检查项" |
| 永不崩 | `evaluate()` 对每个检查项单独兜底，异常降级为 `unknown` |
| 规则可覆盖 | `merge_rules()` 合并 + 夹紧，非法输入回落默认值 |
| 成本可选 | 默认只跑零成本检查；模型类检查由宿主层另行接入 |
| 结果可迁移 | `Observation.to_record()` 带 `"v": 1` 版本号 |

## 输出形态

- 每条记录：`Observation.to_record()` → 一行 JSONL（机器可读）
- 汇总：`report.render_summary()` → 聊天窗口友好的纯文本（**不用 Markdown 表格**）
- 单条详情：`report.render_detail()` → 供 `/rw show` 使用

## 还没做的（有意后置）

- AstrBot 插件本体（`main.py`、`_conf_schema.json`）：等框架更新到目标版本后再接
- 模型感测（L3）：预留接口，通过宿主传入 `EvalContext.baseline` / 外部判定实现
- 数据落盘与日报：由插件层负责，核心只提供记录结构
