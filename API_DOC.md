# 七牛云AI大模型推理 API 文档

## 基本信息

| 属性 | 值 |
|------|-----|
| Base URL | `https://api.qnaigc.com/v1` |
| 认证方式 | HTTP Bearer Token |
| 认证头 | `Authorization: Bearer <API_KEY>` |
| 内容类型 | `application/json` |
| 更新时间 | 2025-12-14 |

---

## API 端点列表

| 端点 | 方法 | 说明 |
|------|------|------|
| `/v1/models` | GET | 获取可用模型列表 |
| `/v1/chat/completions` | POST | 对话推理（兼容OpenAI格式），支持文生图、图片识别、文件识别 |
| `/v1/messages` | POST | 对话推理（兼容Anthropic格式） |
| `/v1/images/edits` | POST | 图生图，基于输入图像和文本描述生成新图像 |
| `/v1/images/tasks/:task_id` | GET | 查询异步图像生成任务状态（仅Kling模型） |

---

## 1. 获取模型列表

### 请求

```
GET /v1/models
```

### 请求头

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| Authorization | string | 是 | `Bearer <API_KEY>` |

### 响应示例

```json
{
  "object": "list",
  "data": [
    {
      "id": "deepseek-v3",
      "object": "model",
      "created": 1686935002,
      "owned_by": "organization-owner"
    }
  ]
}
```

### 调用示例

```bash
curl "https://api.qnaigc.com/v1/models" \
  -H "Authorization: Bearer $OPENAI_API_KEY"
```

---

## 2. 对话推理（Chat Completions）

### 请求

```
POST /v1/chat/completions
```

### 请求头

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| Content-Type | string | 是 | `application/json` |
| Authorization | string | 是 | `Bearer <API_KEY>` |

### 请求体参数

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| model | string | 是 | - | 模型ID，如 `deepseek-v3`，添加 `?search` 启用联网搜索 |
| messages | array | 是 | - | 对话消息列表 |
| messages[].role | string | 是 | - | 角色：`system` / `user` / `assistant` |
| messages[].content | string \| array | 是 | - | 消息内容，字符串或多模态数组 |
| stream | boolean | 否 | false | 是否流式返回 |
| max_tokens | integer | 否 | - | 最大输出token数 |
| temperature | number | 否 | - | 采样温度，值越高输出越随机 |
| top_p | number | 否 | - | 核采样参数 |
| modalities | array | 否 | - | 输出模态，设置 `["image", "text"]` 启用文生图 |
| image_config | object | 否 | - | 图像配置（文生图时使用） |
| image_config.aspect_ratio | string | 否 | `1:1` | 宽高比，见下方支持列表 |

### 多模态内容格式

#### 文本内容

```json
{
  "type": "text",
  "text": "你的问题"
}
```

#### 图片识别

```json
{
  "type": "image_url",
  "image_url": {
    "url": "https://example.com/image.jpg"
  }
}
```

**限制**: 图片大小不超过 8MB，支持 JPG/JPEG/PNG/BMP/PDF 格式

#### 文件识别

```json
{
  "type": "pdf",
  "file_url": {
    "url": "https://example.com/document.pdf"
  }
}
```

**支持格式**: `pdf` / `docx` / `xlsx` / `pptx`
**限制**: 内容受上下文长度限制（64K tokens）

### 响应格式

```json
{
  "id": "chatcmpl-123",
  "object": "chat.completion",
  "created": 1677652288,
  "choices": [
    {
      "index": 0,
      "message": {
        "role": "assistant",
        "content": "响应内容",
        "images": []
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 9,
    "completion_tokens": 12,
    "total_tokens": 21
  }
}
```

### 文生图响应格式

当 `modalities` 包含 `"image"` 时，`message.images` 字段包含生成的图像：

```json
{
  "images": [
    {
      "type": "image_url",
      "image_url": {
        "url": "data:image/png;base64,iVBORw0KGgo..."
      }
    }
  ]
}
```

### 支持的宽高比

| 宽高比 | 分辨率 |
|--------|--------|
| 1:1 | 1024×1024（默认） |
| 2:3 | 832×1248 |
| 3:2 | 1248×832 |
| 3:4 | 864×1184 |
| 4:3 | 1184×864 |
| 4:5 | 896×1152 |
| 5:4 | 1152×896 |
| 9:16 | 768×1344 |
| 16:9 | 1344×768 |
| 21:9 | 1536×672 |

### 调用示例

#### 基础对话

```bash
curl "https://api.qnaigc.com/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "deepseek-v3",
    "messages": [{"role": "user", "content": "你好"}],
    "stream": false
  }'
```

#### 联网搜索

