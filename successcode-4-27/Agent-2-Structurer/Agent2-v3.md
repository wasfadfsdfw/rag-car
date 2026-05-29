# CLAUDE.md — Agent-2 Structurer（结构化Agent）

## 职责

从 MongoDB 读取 raw_pages 和 image_records，按章节切分生成 parent_documents，按 page_doc_type 逐页选解析器生成 child_documents，执行图文关联。
不读 PDF 文件，不操作 Zilliz，不做向量化。

---

## 坐标系前提

Agent-1-Parser 已保证所有坐标统一为 PDF 坐标系（原始分辨率）：text_blocks、table_blocks、image_records 的 bbox 处于同一坐标系。图文关联时直接计算中心点距离，无需任何转换。

---

## 输入 / 输出

**输入**：MongoDB 的 `raw_pages`（含 `page_doc_type`、`layout_columns`、`layout_type` 字段，按 `page_num` 升序读取）和 `image_records`（按 task_id 查询）

**输出**：`parent_documents`（每章节一条）、`child_documents`（每步/行/段一条）；更新 `image_records` 的 `link_status` 字段

---

## 统一 all_blocks

**拼接规则**：跳过 `page_doc_type="skip"` 的页面，拼接 text_blocks + table_blocks，补充 page_num、page_width、page_height、layout_columns、layout_type、block_type 字段。跨页按 page_num 升序。同页排列顺序由 `layout_columns` 决定：

- `layout_columns="single"`：text_blocks 和 table_blocks 合并后按 bbox.y0 升序排列
- `layout_columns="double"`：Agent-1 已按左栏→右栏顺序写入，直接使用，不重新排序

`classify_block()` 在 `shared/block_classifier.py` 中定义，Agent-1 已对所有 block 调用并写入 `is_title`、`step_pattern` 等字段，Agent-2 直接读取使用，不重复调用。

---

## 章节切分

同一 PDF 内按章节边界切分，每个章节产出一条 parent_document。章节边界条件（同时满足）：
1. 该页第一个有效 text_block 是 `is_title=True`
2. 该 block 的 `bbox.y0 < page_height × 0.2`（位于页面顶部）
3. 当前章节已有非 skip 页（不是第一页起始）

至少保留一个章节（无边界时全部页面作为一个章节）。

---

## parent_document

每章节一条，字段：`_id`（第 0 章节为 `parent_{task_id}`，后续为 `parent_{task_id}_sec01`、`sec02`…）、`task_id`、`project`、`doc_type`（继承自 task metadata）、`pdf_type`、`pdf_path`、`title`、`section_idx`、`metadata`、`total_pages`、`non_skip_pages`（非电路图页数）、`skip_pages`（电路图页数）、`child_count`（写完 child 后更新）、`overview_images`、`overview_image_ocr_texts`。

**title 取法**：优先用章节切分检测到的标题；其次取该章节第 1 个非 skip 页第一个 `is_title=True` 的 text_block；最后用文件名去掉扩展名（第 0 章节直接用文件名，后续章节加序号后缀）。

---

## 解析器选择

`_flush_page` 按页分派：`page_doc_type="procedural"` → procedural 解析器；`page_doc_type="reference"` → reference 解析器；`page_doc_type="skip"` 的页面已在 all_blocks 拼接时排除。

**混合页面补充解析器**（主解析器之后额外运行）：
- procedural 页有有效表格（行数 > 0、列数 > 1、非全空）→ 额外对 table_blocks 运行 reference 解析器，id_prefix="r"
- reference 页有足够步骤文字（text_blocks > 5 条，且含步骤编号或操作动词）→ 额外对 text_blocks 运行 procedural 解析器，id_prefix="sp"

step_counter 和 row_counter 在章节内全局递增，跨页不重置。

---

## 解析器一：procedural

### 缩进阈值检测

取所有 `step_pattern="main_step"` 的 text_block 的 x0 中位数作为顶级基准（`base_x0`）。x0 > base_x0 + 15pt 的 block 视为子步骤。

### 步骤边界识别（第一遍）

遍历 blocks，遇到以下条件时切分为新步骤：
- `step_pattern == "main_step"` 且 `x0 ≤ base_x0 + 15pt`，或
- `is_title=True` 且当前组已有内容

`is_warning=True` 的 block、table_block 归入当前组，不触发切分。切分结果为 0 时，全部 blocks 作为 1 条 child。

### 组内处理（第二遍）

- `is_warning=True` → 追加到 warnings 列表
- `len(text) ≤ 6` 且无 step_pattern、is_title、branch_type → 过滤（UI 按钮标签）
- `step_pattern` 不为 None 且 `x0 > base_x0 + 15pt` → 追加到 sub_steps 列表（含 text、step_pattern、x0）
- `branch_type` 不为 None → 进入分支模式；conditional 分支依次填入 branch_yes / branch_no
- 其余 → 追加到 text_parts，拼接为 content
- table_block 跳过

content 和 sub_steps 均为空时跳过该组，不生成 child。

### child_document 字段

