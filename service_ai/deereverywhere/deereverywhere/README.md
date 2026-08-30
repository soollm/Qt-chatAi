# DeerEverywhere

DeerEverywhere 是一个 Python 3.11 中文聊天与网络公告助手。普通聊天由模型直接回答；查询最新
公告时，它使用 LangChain `create_agent()` 生成的 LangGraph 图完成模型与工具路由，实时搜索并
打开候选原文、核验官方身份和发布时间，最后只把确定性选中的最新一条公告写成 Markdown。

## 安装

要求 Python `>=3.11,<3.12`。本项目已使用 `D:\apy\python.exe`（Python 3.11.2）验证。

```powershell
cd C:\Users\蓦晨\Desktop\文件\deer-flow-main\deer-flow-main\deereverywhere
D:\apy\python.exe -m pip install -e ".[dev]"
D:\apy\python.exe -m pip check
```

实际安装版本记录在 [DEPENDENCIES.md](DEPENDENCIES.md)。

## 配置

复制 `.env.example` 为本地 `.env`，只填写自己使用的提供商密钥。`.env` 已被 Git 忽略，不得
把密钥放入源码、测试、日志或报告。

DeepSeek：

```dotenv
MODEL_PROVIDER=deepseek
DEEPSEEK_API_KEY=your-local-key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
```

OpenAI GPT：

```dotenv
MODEL_PROVIDER=openai
OPENAI_API_KEY=your-local-key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-5
```

安全配置还包括请求超时、正文/图片大小、最大候选数、最多 8 次工具调用、浏览器 Cookie 自动
读取开关、SQLite 路径、输出目录、`Asia/Shanghai` 时区和长期记忆预算。长期记忆默认开启，使用
`MEMORY_USER_ID=local-cli` 隔离本地用户；可用 `MEMORY_ENABLED=false` 完全关闭。运行以下命令可打印脱敏摘要：

```powershell
D:\apy\python.exe -m deereverywhere.config
```

## 使用

### Qt 客户端桥接

微信客户端通过常驻子进程调用 `deereverywhere.bridge`，不再由 C++ 直接请求模型接口。桥接协议为一行一个 UTF-8 JSON，请求示例：

```json
{"type":"chat","message":"帮我找最新公告","user_id":"wxchat-7","thread_id":"wxchat-ai-7"}
```

标准输出产生 `status`、`memory`、`sessions`、`history`、`reply`、`error` 事件。Qt 会把工具调用过程保留为执行进度气泡，并提供历史会话选择功能。长期记忆中间件仍按 `.env` 中的 `MEMORY_USER_ID` 在后台运行；查看、删除和清空长期记忆继续使用 CLI 的 `/memory`、`/forget`、`/memory-clear` 命令，Qt 不提供单独的记忆管理按钮。

长期记忆与会话 checkpoint 是两个独立体系。Qt 的“历史会话”菜单读取 CLI 的 `cli_sessions` 索引；选择会话后只展示其中的用户消息和最终助手文本，不展示工具载荷，并让后续提问继续使用选中的 `thread_id`。用户也可以显式创建新的 Qt 会话。模型密钥仍只从本项目 `.env` 或进程环境读取，不会传给 Qt。可单独调试桥接：

```powershell
$env:PYTHONPATH="src"
D:\apy\python.exe -u -m deereverywhere.bridge
```

Qt 侧默认使用 `D:\apy\python.exe`，可用 `DEEREVERYWHERE_PYTHON` 环境变量指定其他 Python 3.11 解释器。开发构建直接定位源码目录；发布时需将完整 DeerEverywhere 项目放到程序目录的 `service_ai/deereverywhere/deereverywhere/`，安装依赖并在该目录自行创建 `.env`。构建过程不会复制 `.env`、SQLite、输出报告或其他运行数据。

单次查询：

```powershell
D:\apy\python.exe -m deereverywhere.cli "帮我找 Bilibili 王者荣耀最新公告"
```

也可以直接聊天：

```powershell
D:\apy\python.exe -m deereverywhere.cli "你好，帮我解释一下什么是 LangGraph"
```

交互模式：

```powershell
D:\apy\python.exe -m deereverywhere.cli
```

启动时会显示 SQLite 历史会话；选择序号可继续旧 `thread_id`，直接回车会创建新会话。输入
`exit`、`quit`、`退出`、`关闭AI` 或 `再见` 均可安全退出。处理过程以工具事件流式显示，完成时只打印报告绝对路径。报告位于
`outputs/<时间戳>-<安全标题>/公告.md`，正文图片位于同目录的 `images/`。

普通聊天会直接显示 `助手：...`，不会为了闲聊调用搜索或生成公告报告；涉及最新公告时才进入
“搜索候选 → 抓取原文 → 核验 → 排序 → 报告”流程。聊天追问保存在当前 `thread_id` 中。
“帮我找某某公告”“某某最新通知”等自然语言会被识别为公告意图并强制从 `web_search` 开始；
成功抓到正文后自动生成包含正文图片的 Markdown，不需要输入 `/save`。

长期记忆参照 DeerFlow 的“用户级存储 → 请求前注入 → 对话后更新”结构，但只记录用户明确表达的
偏好和纠正，例如“记住：我偏好官网公告”或“以后请让摘要简短”。它独立于 thread checkpoint，
因此新会话也可复用；不会读取网页工具输出，也会拒绝 API key、Cookie、密码和疑似令牌。交互模式支持：

