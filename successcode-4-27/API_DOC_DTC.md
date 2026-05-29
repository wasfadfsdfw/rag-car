# DTC 故障码查询接口文档

## 服务地址

- **外网地址**: `https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443`

---

## 接口：POST `/query/dtc/stream`

SSE 流式接口，事件顺序：`meta` → `sections` → `token` → `done`

### 请求体

```json
{
  "vehicle": {
    "make": "Toyota",
    "model": "Camry",
    "year": 2025,
    "engine": "2.5L"
  },
  "systems": [
    {
      "name": "Engine Control System",
      "faultCodes": [
        {"code": "P0300", "status": "Active", "description": "Random/Multiple Cylinder Misfire Detected"},
        {"code": "P0171", "status": "History", "description": "System Too Lean (Bank 1)"}
      ]
    },
    {
      "name": "Transmission Control System",
      "faultCodes": [
        {"code": "P0730", "status": "Active", "description": "Incorrect Gear Ratio"}
      ]
    }
  ],
  "session_id": "abc123",
  "top_k": 5,
  "language": "EN"
}
```

### 参数说明

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `vehicle` | object | 否 | 车辆信息（make/model/year/engine） |
| `systems` | array | 是 | 故障系统列表 |
| `systems[].name` | string | 是 | 系统名称，带入 LLM 作为故障背景 |
| `systems[].faultCodes[].code` | string | 是 | 故障码（如 P0300） |
| `systems[].faultCodes[].status` | string | 是 | `"Active"` 或 `"History"` |
| `systems[].faultCodes[].description` | string | 否 | 故障码描述 |
| `session_id` | string | 否 | 会话 ID（多轮对话） |
| `top_k` | int | 否 | 检索数量，默认 5，范围 1-20 |
| `language` | string | 否 | 输出语言，默认 `ZH`，支持：`EN` `DE` `ES` `FR` `NL` `CS` `DA` `FI` `HU` `IT` `NO` `PL` `PT` `RU` `SV` `ZH` |

---

## 处理逻辑

- `Active` 故障码：每个单独检索，生成报告
- `History` 故障码：仅作背景信息带入 prompt，不单独检索
- **单码**（1个Active）：完整输出 7 个章节，每节 150 字以上
- **多码**（2个以上Active）：每个故障码输出摘要（每节 1-2 句）

### 输出章节格式

```
## 故障定义
## 故障现象
## 电路系统检查
## 电路系统测试
## 部件测试
## 维修指南
## 参考视频
```

---

## SSE 事件说明

### 事件 1：meta

**单码示例（`mode: "single"`）：**

```json
{
  "event": "meta",
  "mode": "single",
  "vehicle": "2025 Toyota Camry 2.5L",
  "language": "EN",
  "dtc_codes": [
    {"code": "P0300", "description": "Random/Multiple Cylinder Misfire Detected", "system": "Engine Control System"}
  ],
  "history_codes": [
    {"code": "P0171", "description": "System Too Lean (Bank 1)", "system": "Engine Control System"}
  ]
}
```

**多码示例（`mode: "multi"`）：**

```json
{
  "event": "meta",
  "mode": "multi",
  "vehicle": "2025 Toyota Camry 2.5L",
  "language": "EN",
  "dtc_codes": [
    {"code": "P0300", "description": "Random/Multiple Cylinder Misfire Detected", "system": "Engine Control System"},
    {"code": "P0730", "description": "Incorrect Gear Ratio", "system": "Transmission Control System"}
  ],
  "history_codes": [
    {"code": "P0171", "description": "System Too Lean (Bank 1)", "system": "Engine Control System"}
  ]
}
```

| 字段 | 说明 |
|------|------|
| `mode` | `"single"` 单码完整报告 / `"multi"` 多码摘要 |
| `vehicle` | 车辆信息字符串 |
| `language` | 实际使用的语言代码 |
| `dtc_codes` | Active 故障码列表，每项含 code / description / system |
| `history_codes` | History 故障码列表，结构同上 |

### 事件 2：sections

包含各故障码对应手册文档的原始步骤、图片、表格。

```json
{
  "event": "sections",
  "sections": [
    {
      "title": "文档标题",
      "overview_images": [{"url": "...", "caption": "..."}],
      "steps": [
        {
          "step_num": 1,
          "content": "步骤内容",
          "is_hit": true,
          "images": [{"url": "...", "caption": "..."}],
          "tables": [],
          "warnings": ["注意事项"],
          "sub_steps": []
        }
      ]
    }
  ]
}
```

### 事件 3+：token

LLM 逐 token 流式输出，拼接后为完整报告。

```json
{"event": "token", "text": "## 故障定义\n"}
```

### 事件 N：done

```json
{"event": "done", "elapsed_ms": 3200}
```

---

## 前端集成示例

```javascript
async function queryDtcStream(vehicle, systems, sessionId, language = 'ZH') {
  const response = await fetch('https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/query/dtc/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ vehicle, systems, session_id: sessionId, language })
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let fullAnswer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    const text = decoder.decode(value);
    for (const line of text.split('\n')) {
      if (!line.startsWith('data: ')) continue;
      const data = JSON.parse(line.slice(6));
      switch (data.event) {
        case 'meta':
          console.log(`模式: ${data.mode}, 语言: ${data.language}, 车辆: ${data.vehicle}`);
          console.log(`Active: ${data.dtc_codes.map(c => `${c.code}[${c.system}]`).join(', ')}`);
          break;
        case 'sections':
          renderSections(data.sections); // 渲染手册原始步骤
          break;
        case 'token':
          fullAnswer += data.text;
          document.getElementById('answer').textContent = fullAnswer; // 流式显示报告
          break;
        case 'done':
          console.log(`完成，耗时 ${data.elapsed_ms}ms`);
          break;
      }
    }
  }
}

// 多故障码调用示例（英文输出）
queryDtcStream(
  { make: 'Toyota', model: 'Camry', year: 2025, engine: '2.5L' },
  [
    { name: 'Engine Control System', faultCodes: [
      { code: 'P0300', status: 'Active', description: 'Random/Multiple Cylinder Misfire Detected' },
      { code: 'P0171', status: 'History', description: 'System Too Lean (Bank 1)' }
    ]},
    { name: 'Transmission Control System', faultCodes: [
      { code: 'P0730', status: 'Active', description: 'Incorrect Gear Ratio' }
    ]}
  ],
  'user_123',
  'EN'
);

// 单故障码调用示例（中文输出）
queryDtcStream(
  { make: 'Honda', model: 'Accord', year: 2016, engine: '2.0T' },
  [
    { name: 'VSA System', faultCodes: [
      { code: 'C0051', status: 'Active', description: 'Steering Angle Sensor Circuit' }
    ]}
  ],
  'user_456',
  'ZH'
);
```

---

## 错误说明

| HTTP 状态码 | 说明 |
|-------------|------|
| 200 | 成功 |
| 400 | 参数错误 |
| 500 | 服务内部错误 |
