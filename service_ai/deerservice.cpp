#include "deerservice.h"

#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QProcessEnvironment>
#include <QRegularExpression>
#include <QUuid>

/**
 * @brief 获取应用级唯一桥接对象。
 *
 * 函数内静态对象由 C++ 运行时线程安全地初始化，
 * 避免多个 ChatPage 各自启动 Python Agent 并争用 SQLite。
 * @return 可直接连接信号和提交请求的长期有效指针。
 */
DeerService *DeerService::instance()
{
    static DeerService service;
    return &service;
}

/**
 * @brief 初始化桥接进程的全部异步事件连接。
 *
 * 构造阶段不启动 Python；第一次请求到来时才延迟启动，
 * 从而不增加普通登录和非 AI 聊天页面的启动耗时。
 * @param parent 标准 QObject 所有者，单例通常不指定父对象。
 */
DeerService::DeerService(QObject *parent)
    : QObject(parent)
{
    connect(&m_process, &QProcess::started, this, &DeerService::dispatchNext);
    connect(&m_process, &QProcess::readyReadStandardOutput, this, &DeerService::consumeStdout);
    // stderr 不参与 JSON 协议，只保存末尾摘要用于进程异常提示。
    connect(&m_process, &QProcess::readyReadStandardError, this, [this]() {
        const QString text = QString::fromUtf8(m_process.readAllStandardError()).trimmed();
        if (!text.isEmpty()) {
            m_lastStderr = text.right(1000);
        }
    });
    // 启动失败或管道错误会使整条队列失效，统一清空以免请求悬挂。
    connect(&m_process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) {
        if (m_busy || !m_requests.isEmpty()) {
            emit replyError(QStringLiteral("无法启动 DeerEverywhere：%1").arg(m_process.errorString()));
        }
        m_requests.clear();
        m_busy = false;
    });
    // 非预期退出时优先展示 Python 的安全错误摘要，否则展示退出码。
    connect(&m_process, qOverload<int, QProcess::ExitStatus>(&QProcess::finished), this,
            [this](int exitCode, QProcess::ExitStatus) {
        if (m_busy || !m_requests.isEmpty()) {
            QString reason = m_lastStderr;
            if (reason.isEmpty()) {
                reason = QStringLiteral("桥接进程已退出（代码 %1）").arg(exitCode);
            }
            emit replyError(reason);
        }
        m_requests.clear();
        m_busy = false;
    });
}

/**
 * @brief 提交一条普通聊天请求。
 *
 * 空白输入在 Qt 边界直接丢弃，避免启动进程或污染 checkpoint。
 * 有效输入只包装成协议对象，用户和线程字段由统一队列函数补齐。
 * @param content 用户输入的 Unicode 文本。
 * @param userId 当前微信登录用户标识。
 */
void DeerService::sendMessage(const QString &content, const QString &userId)
{
    const QString trimmed = content.trimmed();
    if (trimmed.isEmpty()) {
        return;
    }
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("chat"));
    request.insert(QStringLiteral("message"), trimmed);
    enqueueRequest(request, userId);
}

/**
 * @brief 查询长期记忆的启用状态和条目数量。
 *
 * 该请求不返回记忆正文，目前保留给协议诊断和未来状态展示使用。
 * @param userId 当前微信登录用户标识。
 */
void DeerService::requestMemoryState(const QString &userId)
{
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("memory_state"));
    enqueueRequest(request, userId);
}

/**
 * @brief 请求 CLI 与 Qt 共用的历史会话索引。
 *
 * Python 端只读取 cli_sessions 轻量索引，不在列表事件里传输消息正文。
 * @param userId 当前微信登录用户标识。
 */
void DeerService::requestSessions(const QString &userId)
{
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("session_list"));
    enqueueRequest(request, userId);
}

/**
 * @brief 切换到指定历史会话并请求其可见消息。
 *
 * thread_id 必须满足桥接协议的安全字符约束，非法值不会发送给 Python。
 * 选择成功后 m_selectedThreadId 会用于所有后续聊天请求。
 * @param threadId SQLite checkpoint 中已有的线程标识。
 * @param userId 当前微信登录用户标识。
 */
void DeerService::selectSession(const QString &threadId, const QString &userId)
{
    static const QRegularExpression safeId(QStringLiteral("^[A-Za-z0-9._-]{1,80}$"));
    if (!safeId.match(threadId).hasMatch()) {
        emit replyError(QStringLiteral("历史会话 ID 无效"));
        return;
    }
    m_selectedThreadId = threadId;
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("session_history"));
    enqueueRequest(request, userId);
}

