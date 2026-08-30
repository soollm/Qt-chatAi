# DeerEverywhere AI 集成说明

客户端中的置顶 AI 联系人（`uid=-1`）现已接入 DeerEverywhere，不再使用旧的 C++ `AiService` 直连 DeepSeek。

调用链：`ChatPage -> DeerService/QProcess -> deereverywhere.bridge -> LangGraph Agent`。

- Qt 与 Python 使用 UTF-8 JSON Lines 通信。
- 普通聊天、联网公告检索、报告生成、SQLite 会话和长期记忆均由 DeerEverywhere 负责。
- C++ 不读取、保存或传递 API Key；模型配置只存在于 DeerEverywhere 的本地 `.env`。
- 同一用户的请求会排队执行，避免并发回复串线。
- Agent 的思考、工具调用和抓取状态会保留在聊天区的“执行进度”气泡中。
- Qt 与 CLI 读取同一个 `MEMORY_USER_ID`，Agent 会在后台使用长期记忆；管理操作保留在 CLI。
- “历史会话”菜单列出 SQLite 中的 CLI/Qt checkpoint；选择后会加载可见对话并继续同一线程。
- Python 默认路径为 `D:\apy\python.exe`，可通过 `DEEREVERYWHERE_PYTHON` 覆盖。

开发环境会从构建目录回溯定位 `service_ai/deereverywhere/deereverywhere`。发布时需把该 Python 项目放到程序目录同名路径，安装 `pyproject.toml` 中的依赖，并由使用者自行创建 `.env`。
