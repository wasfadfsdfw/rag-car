# Orchestrator API 文档

## 服务地址

- **外网地址**: `https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443`

---

## 接口列表

| 接口 | 方法 | 说明 |
|------|------|------|
| `/query` | GET/POST | 同步查询，返回完整结果 |
| `/query/stream` | GET | 流式查询，SSE 格式逐事件推送 |
| `/query/dtc/stream` | POST | DTC故障码流式查询，SSE格式 |
| `/health` | GET | 健康检查 |
| `/history/{session_id}` | GET | 获取会话历史 |
| `/history/{session_id}` | DELETE | 清除会话历史 |
| `/images/{path}` | GET | 静态图片访问 |

---

## 1. 同步查询 `/query`

### GET 方式

```
GET /query?query=空调压缩机怎么拆卸&project=accord_2016_fhev&session_id=abc123&top_k=5
```

**参数说明：**

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `query` | string | 是 | 用户问题 |
| `project` | string | 否 | 项目 ID，不传则查全部项目 |
| `session_id` | string | 否 | 会话 ID（多轮对话） |
| `top_k` | int | 否 | 检索数量，默认 5，范围 1-20 |

### POST 方式

```json
POST /query
Content-Type: application/json

{
  "query": "空调压缩机怎么拆卸",
  "project": "accord_2016_fhev",
  "session_id": "abc123",
  "top_k": 5
}
```

### 返回格式

```json
{
  "status": "success",
  "query": "空调压缩机怎么拆卸",
  "rewritten_query": "空调压缩机怎么拆卸",
  "answer": "根据维修手册，空调压缩机的拆卸步骤如下：\n1. 空调制冷剂 - 回收\n2. 维修塞 - 关闭\n...",
  "title": "空调压缩机拆卸和安装",
  "doc_type": "procedural",
  "steps_count": 12,
  "sections": [
    {
      "title": "空调压缩机拆卸和安装",
      "overview_images": [
        {"url": "https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/images/accord_2016_fhev/6ace317b96ae/accord_2016_fhev_0382_p1_img1.png", "caption": "空调压缩机位置"}
      ],
      "steps": [
        {
          "step_num": 1,
          "content": "空调制冷剂 - 回收",
          "is_hit": true,
          "images": [],
          "tables": [],
          "warnings": ["注意：回收制冷剂时佩戴护目镜"],
          "sub_steps": []
        },
        {
          "step_num": 2,
          "content": "维修塞 - 关闭",
          "is_hit": false,
          "images": [{"url": "https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/images/accord_2016_fhev/6ace317b96ae/accord_2016_fhev_0382_p1_img1.png", "caption": "维修塞位置"}],
          "tables": [],
          "warnings": [],
          "sub_steps": []
        }
      ]
    }
  ],
  "elapsed_ms": 2500
}
```

### 拒绝响应（意图识别不相关）

```json
{
  "status": "rejected",
  "message": "抱歉，我只能回答汽车维修相关的问题。",
  "elapsed_ms": 50
}
```

---

## 2. 流式查询 `/query/stream`

### 请求方式

```
GET /query/stream?query=空调压缩机怎么拆卸&project=accord_2016_fhev&top_k=5
Content-Type: text/event-stream
```

### SSE 事件顺序

**事件 1: meta**（立刻显示标题）

```json
data: {"event":"meta","title":"空调压缩机拆卸和安装","doc_type":"procedural","steps_count":12,"query":"空调压缩机怎么拆卸","rewritten_query":"空调压缩机怎么拆卸"}
```

**事件 2: sections**（完整步骤+图片+表格，渲染左侧步骤列表）

```json
data: {"event":"sections","sections":[{"title":"空调压缩机拆卸和安装","overview_images":[{"url":"https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/images/accord_2016_fhev/xxx.jpg","caption":"空调压缩机位置"}],"steps":[{"step_num":1,"content":"空调制冷剂 - 回收","is_hit":true,"images":[],"tables":[],"warnings":["注意：回收制冷剂时佩戴护目镜"],"sub_steps":[]},{"step_num":2,"content":"维修塞 - 关闭","is_hit":false,"images":[{"url":"https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443/images/accord_2016_fhev/yyy.jpg","caption":"维修塞位置"}],"tables":[],"warnings":[],"sub_steps":[]}]}]}
```

**事件 3+: token**（LLM 逐 token 输出，打字效果）

```json
data: {"event":"token","text":"根据"}
data: {"event":"token","text":"维修"}
data: {"event":"token","text":"手册"}
...
```

**事件 N: done**（结束，含 sections）

```json
data: {"event":"done","elapsed_ms":2500}
```

**前端处理逻辑：**
1. 收到 `meta` → 立刻显示标题
2. 收到 `sections` → 渲染左侧步骤列表（每步文字下面显示对应图片、表格、注意事项）
3. 收到 `token` → 右侧 AI 回答逐字打出
4. 收到 `done` → 关闭连接，显示耗时

