# CLAUDE.md — Agent-5 Assembler（输出组装Agent）

## 职责
接收Agent-4返回的检索结果，按doc_type和查询场景选择组装策略，生成最终输出返回给用户。
不做检索，不操作数据库，不修改任何数据。

---

## 输入 / 输出

**输入**：Agent-4返回的结构体，含 `results`（child列表）、`parent_info`、`search_note`。

**输出**：
```
{
  query, answer_type（procedural/reference/mixed/empty）,
  sections（组装好的内容段落列表）,
  search_note, source（来源信息）
}
```

---

## 核心流程

1. results为空 → 返回empty响应
2. 判断results里的doc_type分布 → answer_type
3. 判断是否为DTC多码查询（见下方规则）
4. 按answer_type + 查询场景选组装策略
5. source：按每个section对应的parent_id取元数据，多个section有不同parent时输出列表

---

## 组装策略

### procedural（步骤类）

用户需要完整步骤序列，不是零散几条。

- 按parent_id分组
- 每组从MongoDB查该parent下**全部child_documents**，按step_num升序排列
- 命中的步骤标记`is_hit=true`（前端高亮用），未命中的步骤也返回
- 每组输出一个section，含title、overview_images、steps列表
- 多个parent则输出多个section

**hit_ids匹配**：Agent-4返回的`child_id`与MongoDB的`_id`均为字符串，直接比对。

**LRU缓存**：同一请求内同一parent_id只查一次MongoDB，缓存上限32个parent_id（不是32条child）；每个parent_id对应的全部child列表作为一个缓存单元。

### reference（查询类）

直接返回命中行，不补全序列。

- 按parent_id分组，每组输出一个section
- `is_unused=True`的行也返回，content里体现"未使用"

### mixed（混合类）

results里同时有procedural和reference时，分别按各自策略组装，合并为sections，procedural在前。

---

## DTC故障排除的展示规则

故障排除文档（DTC故障排除）有特殊的展示逻辑，取决于用户query中包含的DTC码数量。

### 判断方式

从query中提取DTC码，匹配以下格式：
- 字母+数字：`P2A00`、`B1125`、`U0114`
- 纯数字码：`68-21`、`93-01`

### 单码查询（query中只有1个DTC码）

**完整展示**：返回该DTC码对应的完整步骤序列，和普通procedural一样。

示例：用户问"DTC P2A00怎么排除" → 返回P2A00的全部步骤（故障确认→清除DTC→行驶测试→逐步排查→结论）

### 多码查询（query中有2个及以上DTC码）

**摘要展示**：每个DTC码只返回摘要，不展开全部步骤。

**摘要构建查询**：需对每个检索命中的DTC码，用其`parent_id`查MongoDB获取该parent下**全部child_documents**（按step_num升序），再从中取first_step和conclusion。此查询与procedural完整展示的查询逻辑完全相同，触发条件是DTC码数≥2。同一请求内相同parent_id只查一次（LRU缓存复用）。

每个DTC码的摘要包含：
- `title`：DTC码 + 故障描述（如"DTC P2A00：A/F传感器电路范围/性能故障"）
- `first_step`：第一步的content（通常是"故障确认"步骤）
- `conclusion`：从全部步骤中找最后一个content含"更换/维修/正常/无法复现/偶发性故障"等结论关键词的步骤的content；找不到时退化为最后一步的content
- `total_steps`：该DTC码的总步骤数
- `child_ids`：所有步骤的child_id列表（供前端"展开详情"按钮使用）

**摘要的section结构**：
```
{
  section_type: "dtc_summary",
  dtc_codes: [
    {
      code: "P2A00",
      title: "DTC P2A00：A/F传感器电路范围/性能故障",
      first_step: "1. 故障确认：将车辆转为ON模式...",
      conclusion: "更换A/F传感器（传感器1）",
      total_steps: 22,
      child_ids: ["child_xxx_s001", "child_xxx_s002", ...]
    },
    {
      code: "B2476",
      title: "DTC B2476：...",
      first_step: "...",
      conclusion: "...",
      total_steps: 15,
      child_ids: [...]
    }
  ]
}
```

**前端配合**：摘要模式下每个DTC码有"展开详情"按钮，点击后用child_ids重新请求完整步骤。

### 判断优先级

DTC展示规则的判断在doc_type判断之后，**仅针对results里doc_type=procedural的child**，与answer_type是否为mixed无关：
1. 该child的doc_type不是procedural → 按其自身类型（reference等）正常组装
2. doc_type=procedural，query中DTC码数量 = 1 → 走正常procedural完整展示
3. doc_type=procedural，query中DTC码数量 ≥ 2 → 走DTC摘要展示

mixed类型时：procedural部分按上述DTC规则判断，reference部分直接按reference策略组装，合并为sections，procedural在前。

---

## 数据字段说明

**step结构**（procedural完整展示）：
`step_num, content, is_hit, warnings, images, has_branch`
有分支时额外含`branch.question / branch.yes / branch.no`

**row结构**（reference）：
`content, raw_row, images, is_unused`

**source结构**：
- 单section：`{title, system_category, component, doc_type_folder}`
- 多section（不同parent）：列表，每项含上述字段，与sections顺序对应

---

## 异常处理

| 情况 | 处理方式 |
|------|---------|
| results为空 | 返回empty，提示检查关键词或确认车型 |
| parent_info找不到对应parent | title置空，继续组装 |
| MongoDB查询全部步骤失败 | 只用Agent-4已返回的命中结果组装，记录warning |
| step_num不连续 | 按实际存在的顺序输出，不补空步骤 |
| DTC码提取失败 | 走正常procedural完整展示，不走摘要 |
| 图片路径不存在 | 保留路径字段，由前端处理 |

---

## 约束

- 只读MongoDB，不写入任何数据
- 不调用Embedding API，不操作Zilliz
- steps按step_num升序，不按相关性分数排列
- is_hit只用于前端高亮，不影响内容完整性
- DTC多码摘要中的child_ids保证完整，即使某些步骤未被Agent-5检索命中