/**
 * @brief 为当前用户创建一条全新的会话线程。
 *
 * UUID 去除花括号后符合协议白名单；先请求空历史，
 * 让界面和服务端在发送第一条消息前完成同一线程的切换。
 * @param userId 当前微信登录用户标识。
 */
void DeerService::startNewSession(const QString &userId)
{
    m_selectedThreadId = QStringLiteral("qt-%1").arg(QUuid::createUuid().toString(QUuid::WithoutBraces));
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("session_history"));
    enqueueRequest(request, userId);
}

/**
 * @brief 规范化公共协议字段并把请求压入 FIFO 队列。
 *
 * 用户标识只允许字母、数字、点、下划线和连字符；其他字符替换为下划线。
 * 登录用户变化时丢弃旧的会话选择，恢复该用户自己的默认 Qt 线程。
 * 若桥接尚未运行则延迟启动，否则立即尝试调度队首请求。
 * @param request 已包含 type 以及可选 message 的协议对象。
 * @param userId 未经清洗的应用用户标识。
 */
void DeerService::enqueueRequest(QJsonObject request, const QString &userId)
{
    QString safeUserId = userId;
    safeUserId.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9._-]")), QStringLiteral("_"));
    if (safeUserId.isEmpty()) {
        safeUserId = QStringLiteral("local");
    }
    if (m_activeUserKey != safeUserId) {
        m_activeUserKey = safeUserId;
        m_selectedThreadId.clear();
    }
    if (m_selectedThreadId.isEmpty()) {
        m_selectedThreadId = QStringLiteral("wxchat-ai-%1").arg(safeUserId.left(60));
    }
    request.insert(QStringLiteral("user_id"), QStringLiteral("wxchat-%1").arg(safeUserId.left(60)));
    request.insert(QStringLiteral("thread_id"), m_selectedThreadId);
    m_requests.enqueue(request);
    if (m_process.state() == QProcess::NotRunning) {
        startBridge();
    } else {
        dispatchNext();
    }
}

/**
 * @brief 按开发、发布和当前工作目录三种布局定位 Python 项目。
 *
 * 仅把存在 pyproject.toml 的目录视为有效项目，
 * 防止在错误工作目录中启动同名模块或读取其他位置的配置。
 * @return 规范化项目绝对路径；未找到时返回空字符串。
 */
QString DeerService::findProjectRoot() const
{
    const QString appDir = QCoreApplication::applicationDirPath();
    const QStringList candidates = {
        QDir(appDir).absoluteFilePath(QStringLiteral("../../../service_ai/deereverywhere/deereverywhere")),
        QDir(appDir).absoluteFilePath(QStringLiteral("service_ai/deereverywhere/deereverywhere")),
        QDir::current().absoluteFilePath(QStringLiteral("service_ai/deereverywhere/deereverywhere"))
    };
    for (const QString &candidate : candidates) {
        const QString root = QDir::cleanPath(candidate);
        if (QFileInfo::exists(QDir(root).filePath(QStringLiteral("pyproject.toml")))) {
            return root;
        }
    }
    return {};
}

/**
 * @brief 确定用于启动 DeerEverywhere 的解释器命令。
 *
 * 优先尊重 DEEREVERYWHERE_PYTHON，随后使用项目验证过的本机路径，
 * 最后退回 PATH 中的 python，具体版本校验交给 pyproject 依赖环境。
 * @return 可传给 QProcess::start 的解释器路径或命令名。
 */
QString DeerService::findPython() const
{
    const QString configured = qEnvironmentVariable("DEEREVERYWHERE_PYTHON");
    if (!configured.isEmpty()) {
        return configured;
    }
    if (QFileInfo::exists(QStringLiteral("D:/apy/python.exe"))) {
        return QStringLiteral("D:/apy/python.exe");
    }
    return QStringLiteral("python");
}

/**
 * @brief 配置环境并启动无缓冲 JSON Lines 桥接模块。
 *
 * PYTHONPATH 只指向当前项目 src，工作目录用于稳定解析 .env 和运行目录。
 * PYTHONUTF8 保证 Windows 管道中的中文不会受系统代码页影响。
 * 项目缺失时同步发出错误并清空待处理请求。
 */