---

## 3. 健康检查 `/health`

```
GET /health
```

**返回：**

```json
{
  "status": "ok",
  "bm25_version": "20260507_001"
}
```

---

## 4. 会话历史 `/history/{session_id}`

### 获取历史

```
GET /history/abc123
```

**返回：**

```json
{
  "session_id": "abc123",
  "history": [
    {"role": "user", "content": "空调压缩机怎么拆卸"},
    {"role": "assistant", "content": "根据维修手册..."},
    {"role": "user", "content": "那怎么装回去"},
    {"role": "assistant", "content": "安装步骤如下..."}
  ]
}
```

### 清除历史

```
DELETE /history/abc123
```

**返回：**

```json
{
  "status": "cleared",
  "session_id": "abc123"
}
```

---

## 5. 图片访问 `/images/{path}`

图片存储在 `images/` 目录下，通过静态文件服务访问：

```
GET /images/accord_2016_fhev/6ace317b96ae/accord_2016_fhev_0382_p1_img1.png
```

**返回：** 图片文件（Content-Type: image/jpeg）

---

## 6. DTC故障码流式查询 `/query/dtc/stream`

### 请求方式

```json
POST /query/dtc/stream
Content-Type: application/json
```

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

**参数说明：**

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `vehicle` | object | 否 | 车辆信息（make/model/year/engine） |
| `systems` | array | 是 | 故障系统列表，每个系统含 name 和 faultCodes |
| `systems[].name` | string | 是 | 系统名称，会带入 LLM prompt 作为故障背景 |
| `systems[].faultCodes` | array | 是 | 故障码列表 |
| `systems[].faultCodes[].code` | string | 是 | 故障码（如 P0300） |
| `systems[].faultCodes[].status` | string | 是 | 状态："Active" 或 "History" |
| `systems[].faultCodes[].description` | string | 否 | 故障码描述 |
| `session_id` | string | 否 | 会话 ID（多轮对话） |
| `top_k` | int | 否 | 检索数量，默认 5，范围 1-20 |
| `language` | string | 否 | 输出语言，默认 `ZH`，支持：`EN` `DE` `ES` `FR` `NL` `CS` `DA` `FI` `HU` `IT` `NO` `PL` `PT` `RU` `SV` `ZH` |

### 处理逻辑

1. 提取所有 `status: "Active"` 的故障码，`status: "History"` 的作为背景信息
2. 若无 Active 码，则使用全部故障码
3. **每个 Active 故障码单独检索**（先 MongoDB 精确匹配，未命中降级向量检索）
4. 跳过意图识别（故障码查询直接放行）
5. project 固定为 `accord_2016_fhev`（或服务启动时指定的 `--project`）
6. 根据 Active 码数量自动切换输出模式：
   - **单码模式**：完整输出 7 个章节，每节 150 字以上
   - **多码模式**：每个故障码输出摘要（每节 1-2 句），总长度可控

### 输出章节格式（单码和多码统一）

```
## 故障定义
## 故障现象
## 电路系统检查
## 电路系统测试
## 部件测试
## 维修指南
## 参考视频
```

- **单码**：每节完整展开，150 字以上
- **多码**：每节 1-2 句摘要，末尾标注紧急程度（高危/中危/低危）
- 手册未命中时：基于通用知识生成，开头加 ⚠️ 免责声明

### SSE 事件顺序

与 `/query/stream` 一致：`meta` → `sections` → `token` → `done`

**meta 事件字段（单码示例，`mode: "single"`）：**

