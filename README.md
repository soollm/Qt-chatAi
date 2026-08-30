# Qt-Ai-

一个基于 Qt/C++ 的聊天客户端，包含 `service_ai` AI 服务组件。

## 开发环境

- Qt 5/6（配合 Qt Creator 和 qmake）
- Python 3.11+（用于 `service_ai`）

## AI 服务配置

进入 `service_ai/deereverywhere/deereverywhere`，复制示例配置并填写本地密钥：

```text
cp .env.example .env
```

`.env` 仅用于本地开发，已通过 `.gitignore` 排除，切勿提交真实 API key。请参考 `.env.example` 了解可用配置项。

## 构建 Qt 客户端

使用 Qt Creator 打开 `Chat.pro`，选择合适的 Qt Kit 后构建运行。构建产物和 IDE 用户配置不会纳入版本控制。

