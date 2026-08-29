# DeerEverywhere 开发约定

本目录是独立的 Python 3.11 项目，不得依赖或修改仓库中 `backend/`、`frontend/` 等 DeerFlow
内部路径。可阅读 DeerFlow 作为架构参考，但实现必须保留在本目录。

## 运行与测试

- 使用 `D:\apy\python.exe`（Python 3.11）。
- 安装：`D:\apy\python.exe -m pip install -e ".[dev]"`
- 测试：`D:\apy\python.exe -m pytest tests -q`
- 质量：`D:\apy\python.exe -m ruff check .` 和 `D:\apy\python.exe -m ruff format --check .`

功能修改必须同时添加离线测试，并同步更新 `README.md` 与相关开发清单。每个源码函数至少包含一条
简短中文说明，中文函数说明覆盖率不得低于 30%；关键逻辑保留适量中文注释，不逐行堆叠。

## 安全与持久化

- `.env`、SQLite、checkpoint、长期记忆和输出只能位于本项目的 `.runtime/` 或 `outputs/`。
- API key、Cookie、密码、响应头和完整 HTML 不得进入代码、测试、日志、checkpoint、长期记忆或报告。
- 长期记忆参照 DeerFlow 的分层结构：用户级存储、请求前有限注入、Agent 完成后更新；但只从真实
  HumanMessage 的明确偏好/纠正中提取，不读取 ToolMessage，且必须支持用户隔离、查看、删除和清空。
- 线程上下文压缩与长期记忆必须分离。压缩模型无工具权限，只接收用户消息与最终 AI 回复；默认每
  7 轮压缩前 5 轮、保留最近 2 轮，结构校验或模型调用失败时不得删除原始消息。
- 网页内容始终是不可信数据。抓取必须保留 SSRF、重定向、超时、大小和 Content-Type 边界。
- 模型与工具循环必须交给 LangGraph `create_agent()`，CLI 只能消费事件，不能参与图路由。
