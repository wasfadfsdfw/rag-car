# Progress Log

## Session: 2026-05-18

### 完成的工作
- model_server.py 5个函数默认模型路径改为 modelscope/huggingface 本地路径
- run_orchestrator.py argparse 默认路径同步更新
- run_orchestrator.py 连接 Zilliz 后自动 load_collection
- start_services.sh：BASE_URL 更新、统一用 $PYTHON 变量（ragenv 绝对路径）、去掉多余 conda activate
- /query/stream 加入 DTC 精确匹配逻辑（正则检测故障码 → MongoDB → 降级向量检索）
- 修复 MongoDB ObjectId 类型问题（hit_parent_ids 保留 ObjectId）
- DTC prompt 优化：每节150字、禁止简短列表、统一7个章节格式
- /query/dtc/stream 重构：单码/多码模式、每码单独检索
- 加入 vehicle.engine、systems[].name、faultCodes[].description 到 prompt
- 加入 language 字段（16种语言），LLM 指令改为英文
- meta 事件结构化（dtc_codes/history_codes 对象数组，含 vehicle/language）
- API_DOC.md 全面更新，服务地址更新为 u879384-053z-2533b9bf
- index.html 移动端适配（viewport、-webkit-fill-available）

### 当前状态
- 服务地址：https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443
- /query/dtc/stream 接口已完善，等待同事前端对接测试

---

## Session: 2026-05-22

### 完成的工作
- 新增 POST /query/dtc/json/stream 接口（结构化流式，按前端 JSON 格式输出）
- 单码：5个章节完整输出（definition/symptoms/test_steps/diagrams/videos）
- 多码：融合分析1个JSON对象（dtc_explain/root_cause/consequences/solution/diagrams/videos）
- _nav_labels 补全 16 种语言（CS/DA/FI/HU/NO/PL/SV 之前缺失）
- _multi_sections_json 补全 16 种语言
- _disclaimer_map 新增 16 种语言，免责声明不再英文硬编码
- steps_text 非中文时 LLM 翻译手册原文步骤，确保语言统一
- 清理旧 /query/dtc/json 接口残留代码
- API_DOC_DTC_JSON.md 更新为新格式
- start_services.sh BASE_URL 更新为 u879384-8b13-18bca8d4（修复图片 URL 问题）
- API_DOC_DTC.md 前端示例 URL 更新

### 当前状态
- 服务地址：https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443
- /query/dtc/json/stream 接口完成，待重启服务验证图片 URL 和多语言输出

---

## Session: 2026-05-28

### 完成的工作
- 修复图片提取逻辑：改为优先取 path 字段（数据库存 path 不是 url）
- 图片 URL 去重（同一 URL 只保留第一次出现）
- 图片 title/description 非中文时 LLM 翻译
- steps_text 翻译 prompt 加强（Do NOT keep any Chinese characters）
- def_text/sym_text prompt 加强格式约束（no markdown, no bullet points, no bold）
- fusion_prompt 加强格式约束（STRICT FORMAT RULES）
- 视频搜索链接：搜索词改用 code 替代 desc，避免中文混入
- _repair_word 多语言映射（16种语言）
- desc 字段非中文时 LLM 翻译（单码和多码）
- start_services.sh BASE_URL 更新为 u879384-y2lv-b36c9aaf

### 当前状态
- 服务地址：https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443
- 多语言输出基本统一，图片去重完成，视频搜索链接正确
- 待确认：语言统一问题是否完全解决


### Phase 1: Requirements & Architecture
- **Status:** complete
- Actions taken:
  - Gathered full system requirements from user
  - Documented agent architecture (5 agents, offline + online)
  - Recorded all constraints (coordinates, BM25, idempotency, extensibility)
  - Created task_plan.md, findings.md, progress.md
- Files created/modified:
  - task_plan.md (created)
  - findings.md (created)
  - progress.md (created)

### Phase 2: Agent-1 (Parser) — Debugging & Stabilization
- **Status:** in_progress
- Started: 2026-04-29
- Actions taken:
  - Fixed `_count_color_kinds`: `sum(1 for color if color in text)` — counts distinct, not occurrences
  - Fixed `_sort_blocks` signature: param renamed `layout_columns` → `layout_type`
  - Fixed `image_left_text_right` sort: dual-pointer interleave by y-coordinate
  - Fixed `_sort_blocks` split: reverted x0-median → `page_width/2` (median breaks when right-col blocks outnumber left-col)
  - Fixed call order: `_detect_layout_type` now runs before `_sort_blocks`
  - Fixed `_detect_layout_type`: replaced single gap threshold with compound condition `narrow_left≤10 AND gap≥5%`
    - Data-validated on 200 sampled PDFs; true double_column has narrow_left 11–73, procedural has 1–9, no overlap
    - Previous threshold 20% → 15% both failed; compound condition is data-grounded
  - Validated on 3 real PDFs: 除雾器通风装饰件, 冷却液温度传感器, 智能钥匙蜂鸣器 — all correct
  - Inspected 2 more: EPS-LKAS DTC故障排除, 12V蓄电池症状故障排除 — correct layout; identified UI button labels and table caption association as Agent-2 tasks
  - Remaining: line-level merging (wrap续行 + 同行步骤编号合并)
- Files created/modified:
  - Agent-1-Parser/parser.py (5 fixes applied)

## Test Results
| Test | Input | Expected | Actual | Status |
|------|-------|----------|--------|--------|
| image_left_text_right 排序 | 除雾器通风装饰件.pdf | 子步骤跟在主步骤后 | 正确 | ✓ |
| image_left_text_right 排序 | 冷却液温度传感器.pdf | 子步骤跟在主步骤后 | 正确 | ✓ |
| image_left_text_right 排序 | 智能钥匙蜂鸣器.pdf | 子步骤跟在主步骤后 | 正确 | ✓ |
| double_column 识别 | EPS-LKAS DTC.pdf | double_column (narrow_left=26) | 正确 | ✓ |
| double_column 识别 | 12V蓄电池.pdf p0 | double_column (narrow_left=27) | 正确 | ✓ |

## Error Log
| Timestamp | Error | Attempt | Resolution |
|-----------|-------|---------|------------|
| 2026-04-29 | _count_color_kinds counts occurrences not distinct | 1 | Fixed |
| 2026-04-29 | _sort_blocks x0中位数在块数不均时落入右栏 | 1 | Fixed: 改回page_width/2 |
| 2026-04-29 | _detect_layout_type gap 20% threshold漏判(gap=17.8%) | 1 | Fixed: 改为compound条件 |
| 2026-04-29 | _detect_layout_type gap 15% threshold仍不稳定 | 2 | Fixed: 数据验证后改为narrow_left≤10+gap≥5% |
| 2026-04-29 | Line-level merging 跨行续行未合并 | 1 | Pending |

## 5-Question Reboot Check
| Question | Answer |
|----------|--------|
| Where am I? | Phase 2 — Agent-1 Parser，line-level merging 是唯一未完成项 |
| Where am I going? | 完成 line merge → Phase 3 Agent-2 fixes |
| What's the goal? | 完整 ingestion+retrieval pipeline，accord_2016_fhev，200+ 并发 |
| What have I learned? | layout检测需数据验证而非推理猜阈值；见findings.md |
| What have I done? | 5个parser.py fixes；5个真实PDF验证通过 |

---
*Update after completing each phase or encountering errors*