- `/memory`：查看当前用户的长期记忆。
- `/forget <记忆ID>`：删除一条记忆。
- `/memory-clear`：清空当前用户的长期记忆。

当前线程还启用了独立的对话上下文压缩。累计 7 个完整“用户 → 助手”回合后，专用压缩模型会
把前 5 轮整理为结构化摘要，只保留最近 2 轮原文；再新增 5 轮后重复该过程。压缩模型不绑定工具，
不会接收 ToolMessage 或网页正文，返回内容必须通过结构校验；调用失败时原消息保持不变。它不是完整
子 Agent，也不替代跨线程长期记忆。可通过以下配置调整：

```dotenv
CONTEXT_COMPRESSION_ENABLED=true
CONTEXT_COMPRESSION_MODEL=deepseek-chat
CONTEXT_COMPRESSION_TRIGGER_ROUNDS=7
CONTEXT_COMPRESSION_KEEP_RECENT_ROUNDS=2
CONTEXT_COMPRESSION_MAX_TOKENS=1500
CONTEXT_COMPRESSION_MAX_INPUT_CHARS=20000
```

## 架构与安全边界

```text
CLI / SQLite Checkpointer + 用户级长期记忆
  -> create_agent() 编译的 LangGraph
  -> 输入边界 / 动态时间 / 线程压缩 / 记忆注入 / 输出预算 / 来源策略 / 错误处理 / 循环检测
  -> DeepSeek 或 OpenAI-compatible ChatModel
  -> 普通聊天：直接回复
  -> 公告检索：web_search / web_fetch -> 来源核验与排序 -> Markdown 与正文图片
```

- 业务代码没有手写“模型 → 工具 → 模型”的循环，CLI 只消费 `agent.astream()` 事件。
- 模型根据意图选择直接聊天或公告工具链；普通聊天不会被强制套用公告字段模板。
- 单轮工具调用默认最多 8 次，相同工具和参数最多 2 次。这是 DeerEverywhere 防止重复请求、死循环、
  网站限流和额外模型消耗的本地安全限制，不是官网限制；总次数可通过 `.env` 的 `MAX_TOOL_CALLS` 调整。
- 长期记忆按 `user_id` 隔离，只保存有限结构化事实，不保存完整对话、网页正文或工具载荷；用户可查看、
  单条删除或全部清空。记忆在提示词中明确标记为数据，不能覆盖实时搜索和安全规则。
- 线程压缩摘要只属于当前 `thread_id`：默认每 7 轮压缩前 5 轮并保留最近 2 轮。摘要与长期记忆分离，
  模型失败时不删除原消息，公告正文和图片仍以结构化抓取结果及落盘报告为准。
- 免费搜索优先 DDGS；失败时使用搜狗公开 HTML。原神官网使用其公开内容 XHR；Bilibili 使用公开
  动态 JSON，并在匿名访问受限时才按目标域读取本机浏览器 Cookie。
- Cookie 只在单次同域请求内存中使用，不进入模型、日志、SQLite、checkpoint 或输出文件，也不
  要求用户导出明文 Cookie。
- 抓取器拒绝非 HTTP(S)、localhost、私网/云元数据地址和危险重定向，并限制超时、响应大小和
  Content-Type。
- 平台认证不能单独证明产品官方身份。账号主体名必须与产品名规范化后严格一致；昵称包含产品名
  的普通账号会被过滤。
- 报告层优先选择具有官方证据和有效发布时间的候选；只要成功抓到正文，即使证据不完整也会生成
  “部分成功”报告，并明确标记最新性未完全核实，不把它写成肯定的官方最新结论。

## 测试

普通测试全部离线，不依赖实时 Bilibili：

```powershell
D:\apy\python.exe -m pytest tests\unit -q
D:\apy\python.exe -m pytest tests\integration -q
D:\apy\python.exe -m pytest tests -q
D:\apy\python.exe -m ruff check .
D:\apy\python.exe -m ruff format --check .
```

DeepSeek 真实联网测试默认标记为 `live`，需本地密钥并显式运行：

```powershell
D:\apy\python.exe -m pytest tests\integration\test_deepseek_live.py -q -m live
```

## 真实示例

2026-08-24 的实网验收中，“帮我找 Bilibili 王者荣耀最新公告”自动复用已核验 UID
`57863910`，从公开动态接口取得 `pub_ts`、官方证据和正文图片；一条仅昵称包含“王者荣耀”的
认证账号被拒绝。原神官网场景通过官网内容 XHR 比较两篇原文，选择发布时间较新的
《原神》过场动画-「凯旋」。详细候选与淘汰证据见 [真实验收记录.md](真实验收记录.md)。

## 已知限制

- 免费搜索和公开网站接口会受网络波动、限流或验证码影响；此时程序会明确提示“最新性未完全核实”。
- Bilibili 纯图片动态可能没有文本标题，报告会明确写“原文未提供文本标题”，不会根据图片猜标题。
- Playwright 不是默认依赖；只有静态 HTML 和公开 XHR 都无法满足公开访问时才考虑浏览器适配。
- 当前版本只有本地 CLI，不包含 Web UI、FastAPI、定时订阅、主动通知或多用户网关；长期记忆也不做
  已读公告订阅去重和自动过期。
