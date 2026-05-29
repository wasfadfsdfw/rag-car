# Findings & Decisions

## Requirements
- Multi-agent RAG system for automotive repair manuals
- Offline ingestion pipeline (Agents 1-3) + online retrieval pipeline (Agents 4-5)
- First project: accord_2016_fhev — 6,168 PDFs, all digital (no OCR)
- 200+ concurrent users on retrieval side
- All coordinates stay in PDF coordinate space — no conversions between agents
- BM25 must refit from scratch across all projects when new project added (IDF weights change)
- Circuit diagram pages (page_doc_type=skip) excluded from indexing entirely
- System is idempotent — every agent supports --resume, safe to rerun
- New vehicle models: append to projects.yaml only, no code changes

## Agent-1 (Parser) 已修复
- **`_count_color_kinds`**: 改为 `sum(1 for color if color in text)` — 计数不同颜色词
- **`_sort_blocks`**: 参数从 `layout_columns` 改为 `layout_type`；`image_left_text_right` 分支用双指针交错合并
- **split分界线**: 回退到 `page_width/2`（x0中位数在右栏块数多时会落入右栏）
- **调用顺序**: `_detect_layout_type` 先于 `_sort_blocks` 执行
- **`_detect_layout_type`**: 复合条件 `narrow_left≤10 AND gap≥5%` 区分 procedural 和 true double_column

## Agent-1 (Parser) 待修复
- **Line-level merging**: 两类未合并情况：
  1. 同 fitz block 内跨行续行（"使车辆在高电气负载…处于" + "ACCESSORY 模式"）
  2. 同 y 坐标不同 block 的步骤编号与内容（"‐2." + "使用 HDS 清除 DTC。"）

## Agent-2 (Structurer) Known Issues
- Dead code in `_flush_page` — needs removal
- Branch target extraction bug — details TBD from code inspection
- Aggressive chapter splitting on page headers — overly splits structure
- Sub-step vs main-step distinction: use `bbox[0]` x0 coordinate in Agent-2 (NOT Agent-1)

## Technical Decisions
| Decision | Rationale |
|----------|-----------|
| Coordinates always in PDF space | Prevents conversion errors across agent boundaries |
| BM25 refit from scratch | IDF weights are corpus-global; incremental update would be wrong |
| Sub-step detection in Agent-2 via x0 | Structural semantics belong in Structurer, not Parser |
| page_doc_type=skip for circuit diagrams | Diagrams not indexable; skip before embedding |
| MongoDB + Zilliz | Structured store + vector store |
| BGE-M3 via SiliconFlow | Embedding model chosen for multilingual/technical domain |

## layout检测数据结论（200个PDF采样）
- **True double_column** (reference/DTC表格页): narrow_left 块数 11–73，gap 分布全域
- **image_left_text_right** (procedural 主步骤+子步骤页): narrow_left 块数 1–9，gap ≥ 5%
- 两类在 narrow_left 上无重叠 → 单一 gap threshold 不可靠，复合条件稳定
- narrow_left = 排除宽度 > page_width×50% 的跨栏块后的左侧块数

## Agent-2 待处理（来自Parser验证发现）
- UI按钮标签（"清除 DTC"、"DTC (HEV)"）：极短文本、无step_pattern，Agent-2 过滤
- 表格标题关联：标题块 y 坐标紧靠 table_block bbox 顶边，Agent-2 识别为 caption

## Resources
- Parser source: `D:\successcode-4-27\Agent-1-Parser\parser.py`
- Agent-2 source: (path TBD)
- CLAUDE.md specs for Agents 3-5: (path TBD)
- projects.yaml: (path TBD)

## Visual/Browser Findings
-

---
*Update this file after every 2 view/browser/search operations*
*This prevents visual information from being lost*
