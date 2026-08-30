#pragma once

#include <QObject>
#include <QByteArray>
#include <QJsonArray>
#include <QJsonObject>
#include <QProcess>
#include <QQueue>

/**
 * @brief Qt 与 DeerEverywhere Python Agent 之间的常驻进程桥。
 *
 * 该类只负责进程生命周期、JSON Lines 协议和请求串行化，
 * 不读取模型密钥，也不在 C++ 内实现模型或记忆逻辑。
 * 所有公开调用都在对象所属的 Qt 主线程中执行。
 */
class DeerService final : public QObject
{
    Q_OBJECT

public:
    /** 返回进程内唯一服务实例，实例生命周期跟随应用程序。 */
    static DeerService *instance();

    /** 将一条用户消息加入队列；实际回复通过 replyDone 信号返回。 */
    void sendMessage(const QString &content, const QString &userId);

    /** 查询长期记忆开关和数量，不读取或返回具体记忆正文。 */
    void requestMemoryState(const QString &userId);

    /** 请求 SQLite 会话索引，结果通过 sessionListReady 返回。 */
    void requestSessions(const QString &userId);

    /** 选择并加载一个已有 thread_id，后续聊天继续写入该线程。 */
    void selectSession(const QString &threadId, const QString &userId);

    /** 创建新的安全 thread_id，并加载一份空会话历史。 */
    void startNewSession(const QString &userId);

signals:
    /** 一轮聊天正常完成，reply 是最终可展示文本。 */
    void replyDone(const QString &reply);

    /** 启动、协议或 Agent 调用失败时返回可安全展示的原因。 */
    void replyError(const QString &reason);

    /** Agent 思考、工具调用和抓取阶段发生变化。 */
    void statusChanged(const QString &status);

    /** 后端长期记忆状态变化；事件不携带记忆正文。 */
    void memoryStateChanged(bool enabled, int count, bool changed);

    /** SQLite 会话索引加载完成，每项包含标题、时间和 thread_id。 */
    void sessionListReady(const QJsonArray &sessions);

    /** 已选会话的可见用户/助手消息加载完成。 */
    void sessionHistoryReady(const QJsonArray &messages);

private:
    /** 建立 QProcess 信号连接；禁止外部直接构造服务。 */
    explicit DeerService(QObject *parent = nullptr);

    /** 定位包含 pyproject.toml 的 DeerEverywhere 项目根目录。 */
    QString findProjectRoot() const;

    /** 选择环境变量配置或本机默认的 Python 3.11 解释器。 */
    QString findPython() const;

    /** 使用 UTF-8、PYTHONPATH 和项目工作目录启动桥接模块。 */
    void startBridge();

    /** 补齐用户及会话字段，然后把结构化请求放入 FIFO 队列。 */
    void enqueueRequest(QJsonObject request, const QString &userId);

    /** 当进程空闲时发送队首请求，保证回复不会串线。 */
    void dispatchNext();

    /** 按换行切分标准输出，并解析完整 JSON 事件。 */
    void consumeStdout();

    /** 把桥接事件分派为 Qt 信号，并识别请求终止事件。 */
    void handleEvent(const QJsonObject &event);

    /** 移除已完成的队首请求，并继续调度下一项。 */
    void finishCurrentRequest();

    // 常驻 Python 子进程；密钥和 Agent 均只存在于该进程中。
    QProcess m_process;
    // 所有协议请求严格按先进先出顺序执行。
    QQueue<QJsonObject> m_requests;
    // 保存尚未形成完整 JSON 行的标准输出片段。
    QByteArray m_stdoutBuffer;
    // 仅保留有限长度的最近错误，避免无限积累日志。
    QString m_lastStderr;
    // 当前登录用户的安全标识，用于检测用户切换。
    QString m_activeUserKey;
    // 当前选中的 checkpoint 线程；聊天请求复用该值。
    QString m_selectedThreadId;
    // true 表示队首请求已发出且尚未收到终止事件。
    bool m_busy = false;
};