```bash
curl "https://api.qnaigc.com/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "deepseek-v3?search",
    "messages": [{"role": "user", "content": "今天的新闻"}]
  }'
```

#### 图片识别

```bash
curl "https://api.qnaigc.com/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "deepseek-v3",
    "messages": [{
      "role": "user",
      "content": [
        {"type": "text", "text": "描述这张图片"},
        {"type": "image_url", "image_url": {"url": "https://example.com/image.jpg"}}
      ]
    }]
  }'
```

#### 文件识别

```bash
curl "https://api.qnaigc.com/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "deepseek-v3",
    "messages": [{
      "role": "user",
      "content": [
        {"type": "pdf", "file_url": {"url": "https://example.com/doc.pdf"}},
        {"type": "text", "text": "总结文档内容"}
      ]
    }]
  }'
```

#### 文生图

```bash
curl "https://api.qnaigc.com/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "gemini-2.5-flash-image",
    "messages": [{"role": "user", "content": "画一只可爱的猫"}],
    "modalities": ["image", "text"],
    "image_config": {"aspect_ratio": "1:1"}
  }'
```

---

## 3. 图生图（Image Edits）

基于输入图像和文本描述生成新的图像。

### 请求

```
POST /v1/images/edits
```

### 支持的模型

| 模型ID | 名称 | 说明 | 特殊参数 |
|--------|------|------|----------|
| gemini-2.5-flash-image | Gemini 2.5 Flash Image | 谷歌快速图像模型，支持图像编辑、风格转换 | image_config |
| gemini-3.0-pro-image-preview | Gemini 3.0 Pro Image Preview | 谷歌最新预览版，支持更复杂的图像处理 | image_config（支持4K） |
| kling-v2 | Kling V2 | 快手图生图模型，异步返回 | subject_image_list, scene_image, style_image |

### 请求头

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| Content-Type | string | 是 | `application/json` |
| Authorization | string | 是 | `Bearer <API_KEY>` |

### 请求体参数

#### 通用参数

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| model | string | 是 | - | 模型ID |
| image | string \| array | 是 | - | 输入图像，支持 Base64 data URI 或图片URL，可传数组 |
| prompt | string | 是 | - | 图像编辑的文本描述 |
| n | integer | 否 | 1 | 生成数量，范围 1-10 |
| size | string | 否 | - | 图像尺寸，格式 `宽x高`（Gemini推荐用image_config） |
| mask | string | 否 | - | 遮罩图像URL或Base64，白色区域编辑，黑色区域保留 |

#### image_config 参数（Gemini模型推荐）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| image_config.aspect_ratio | string | 否 | 宽高比：`1:1`/`2:3`/`3:2`/`3:4`/`4:3`/`4:5`/`5:4`/`9:16`/`16:9`/`21:9` |
| image_config.image_size | string | 否 | 分辨率：`1K`/`2K`/`4K`（仅gemini-3.0-pro-image-preview支持） |

#### Kling模型专用参数

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| subject_image_list | array | 否 | 参考图片列表，1-4张 |
| subject_image_list[].subject_image | string | 否 | 参考图片URL |
| scene_image | string | 否 | 场景参考图URL |
| style_image | string | 否 | 风格参考图URL |
| aspect_ratio | string | 否 | 宽高比，默认 `16:9` |

**Kling图片限制**:
- 格式：JPG/JPEG/PNG
- 大小：≤10MB
- 尺寸：宽高≥300px，比例在 1:2.5 ~ 2.5:1 之间

#### 支持的尺寸（size参数）

| 类型 | 尺寸 |
|------|------|
| 正方形 | 1024x1024 |
| 横向 | 1536x1024, 1792x1024, 1344x768, 1248x832, 1184x864, 1152x896, 1536x672 |
| 纵向 | 1024x1536, 1024x1792, 768x1344, 832x1248, 864x1184, 896x1152 |

### 响应格式

#### Gemini模型（同步响应）

```json
{
  "created": 1234567890,
  "data": [
    {"b64_json": "iVBORw0KGgo..."}
  ],
  "output_format": "png",
  "usage": {
    "total_tokens": 6234,
    "input_tokens": 1234,
    "output_tokens": 5000,
    "input_tokens_details": {
      "text_tokens": 234,
      "image_tokens": 1000
    }
  }
}
```

#### Kling模型（异步响应）

```json
{
  "task_id": "image-1762159125266058362-1383010xxx"
}
```

### 调用示例

#### 基础图像编辑（Gemini）

```bash
curl "https://api.qnaigc.com/v1/images/edits" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "gemini-3.0-pro-image-preview",
    "image": "https://example.com/photo.jpg",
    "prompt": "为这个场景添加日落效果"
  }'
```

#### 多图输入