```json
data: {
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

**meta 事件字段（多码示例，`mode: "multi"`）：**

```json
data: {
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

- `mode`：`"single"`（单码完整报告）或 `"multi"`（多码摘要）
- `vehicle`：车辆信息字符串
- `language`：实际使用的语言代码（与请求一致，默认 `ZH`）
- `dtc_codes`：Active 故障码列表，每项含 code / description / system
- `history_codes`：History 故障码列表，结构同上（仅作背景，不单独检索）

**sections 事件：**

- 单码：包含该故障码对应文档的完整步骤
- 多码：包含所有 Active 故障码各自对应文档的步骤（按码顺序排列）

### 前端集成示例

```javascript
async function queryDtcStream(vehicle, systems, sessionId, language = 'ZH') {
  const response = await fetch('/query/dtc/stream', {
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
          console.log(`Active故障码: ${data.dtc_codes.map(c => `${c.code}[${c.system}]`).join(', ')}`);
          console.log(`History故障码: ${data.history_codes.map(c => c.code).join(', ')}`);
          break;
        case 'sections':
          renderSections(data.sections);
          break;
        case 'token':
          fullAnswer += data.text;
          document.getElementById('answer').textContent = fullAnswer;
          break;
        case 'done':
          document.getElementById('elapsed').textContent = `耗时: ${data.elapsed_ms}ms`;
          break;
      }
    }
  }
}

// 调用示例（多故障码，英文输出）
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

// 调用示例（单故障码，中文输出）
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

## 前端集成示例

### JavaScript - 同步查询（fetch）

```javascript
async function querySync(query, project) {
  const response = await fetch(`/query?query=${encodeURIComponent(query)}&project=${project}`);
  const data = await response.json();
  
  if (data.status === 'success') {
    // 显示标题
    document.getElementById('title').textContent = data.title;
    
    // 显示步骤列表
    const stepsContainer = document.getElementById('steps');
    data.sections[0].steps.forEach(step => {
      const stepEl = document.createElement('div');
      stepEl.innerHTML = `<strong>${step.step_num}.</strong> ${step.content}`;
      if (step.images.length > 0) {
        stepEl.innerHTML += `<br><img src="${step.images[0].url}" width="200">`;
      }
      stepsContainer.appendChild(stepEl);
    });
    
    // 显示 LLM 回答
    document.getElementById('answer').textContent = data.answer;
  } else if (data.status === 'rejected') {
    alert(data.message);
  }
}

// 调用
querySync('空调压缩机怎么拆卸', 'accord_2016_fhev');
```

### JavaScript - 流式查询（EventSource）

```javascript
function queryStream(query, project) {
  const es = new EventSource(`/query/stream?query=${encodeURIComponent(query)}&project=${project}`);
  
  let fullAnswer = '';
  
  es.onmessage = (event) => {
    const data = JSON.parse(event.data);
    
    switch (data.event) {
      case 'meta':
        // 立刻显示标题
        document.getElementById('title').textContent = data.title;
        document.getElementById('meta').textContent = 
          `文档类型: ${data.doc_type} | 步骤数: ${data.steps_count}`;
        break;

      case 'sections':
        // 渲染左侧步骤列表（每步文字下面显示对应图片）
        const stepsContainer = document.getElementById('steps');
        stepsContainer.innerHTML = '';
        data.sections[0].steps.forEach(step => {
          const stepEl = document.createElement('div');
          stepEl.className = step.is_hit ? 'step-hit' : 'step';
          stepEl.innerHTML = `<strong>${step.step_num}.</strong> ${step.content}`;
          // step.images → 图片（用url字段）
          if (step.images.length > 0) {
            stepEl.innerHTML += `<br><img src="${step.images[0].url}" width="200">`;
          }
          // step.tables → 表格
          step.tables.forEach(table => {
            stepEl.innerHTML += `<br><table>${table}</table>`;
          });
          // step.warnings → 注意事项
          step.warnings.forEach(w => {
            stepEl.innerHTML += `<br><span class="warning">⚠️ ${w}</span>`;
          });
          stepsContainer.appendChild(stepEl);
        });
        break;
        
      case 'token':
        // 右侧AI回答逐字打出
        fullAnswer += data.text;
        document.getElementById('answer').textContent = fullAnswer;
        break;
        
      case 'done':
        // 关闭连接，显示耗时
        es.close();
        document.getElementById('elapsed').textContent = `耗时: ${data.elapsed_ms}ms`;
        break;
    }
  };
  
  es.onerror = (error) => {
    console.error('EventSource error:', error);
    es.close();
  };
}

// 调用
queryStream('空调压缩机怎么拆卸', 'accord_2016_fhev');
```

---

## 错误码说明

| HTTP 状态码 | 说明 |
|-------------|------|
| 200 | 成功 |
| 400 | 参数错误（query 为空等） |
| 500 | 内部错误（MongoDB/Milvus 连接失败等） |
| 503 | 服务未就绪（模型未加载） |

**常见错误场景：**

1. **意图识别拒绝**: `status: "rejected"`，非汽车维修相关问题
2. **检索无结果**: `sections: []`，未找到相关内容
3. **LLM 生成失败**: `answer: "抱歉，生成回答时出现错误。"`

---

## 多轮对话示例

```javascript
let sessionId = 'user_' + Date.now();

// 第一轮
queryStream('空调压缩机怎么拆卸', 'accord_2016_fhev', sessionId);

// 第二轮（自动改写为"空调压缩机怎么安装"）
queryStream('那怎么装回去', 'accord_2016_fhev', sessionId);

// 清除历史
fetch(`/history/${sessionId}`, { method: 'DELETE' });
```

---

## 性能指标

| 操作 | 耗时（参考） |
|------|-------------|
| 意图识别 | ~50ms |
| Query 改写 | ~100ms |
| Agent-4 检索 | ~200ms |
| Agent-5 组装 | ~50ms |
| LLM 生成（同步） | ~2-5s |
| 流式首 token | ~1s |

**流式优势：**
- 用户第一时间看到标题和步骤列表（meta + sections 事件）
- LLM 回答逐 token 打出，体验流畅
- 步骤图片在左侧提前渲染，不需要等 LLM 生成完