`_id`（`child_{task_id}_{prefix}{step_num:04d}`，prefix 默认 "s"，补充解析器用 "sp"）、`project`、`parent_id`、`task_id`、`doc_type="procedural"`、`step_num`、`content`（主步骤文字拼接）、`sub_steps`（子步骤列表）、`warnings`、`branch_yes`、`branch_no`、`enhanced_context`、`images`（初始空列表）、`image_ocr_texts`（初始空列表）、`bbox`（组内第一个有效 bbox）、`metadata`（含 page_num、page_width、page_doc_type，取首 block 所在页；合并 task_meta 中除 pdf_path 外的字段）。

---

## 解析器二：reference

优先从 table_blocks 按行解析：
- headers 非空但 rows 为空 → 单行表格误提升，将 headers 作为一条数据行处理，headers 清空
- headers 为空时用列序号补位（"列1"、"列2"…）
- 跳过全空行
- 非空 headers 与非空 cells 数量一致时生成 raw_row 字典，content 拼接为 "header：cell" 格式；否则 raw_row={}，content 直接拼接非空 cells
- `is_unused`：行中任意单元格含"未使用"

**降级**：table_blocks 解析后 children 为空（无有效行）时，对 text_blocks 按 bbox.y0 升序，每条作为一行，raw_row={}，is_unused=False。

### child_document 字段

同 procedural，差异字段：`doc_type="reference"`、`row_num`（与 step_num 相同值）、`is_unused`、`raw_row`（headers→cells 字典或空字典）；无 sub_steps 字段。id_prefix 默认 "r"。

---

## enhanced_context 拼接

- 有 chapter_name：`system_category > chapter_name > content`
- 无 chapter_name：`system_category > component > doc_type_folder > content`

空字段自动跳过。

---

## 图文关联

图文关联在章节范围内执行，只使用当前章节页面对应的 image_records。**所有坐标在同一 PDF 坐标系，直接计算中心点欧氏距离。**

每张图片依次按以下规则关联，命中即停止：

**procedural 大图前置判断**：图片高度 > 页面高度 × 33% 且图片中心 y < 页面高度 / 2 → 挂 parent 的 overview_images，不进入后续步骤。

**reference 连接器图逻辑**：
- 同页无有效 bbox 的 child → 挂 parent
- 该页所有 valid child（有 bbox）的 images 均为空（页面第一张图）→ 挂该页所有同页 child
- 后续图 → 找距离最近的 valid child

**procedural 三级优先级**：
1. 显式引用：`text_references` 不为空，找同页有 bbox 的 child 中 bbox 距离最近者
2. 同页最近：
   - `layout_type="standard"`：全页找 bbox 中心点最近的 child
   - `layout_type="image_left_text_right"`：只在 `child.bbox.x0 > img_bbox.x2`（图片右边界以右）的 child 中找，右侧无 child 时退回全页
   - `layout_type="double_column"`：图片中心 x < 页面宽度/2 为左栏，≥ 为右栏，只在同栏 child 中找，同栏无 child 时退回全页
3. 跨页关联：图在第 N 页，上一页最后一个 child 的 content 含"见下图|如下图|图示如下"
4. 兜底：挂 parent 的 overview_images

**关联结果写入**：命中的 child 的 `images` 追加 `{"path": local_path, "caption": caption}`；`image_ocr_text` 非空时追加到 `image_ocr_texts`。挂 parent 同理。更新 image_record 的 `link_status`（linked / parent_linked）。

---

## 收尾

图文关联完成后更新 parent 的 `child_count`。写入 MongoDB 后逐条更新 image_records 的 link_status。

索引：
- child_documents：`(parent_id, step_num)`、`(project, index_status)`
- parent_documents：`task_id`（非唯一，一个 task 可有多个章节 parent）、`project`

---

## resume 逻辑

`--resume` 时，parent 存在 **且** 该 task 有 child_documents → 视为完成跳过；parent 存在但 child_count=0（上次写入失败）→ 重跑。

---

## 异常处理

| 情况 | 处理方式 |
|------|---------|
| raw_pages 为空或全为 skip 页 | 标记 structure_status=failed，跳过 |
| 步骤切分后 child 数为 0 | 全部内容作为 1 条 child |
| table_headers 为空 | 用列序号补位（"列1"、"列2"…） |
| reference 解析后 children 为空 | 降级到 text_blocks 逐行 |
| child.bbox 为空列表 | 跳过该 child 参与的图文关联距离计算 |
| 双栏/右侧分区无 child | 退回全页查找最近 child |
| 图文关联全部失败 | child 照常写入，images 字段为空列表 |
| MongoDB 写入失败 | 重试 3 次，仍失败标记 structure_status=failed |

---

## 约束

- 不读 PDF 文件，只从 MongoDB 读 raw_pages（按 page_num 升序）
- 不操作 Zilliz，不做向量化
- `page_doc_type="skip"` 的页面不参与 all_blocks 拼接，不参与图文关联
- 图文关联全部在 PDF 坐标系内完成，不做任何坐标转换
- enhanced_context 只拼基础结构，术语扩展由 Agent-3 处理
- 幂等性：重复执行时先删该 task_id 的旧 parent_documents 和 child_documents