```bash
curl "https://api.qnaigc.com/v1/images/edits" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "gemini-3.0-pro-image-preview",
    "image": [
      "https://example.com/image1.jpg",
      "https://example.com/image2.jpg"
    ],
    "prompt": "结合两张图片的风格生成新作品"
  }'
```

#### 使用image_config（推荐）

```bash
curl "https://api.qnaigc.com/v1/images/edits" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "gemini-3.0-pro-image-preview",
    "image": ["https://example.com/photo.jpg"],
    "mask": "https://example.com/mask.png",
    "prompt": "在白色区域添加一只猫",
    "image_config": {
      "aspect_ratio": "9:16",
      "image_size": "4K"
    }
  }'
```

#### Kling模型

```bash
curl "https://api.qnaigc.com/v1/images/edits" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{
    "model": "kling-v2",
    "image": "",
    "prompt": "综合两个图像画一个漫画图",
    "subject_image_list": [
      {"subject_image": "https://example.com/ref1.png"},
      {"subject_image": "https://example.com/ref2.png"}
    ]
  }'
```

---

## 4. 查询异步任务状态

仅用于Kling模型的异步图像生成任务。

### 请求

```
GET /v1/images/tasks/:task_id
```

### 路径参数

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| task_id | string | 是 | 任务ID，从图生图接口返回 |

### 响应格式

```json
{
  "task_id": "image-1762159125266058362-1383010xxx",
  "created": 1761793032,
  "status": "succeed",
  "status_message": "成功",
  "data": [
    {
      "index": 0,
      "url": "https://aitoken-image.qnaigc.com/xxx/image.png?token=xxx"
    }
  ],
  "quantity": 1
}
```

### 任务状态

| 状态 | 说明 |
|------|------|
| submitted | 任务已接收，等待处理 |
| processing | 任务正在处理中 |
| succeed | 任务成功完成 |
| failed | 任务失败 |

### 调用示例

```bash
curl "https://api.qnaigc.com/v1/images/tasks/image-1762159125266058362-1383010xxx" \
  -H "Authorization: Bearer $OPENAI_API_KEY"
```

---

## 遮罩图像（Mask）使用说明

遮罩用于指定图像的编辑区域：

| 颜色 | 效果 |
|------|------|
| 白色 (#FFFFFF) | 应用编辑效果 |
| 黑色 (#000000) | 保持原图不变 |
| 灰色 | 部分应用编辑效果 |

---

## 注意事项

1. **API Key安全**: 使用环境变量存储，不要提交到代码仓库
2. **流式返回**: 数据以 Server-Sent Events 格式发送，以 `data: [DONE]` 结束
3. **上下文长度**: 文件识别受 64K tokens 限制
4. **图片大小**: 图片识别限制 8MB，Kling模型限制 10MB
5. **联网搜索**: 在模型名后添加 `?search` 启用
6. **文生图模型**: 目前仅 `gemini-2.5-flash-image` 支持
7. **图生图模型**: 支持 `gemini-2.5-flash-image`、`gemini-3.0-pro-image-preview`、`kling-v2`
8. **Kling异步**: Kling模型为异步返回，需要轮询任务状态获取结果

---

## Python SDK 示例

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://api.qnaigc.com/v1",
    api_key="your-api-key"
)

# 对话
response = client.chat.completions.create(
    model="deepseek-v3",
    messages=[{"role": "user", "content": "你好"}]
)
print(response.choices[0].message.content)

# 流式对话
for chunk in client.chat.completions.create(
    model="deepseek-v3",
    messages=[{"role": "user", "content": "你好"}],
    stream=True
):
    if chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="")
```

---

## 图生图 Python 示例

```python
import requests

url = "https://api.qnaigc.com/v1/images/edits"
headers = {
    "Authorization": "Bearer your-api-key",
    "Content-Type": "application/json"
}

# Gemini模型（同步）
response = requests.post(url, headers=headers, json={
    "model": "gemini-3.0-pro-image-preview",
    "image": "https://example.com/photo.jpg",
    "prompt": "添加日落效果",
    "image_config": {"aspect_ratio": "16:9"}
})
result = response.json()
# result["data"][0]["b64_json"] 包含Base64图像数据

# Kling模型（异步）
response = requests.post(url, headers=headers, json={
    "model": "kling-v2",
    "image": "",
    "prompt": "生成漫画风格",
    "subject_image_list": [{"subject_image": "https://example.com/ref.png"}]
})
task_id = response.json()["task_id"]

# 查询任务状态
status_url = f"https://api.qnaigc.com/v1/images/tasks/{task_id}"
status_response = requests.get(status_url, headers=headers)
# status_response.json()["data"][0]["url"] 包含生成的图像URL
```