void DeerService::startBridge()
{
    const QString root = findProjectRoot();
    if (root.isEmpty()) {
        emit replyError(QStringLiteral("找不到 DeerEverywhere 项目目录"));
        m_requests.clear();
        return;
    }
    QProcessEnvironment environment = QProcessEnvironment::systemEnvironment();
    environment.insert(QStringLiteral("PYTHONPATH"), QDir(root).filePath(QStringLiteral("src")));
    environment.insert(QStringLiteral("PYTHONUTF8"), QStringLiteral("1"));
    m_process.setProcessEnvironment(environment);
    m_process.setWorkingDirectory(root);
    m_lastStderr.clear();
    m_process.start(findPython(), {QStringLiteral("-u"), QStringLiteral("-m"), QStringLiteral("deereverywhere.bridge")});
}

/**
 * @brief 在进程可写且服务空闲时发送唯一的队首请求。
 *
 * 每个 JSON 文档使用紧凑编码并以换行终止，Python 因而可以逐行消费。
 * m_busy 在收到 reply、error 或其他 terminal 事件前保持为 true，
 * 从协议层杜绝多个回复与聊天气泡互相串线。
 */
void DeerService::dispatchNext()
{
    if (m_busy || m_requests.isEmpty() || m_process.state() != QProcess::Running) {
        return;
    }
    m_busy = true;
    const QByteArray line = QJsonDocument(m_requests.head()).toJson(QJsonDocument::Compact) + '\n';
    if (m_process.write(line) < 0) {
        emit replyError(QStringLiteral("无法向 DeerEverywhere 发送消息"));
        finishCurrentRequest();
    }
}

/**
 * @brief 增量消费 Python 标准输出并恢复完整协议事件。
 *
 * QProcess 可能在任意字节边界触发 readyRead，因此先累积到缓冲区，
 * 再按换行提取完整 UTF-8 JSON；末尾半行留给下一次读取。
 * 非 JSON 输出视为协议错误并结束当前请求，避免错误绑定到下一请求。
 */
void DeerService::consumeStdout()
{
    m_stdoutBuffer += m_process.readAllStandardOutput();
    qsizetype newline = -1;
    while ((newline = m_stdoutBuffer.indexOf('\n')) >= 0) {
        const QByteArray line = m_stdoutBuffer.left(newline).trimmed();
        m_stdoutBuffer.remove(0, newline + 1);
        if (line.isEmpty()) {
            continue;
        }
        QJsonParseError error;
        const QJsonDocument document = QJsonDocument::fromJson(line, &error);
        if (error.error != QJsonParseError::NoError || !document.isObject()) {
            emit replyError(QStringLiteral("DeerEverywhere 返回了无法解析的数据"));
            finishCurrentRequest();
            continue;
        }
        handleEvent(document.object());
    }
}

/**
 * @brief 将 Python 协议事件转换成强类型 Qt 信号。
 *
 * status 和非终止 memory 事件只更新界面状态；reply、error、sessions、
 * history 以及带 terminal 标志的 memory 会完成当前请求并调度下一项。
 * 未知事件被忽略，以便协议未来增加向后兼容的可选通知。
 * @param event 已通过 JSON 语法校验的单个事件对象。
 */
void DeerService::handleEvent(const QJsonObject &event)
{
    const QString type = event.value(QStringLiteral("type")).toString();
    if (type == QStringLiteral("status")) {
        emit statusChanged(event.value(QStringLiteral("text")).toString());
    } else if (type == QStringLiteral("memory")) {
        emit memoryStateChanged(event.value(QStringLiteral("enabled")).toBool(),
                                event.value(QStringLiteral("count")).toInt(),
                                event.value(QStringLiteral("changed")).toBool());
        if (event.value(QStringLiteral("terminal")).toBool()) {
            finishCurrentRequest();
        }
    } else if (type == QStringLiteral("sessions")) {
        emit sessionListReady(event.value(QStringLiteral("sessions")).toArray());
        finishCurrentRequest();
    } else if (type == QStringLiteral("history")) {
        emit sessionHistoryReady(event.value(QStringLiteral("messages")).toArray());
        finishCurrentRequest();
    } else if (type == QStringLiteral("reply")) {
        emit replyDone(event.value(QStringLiteral("text")).toString());
        finishCurrentRequest();
    } else if (type == QStringLiteral("error")) {
        emit replyError(event.value(QStringLiteral("message")).toString());
        finishCurrentRequest();
    }
}

/**
 * @brief 完成当前队首请求并继续串行队列。
 *
 * 空队列保护允许错误路径安全地重复收敛，避免 dequeue 断言失败。
 * 状态先恢复为空闲，再调用 dispatchNext 发送可能存在的下一项。
 */
void DeerService::finishCurrentRequest()
{
    if (!m_requests.isEmpty()) {
        m_requests.dequeue();
    }
    m_busy = false;
    dispatchNext();
}
