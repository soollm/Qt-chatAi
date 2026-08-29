#pragma once

#include <QObject>
#include <QByteArray>
#include <QJsonObject>
#include <QProcess>
#include <QQueue>

class DeerService final : public QObject
{
    Q_OBJECT

public:
    static DeerService *instance();
    void sendMessage(const QString &content, const QString &userId);

signals:
    void replyDone(const QString &reply);
    void replyError(const QString &reason);
    void statusChanged(const QString &status);

private:
    explicit DeerService(QObject *parent = nullptr);
    QString findProjectRoot() const;
    QString findPython() const;
    void startBridge();
    void dispatchNext();
    void consumeStdout();
    void handleEvent(const QJsonObject &event);
    void finishCurrentRequest();

    QProcess m_process;
    QQueue<QJsonObject> m_requests;
    QByteArray m_stdoutBuffer;
    QString m_lastStderr;
    bool m_busy = false;
};
