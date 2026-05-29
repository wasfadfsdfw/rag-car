# DTC 故障码结构化流式接口文档

## 服务地址

- **外网地址**: `https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443`

---

## 接口：POST `/query/dtc/json/stream`

结构化流式接口。每个 Active 故障码生成完毕后推送一个完整 JSON 对象，多码时依次推送，最后推送 done 事件。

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
  "top_k": 5,
  "language": "ZH"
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
| `top_k` | int | 否 | 检索数量，默认 5，范围 1-20 |
| `language` | string | 否 | 输出语言，默认 `ZH`，支持：`EN` `DE` `ES` `FR` `NL` `CS` `DA` `FI` `HU` `IT` `NO` `PL` `PT` `RU` `SV` `ZH` |

---

## SSE 事件说明

### 故障码数据事件

每个 Active 故障码处理完毕后推送一个完整 JSON 对象（无 `event` 字段）：

```json
{
  "dtc_header": {
    "brand": "Toyota",
    "code": "P0300",
    "description": "Random/Multiple Cylinder Misfire Detected"
  },
  "navigation": [
    {"id": "definition", "label": "故障定义"},
    {"id": "symptoms",   "label": "故障现象"},
    {"id": "test_steps", "label": "诊断步骤"},
    {"id": "diagrams",   "label": "参考示意图"},
    {"id": "videos",     "label": "参考视频"}
  ],
  "sections": [
    {
      "id": "definition",
      "title": "故障定义",
      "type": "text",
      "content": "故障代码 P0300 表示发动机控制系统检测到随机或多缸失火..."
    },
    {
      "id": "symptoms",
      "title": "故障现象",
      "type": "text",
      "content": "车辆可能出现怠速不稳、加速无力、油耗增加..."
    },
    {
      "id": "test_steps",
      "title": "诊断步骤",
      "type": "text",
      "content": "1. 将车辆转为 ON 模式\n2. 使用 HDS 检查 DTC\n3. ..."
    },
    {
      "id": "diagrams",
      "title": "参考示意图",
      "type": "media",
      "items": [
        {
          "media_type": "image",
          "title": "传感器位置图",
          "description": "所在步骤的文字内容",
          "url": "https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/images/..."
        }
      ]
    },
    {
      "id": "videos",
      "title": "参考视频",
      "type": "media",
      "items": []
    }
  ]
}
```

> - `navigation` 的 `label` 随 `language` 参数变化
> - `diagrams.items` 来自手册原始图片，无图片时为空数组
> - `videos.items` 暂无数据，固定为空数组
> - 手册未命中时，`definition` 内容开头会加 ⚠️ 免责声明

### done 事件

所有故障码处理完毕后推送：

```json
{"event": "done", "elapsed_ms": 4200}
```

---

## 多码推送顺序

多个 Active 故障码时，输出**一个**融合分析 JSON 对象（不是每个码单独推送），然后推送 done：

```
data: { 融合分析完整对象 }

data: {"event": "done", "elapsed_ms": 8500}
```

多码的 JSON 结构与单码相同，但章节内容不同：

```json
{
  "dtc_header": {
    "brand": "Toyota",
    "code": "P0300, P0730",
    "description": "P0300(Random/Multiple Cylinder Misfire Detected), P0730(Incorrect Gear Ratio)"
  },
  "navigation": [
    {"id": "dtc_explain",  "label": "故障码解释"},
    {"id": "root_cause",   "label": "故障原因分析"},
    {"id": "consequences", "label": "可能导致的问题"},
    {"id": "solution",     "label": "解决方案"},
    {"id": "diagrams",     "label": "参考示意图"},
    {"id": "videos",       "label": "参考视频"}
  ],
  "sections": [
    {"id": "dtc_explain",  "title": "故障码解释",     "type": "text", "content": "P0300 表示...P0730 表示...两者可能存在关联..."},
    {"id": "root_cause",   "title": "故障原因分析",   "type": "text", "content": "同时出现的可能原因..."},
    {"id": "consequences", "title": "可能导致的问题", "type": "text", "content": "如不及时处理..."},
    {"id": "solution",     "title": "解决方案",       "type": "text", "content": "优先处理顺序..."},
    {"id": "diagrams",     "title": "参考示意图",     "type": "media", "items": [...]},
    {"id": "videos",       "title": "参考视频",       "type": "media", "items": []}
  ]
}
```

> - 多码时 `navigation` 和 `sections` 的 id/label 与单码不同（融合分析4章节）
> - `diagrams.items` 合并所有 Active 故障码的手册图片
> - History 故障码不单独推送，仅作为背景信息带入 LLM prompt

---

## 前端处理示例

```javascript
async function queryDtcJsonStream(vehicle, systems, language = 'ZH') {
  const response = await fetch('https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/query/dtc/json/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ vehicle, systems, language })
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder();

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    const text = decoder.decode(value);
    for (const line of text.split('\n')) {
      if (!line.startsWith('data: ')) continue;
      const data = JSON.parse(line.slice(6));

      if (data.event === 'done') {
        console.log(`完成，耗时 ${data.elapsed_ms}ms`);
        break;
      }

      // 每个故障码的完整数据
      renderDtcReport(data);  // data 就是前端示例中的完整 JSON 结构
    }
  }
}

function renderDtcReport(data) {
  // data.dtc_header  → 故障码标题栏
  // data.navigation  → 导航菜单
  // data.sections    → 按 id 渲染各区域
  data.sections.forEach(section => {
    if (section.type === 'text') {
      renderTextSection(section.id, section.title, section.content);
    } else if (section.type === 'media') {
      renderMediaSection(section.id, section.title, section.items);
    }
  });
}

// 单码调用示例
queryDtcJsonStream(
  { make: 'Honda', model: 'Accord', year: 2016, engine: '2.0T' },
  [{ name: 'VSA System', faultCodes: [
    { code: 'C0051', status: 'Active', description: 'Steering Angle Sensor Circuit' }
  ]}],
  'ZH'
);

// 多码调用示例（英文输出）
queryDtcJsonStream(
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
  'EN'
);
```

---

## 错误说明

| HTTP 状态码 | 说明 |
|-------------|------|
| 200 | 成功（SSE 流） |
| 400 | 未提供故障码 |
| 500 | 服务内部错误 |
