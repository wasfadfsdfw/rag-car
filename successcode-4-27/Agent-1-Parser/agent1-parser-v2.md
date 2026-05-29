# CLAUDE.md — Agent-1 Parser（扫描 + 解析 Agent）

## 职责

**两件事顺序完成：**

1. **扫描**：递归遍历车型根目录，收集所有 PDF 路径，提取路径元数据，生成 task_queue.json。不打开任何 PDF 文件。
2. **解析**：按 task_queue 逐个打开 PDF，一次完成 pdf_type 识别 → 逐页 doc_type 识别 → 内容提取 → 写入 MongoDB。

doc_type 判断粒度为**页面级别**，每页独立判断是否为电路图页、reference 页或 procedural 页。不存在 PDF 级别的 reference/procedural 分类。

不做结构化，不判断步骤逻辑，不操作 Zilliz。

---

## 阶段一：扫描

### 输入 / 输出

**输入**：`project_id`、`root_dir`（车型根目录绝对路径）

**输出**：`./task_queue_{project_id}.json`、`./logs/{project_id}/agent1_scan.log`

### 路径元数据提取

对每个 PDF 路径，从 `pdf_path.relative_to(root_dir).parts` 按位置提取：

- `parts[0]` → `system_category`（始终第一层）
- `parts[-1]` → `file_name`（始终最后一层）
- `parts[-2]` → `doc_type_folder`（始终倒数第二层）
- `parts[1:-2]` → `middle_parts`（中间层）：
  - 长度 0 → `sub_system=""`，`component=""`
  - 长度 1 → `component=middle_parts[0]`
  - 长度 2 → `sub_system=middle_parts[0]`，`component=middle_parts[1]`
  - 长度 >2 → `sub_system=middle_parts[0]`，`component=middle_parts[-1]`，`extra_path` 为中间剩余层拼接

路径层级 < 2 时跳过该文件，记录 warning。

**文件名章节编号**：正则 `^\d+[\s\-_]?(.+)\.pdf$` 匹配成功时，额外提取 `chapter_num`（序号补零两位）和 `chapter_name`，供 Agent-2 拼接 enhanced_context 使用。

### task_queue 结构

每条 task 字段：`task_id`（`{project_id}_{四位序号}`，从 0001 起）、`pdf_path`（绝对路径）、`metadata`（路径元数据，`pdf_type` 初始为 `"pending_detection"`）、`skip_reason`（初始 `""`）、`parse_status / structure_status / index_status`（初始均为 `"pending"`）、`error_log`（初始空列表）。

所有 PDF 都分配 task_id。阶段一不写 `skip_reason`，不将任何任务设为 skipped。

### 扫描日志

写入 `agent1_scan.log`：扫描时间、根目录、PDF 总数、按 `system_category`（第一层）统计的分布、异常数量。

### 异常处理

| 情况 | 处理方式 |
|------|---------|
| root_dir 不存在 | 立即停止报错 |
| 根目录下无 PDF | 立即停止报错 |
| 路径层级 < 2 | 跳过该文件，记录 warning，继续 |
| task_queue 已存在 | 停止，提示使用 --resume 或手动删除 |

### 返回给 Orchestrator

```json
{ "status": "done", "total": 325, "output_path": "./task_queue_accord_2016_fhev.json" }
```

---

## 阶段二：解析

### 输入 / 输出

**输入**：task_queue 中 `parse_status=pending` 的任务

**输出**：
- 更新 task 的 `metadata.pdf_type`、`skip_reason`、`parse_status`
- 写入 MongoDB 的 `raw_pages`（每页一条，含 `page_doc_type` 字段）和 `image_records`（每张图片一条）

### PDF 打开原则

**每个 PDF 只打开一次**。打开后依次完成 Step 1 ~ Step 4，所有识别步骤复用已打开的页面对象，不重复读取。

---

### Step 1：识别 pdf_type

对全部页面均匀采样（间隔取样，最多采 10 页），检查每页是否存在**覆盖页面面积 80% 以上的嵌入光栅图片**：
- 采样页中比例 ≥ 50% 满足此条件 → `scanned`
- 否则 → `digital`

用光栅图片覆盖面积而非字符数，是为了正确识别带 OCR 文字层的扫描件（此类文件有可提取文字但本质是扫描版）。检测失败默认 `digital`，记录 warning。

---

### Step 2：digital 版逐页电路图检测（scanned 跳过此步骤）

