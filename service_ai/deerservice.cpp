#include "deerservice.h"

#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QProcessEnvironment>
#include <QRegularExpression>

DeerService *DeerService::instance()
{
    static DeerService service;
    return &service;
}

DeerService::DeerService(QObject *parent)
    : QObject(parent)
{
    connect(&m_process, &QProcess::started, this, &DeerService::dispatchNext);
    connect(&m_process, &QProcess::readyReadStandardOutput, this, &DeerService::consumeStdout);
    connect(&m_process, &QProcess::readyReadStandardError, this, [this]() {
        const QString text = QString::fromUtf8(m_process.readAllStandardError()).trimmed();
        if (!text.isEmpty()) {
            m_lastStderr = text.right(1000);
        }
    });
    connect(&m_process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) {
        if (m_busy || !m_requests.isEmpty()) {
            emit replyError(QStringLiteral("无法启动 DeerEverywhere：%1").arg(m_process.errorString()));
        }
        m_requests.clear();
        m_busy = false;
    });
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

void DeerService::sendMessage(const QString &content, const QString &userId)
{
    const QString trimmed = content.trimmed();
    if (trimmed.isEmpty()) {
        return;
    }
    QString safeUserId = userId;
    safeUserId.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9._-]")), QStringLiteral("_"));
    if (safeUserId.isEmpty()) {
        safeUserId = QStringLiteral("local");
    }
    QJsonObject request;
    request.insert(QStringLiteral("type"), QStringLiteral("chat"));
    request.insert(QStringLiteral("message"), trimmed);
    request.insert(QStringLiteral("user_id"), QStringLiteral("wxchat-%1").arg(safeUserId.left(60)));
    request.insert(QStringLiteral("thread_id"), QStringLiteral("wxchat-ai-%1").arg(safeUserId.left(60)));
    m_requests.enqueue(request);
    if (m_process.state() == QProcess::NotRunning) {
        startBridge();
    } else {
        dispatchNext();
    }
}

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

void DeerService::handleEvent(const QJsonObject &event)
{
    const QString type = event.value(QStringLiteral("type")).toString();
    if (type == QStringLiteral("status")) {
        emit statusChanged(event.value(QStringLiteral("text")).toString());
    } else if (type == QStringLiteral("reply")) {
        emit replyDone(event.value(QStringLiteral("text")).toString());
        finishCurrentRequest();
    } else if (type == QStringLiteral("error")) {
        emit replyError(event.value(QStringLiteral("message")).toString());
        finishCurrentRequest();
    }
}

void DeerService::finishCurrentRequest()
{
    if (!m_requests.isEmpty()) {
        m_requests.dequeue();
    }
    m_busy = false;
    dispatchNext();
}