**scanned 版在 Step 2 不做任何判断**，推迟到 Step 3 第二阶段完成后执行，见"Step 3 — scanned 版逐页 page_doc_type 判断"。

**digital 版在 Step 2 只做电路图检测（skip vs non-skip）**，判定为 non-skip 的页面将在 Step 3 第二阶段完成后再做 reference/procedural 打分。电路图检测只需要矢量图形数据，不依赖文字提取，可以在 Step 3 之前执行。

**连续页优化（控制 VLM 调用量）**：同一 PDF 内，如果连续 3 页及以上的电路图检测规则结论相同（都明确是电路图或都明确不是），后续连续同结论的页面直接沿用，不重复进 VLM。连续页优化**只作用于电路图检测阶段（skip vs non-skip）**，reference/procedural 打分每页独立执行，不做连续页沿用。遇到规则结论变化时重新判断。

#### 电路图检测（每页独立执行）

采用"规则优先 + VLM 兜底"三步策略：

**第一步：图形数量门槛**
该页矢量图形总数（线段 + 小矩形，小矩形指面积低于代码配置阈值的矩形，大矩形不计入），< 50 直接排除，判为非电路图页，继续下一页。

**第二步：水平垂直图形比例**
统计该页所有线段和小矩形的四条边中，角度在 [0°±5°] 或 [90°±5°] 范围内的比例：
- 比例 > 70% → 规则明确判为电路图页（`page_doc_type="skip"`）
- 比例 < 30% → 规则明确排除，判为非电路图页，继续下一页
- 比例 30%~70% → 规则不确定，进入第三步

**第三步：VLM 裁决**
将该页渲染为图片，调用 VLM（硅基流动视觉模型或本地 Qwen-VL），超时 ≤ 10 秒：

```
这是一张汽车维修手册页面的截图。请判断它是否是电路图（表示电气连接关系、包含连接导线和电气元件符号、线条呈水平/垂直网格状）。只回答"是电路图"或"不是电路图"。注意：包含零件爆炸图、部件位置标注图、安装示意图的页面不是电路图，即使其中有箭头和线条。
```

返回"是电路图" → `page_doc_type="skip"`；返回"不是电路图" → 判为非电路图页，继续下一页；调用失败 → 默认判为非电路图页，记录 warning。

电路图页不提取任何内容，不写 raw_page，不提取图片，不写 image_record。

**non-skip 页的 reference/procedural 打分**推迟到 Step 3 第二阶段完成后执行，见下方"Step 3 后：逐页 page_doc_type 最终判断"。digital 版所有页均为 skip 时直接跳过 Step 3。

---

### Step 3：完整内容提取

Step 3 分两个阶段执行：**第一阶段**按 pdf_type 获取原始内容，**第二阶段**对两种 pdf_type 执行完全相同的后处理流程。

#### 第一阶段：原始内容获取（唯一区分 pdf_type 的地方）

**digital**：用 `page.get_text("dict")` 逐 span 提取，每个 span 记录 text、bbox、font_size、is_bold，置信度默认 1.0。过滤空字符串和单个标点，页眉页脚保留。

**scanned**：将每页渲染为 2 倍分辨率 PNG，PaddleOCR 识别，置信度 < 0.5 的结果跳过。OCR 返回坐标除以渲染倍率还原为 PDF 坐标系。每条识别结果记录 text、bbox、置信度；font_size 和 is_bold 均为空（classify_block() 的 is_title 判断在无 font_size 时退化为文字规则，见第二阶段）。

两者均输出格式一致的**原始 block 列表**：每条包含 text、bbox（PDF 坐标系）、confidence，digital 额外含 font_size、is_bold。

#### 第二阶段：统一后处理（digital 和 scanned 完全相同）

以下所有步骤对两种 pdf_type 完全相同，不再区分分支：

**1. classify_block()**：每条 block 调用 `shared/block_classifier.py` 的 `classify_block()` 补充分类字段：`is_title`、`step_pattern`（main_step / sub_step / sub_action / bullet）、`is_warning`、`branch_type`、`branch_target`、`degraded_table`。

`is_title` 规则：有 font_size 时，font_size ≥ 正文均值 × 1.2，或 is_bold 且长度 < 30 字符，或匹配步骤编号模式；无 font_size（scanned）时，仅用步骤编号模式和长度 < 20 字符且独占一行判断。

**2. 双栏检测**：统计该页所有 block 的 x 坐标中心点分布，如果明显聚集在左右两个 x 区间且中间空白间隔超过页面宽度的 10%，判定为双栏布局。双栏时先左栏从上到下再右栏从上到下；单栏按 y0 升序。结果写入 `layout_columns`（`"single"` 或 `"double"`）。双栏检测失败默认单栏按 y0 排序，记录 warning。

**3. 布局识别**：双栏页面 `layout_type` 固定写 `"double_column"`。单栏页面统计 block 落在右半部分的比例，> 60% 写 `"image_left_text_right"`，否则写 `"standard"`。

**4. 表格提取**：
- **有框线**：pdfplumber 检测框线，提取每个单元格的 bbox，再从原始 block 列表中找 bbox 与单元格 bbox 交集面积 / 单元格面积 > 50% 的 block，按 y 坐标顺序拼接为单元格文字。digital 和 scanned 均用此方法，不再单独用 pdfplumber 直接提取文字。
- **无框线**：按坐标聚类，≥ 3列×≥ 3行认定为表格，2 列区域在首个 block 标记 `degraded_table=True` 后作为普通文字保留。
- 提取失败则全部作为普通 text_blocks，记录 warning。
- 已归入表格的 block 从 text_blocks 中移除，避免重复。

**5. 图片提取**：见下方"图片提取（统一规则）"。

---

#### Step 3 后：逐页 page_doc_type 最终判断

Step 3 第二阶段完成后，digital 和 scanned 在此阶段的处理对称：

**digital**：电路图检测已在 Step 2 完成，此处只对 non-skip 页做 reference/procedural 打分。

**scanned**：Step 2 未做任何判断，此处先做电路图检测，再对 non-skip 页做 reference/procedural 打分。

*scanned 电路图检测（规则优先 + VLM 兜底）*：

- **规则排除**：该页 text_blocks 中步骤编号出现 ≥ 3 次，或操作动词（拆下/安装/检查/更换）累计出现 ≥ 5 次 → 明确不是电路图页，直接进入打分。阈值高于"出现一次"是为了避免 OCR 噪声触发误排除。
- **VLM 裁决**（规则无法排除时）：使用与 digital 版 Step 2 相同的 prompt 和超时设置。返回"是电路图" → `page_doc_type="skip"`；返回"不是电路图" → 进入打分；调用失败 → 进入打分，记录 warning。

`page_doc_type="skip"` 的页面：丢弃该页已提取的 text_blocks、table_blocks，并删除本地磁盘上已保存的图片 PNG 文件（image_records 此时尚未写入 MongoDB，无需删除数据库记录），不写 raw_page。

*reference / procedural 打分（digital 和 scanned 完全相同）*：

对 non-skip 页做内容打分，`final_score > 0` → `page_doc_type="reference"`，`≤ 0` → `page_doc_type="procedural"`：

**内容信号**：

| 信号 | 得分 |
|------|------|
| 该页有步骤编号（`^\d+[．.、]\s*\S` 开头的行） | -3 |
| 该页出现操作动词（拆下/安装/检查/更换/拆卸/断开/拧紧） | -1 |
| 该页出现端子相关词（端子/插接器/针脚/孔位/线束） | +1 |
| 该页检测到有框线表格 | +2 |
| 该页表头含参考关键词（端子名称/信号名/规格/标准值/说明） | +2 |
| 该页图片的 image_ocr_text 含表头关键词（端子名称/信号名/规格/标准值） | +2 |

检测异常默认 `procedural`，记录 warning。打分每页独立执行，不做连续页沿用。

**全页 skip 判断（digital 和 scanned 均在此步骤完成后执行）**：若该 PDF 所有页均为 skip，则 `skip_reason="circuit_diagram"`，`parse_status="skipped"`，停止处理，不进入 Step 4，不写任何 MongoDB 记录。

---

#### 图片提取（统一规则）

**digital** 的 `page_doc_type="skip"` 页面在 Step 2 已判定，Step 3 直接跳过，不执行图片提取。**scanned** 在 Step 3 统一提取图片，Step 3 后判定为 skip 的页面再删除已保存的 PNG 文件（见"Step 3 后逐页 page_doc_type 最终判断"一节）。

非 skip 页从原始 PDF 提取图片（digital 和 scanned 均从原始 PDF 提取，不从渲染图提取），过滤宽高 < 50px 的装饰性小图。

- **caption**：图片正下方 50px 内优先取"图/Fig/注"开头的文字，从 text_blocks 按坐标查找（digital 和 scanned 统一用 text_blocks）。
- **text_references**：仅 digital，在 text_blocks 中找图号精确引用和"如图所示/见图/见下图"等通用引用。scanned 始终为空列表。
- **图片内文字 OCR**：宽高均 ≥ 100px 的图片，将已保存的 PNG 传入 PaddleOCR，置信度 ≥ 0.5 的结果按从上到下顺序拼接为 `image_ocr_text`。OCR 失败或无有效结果时 `image_ocr_text=""`，记录 warning，不影响图片入库。

图片存储路径：`./images/{project}/{md5(system_category)[:12]}/{task_id}_p{page_num}_img{N}.png`

**坐标系**：本步骤输出的所有坐标统一为 PDF 坐标系（原始分辨率）。digital 模式 PyMuPDF 直接给出，scanned 模式 OCR 坐标在第一阶段已还原。Agent-2-Structurer 图文关联时两类坐标可直接比较距离，无需再转换。

---

### Step 4：写入 MongoDB

**raw_pages**（非 skip 页每页一条）：`task_id`、`project`、`page_num`、`pdf_type`、`page_doc_type`、`layout_type`、`layout_columns`、`page_width`、`page_height`、`metadata`（继承自 task）、`image_ids`（图片提取阶段按 page_num 归组后填入）、`text_blocks`、`table_blocks`（digital 和 scanned 统一格式，不再区分分支）。

电路图页（`page_doc_type="skip"`）不写 raw_page 记录。

**image_records**（非 skip 页每张图片一条）：`image_id`、`task_id`、`project`、`page_num`、`page_doc_type`、`bbox`、`width`、`height`、`local_path`、`caption`、`text_references`、`image_ocr_text`、`link_status="unlinked"`、`coord_system="pdf"`、`metadata`（继承自 task）。

成功后更新 task：`metadata.pdf_type`、`skip_reason`、`parse_status="done"`（所有页均 skip 时为 `"skipped"`）、`parsed_pages`（非 skip 页数）、`skipped_pages`（skip 页数）、`image_count`。

---

### 异常处理

| 情况 | 处理方式 |
|------|---------|
| PDF 损坏无法打开 | 标记 parse_status=failed，跳过 |
| pdf_type 检测失败 | 默认 digital，记录 warning，继续 |
| 某页 page_doc_type 检测异常 | 默认 procedural，记录 warning，继续 |
| 某页解析超时（>30秒）| 跳过该页，记录 warning，继续下一页 |
| OCR 返回空或全低置信度 | text_blocks=[]，记录 warning，继续 |
| VLM 调用失败（digital 或 scanned） | 默认进入打分阶段，记录 warning，不阻塞流程 |
| scanned 电路图页删除本地图片文件失败 | 记录 warning，page_doc_type 仍标记为 skip，残留文件由断点续跑时幂等删除 |
| 双栏检测失败 | 默认单栏按 y0 排序，记录 warning，继续 |
| 图片提取失败 | 跳过该图片，记录 warning，文字正常入库 |
| 图片 OCR 失败 | image_ocr_text=""，记录 warning，不影响入库 |
| 表格提取失败 | 文字作为普通 text_blocks 保留，记录 warning |
| MongoDB 写入失败 | 重试 3 次，仍失败标记 parse_status=failed |
| 图片保存路径无写权限 | 立即停止报错 |

---

## 约束

- 阶段一不打开任何 PDF 文件
- 阶段二每个 PDF 只打开一次，所有识别步骤复用已打开的页面对象
- doc_type 判断粒度为页面级别，每页独立得出 page_doc_type，不存在 PDF 级别的 reference/procedural 汇总
- 电路图页不写 raw_page，不提取图片，不写 image_record
- 双栏页面文字按左栏→右栏顺序排列，不按全页 y0 混排
- raw_pages 的 text_blocks 和 table_blocks 字段对 digital 和 scanned 格式完全相同，Agent-2 不需要区分 pdf_type
- 不做结构化判断，不切分步骤，不判断段落逻辑
- 不丢弃内容，包括页眉页脚、注意事项（电路图页除外）
- 所有坐标输出统一为 PDF 坐标系
- 幂等性：重复执行时先删该 task_id 的旧 raw_pages 和 image_records
- 只更新当前任务状态，不修改其他任务
- 不操作 Zilliz
