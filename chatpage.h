#ifndef CHATPAGE_H
#define CHATPAGE_H

#include <QWidget>
#include <QMap>
#include <QPointer>
#include <QStringList>
#include "userdata.h"

class TextBubble;
class QToolButton;

namespace Ui {
class ChatPage;
}

class ChatPage : public QWidget
{
    Q_OBJECT

public:
    explicit ChatPage(QWidget *parent = nullptr);
    ~ChatPage();
    void SetUserInfo(std::shared_ptr<UserInfo> user_info);
    void AppendChatMsg(std::shared_ptr<TextChatData> msg);


protected:
    void paintEvent(QPaintEvent* event);

private slots:
    void on_send_btn_clicked();
    void on_receive_btn_clicked();

private:
    void clearItems();
    void handleAIChat(const QString& userMsg);
    void appendAIMessage(const QString& text, const QString& name = QStringLiteral("DeerEverywhere"));
    void updateAIProgress(const QString& status);
    QString currentAIUserId() const;
    Ui::ChatPage *ui;
    std::shared_ptr<UserInfo> _user_info;
    QMap<QString, QWidget*> _bubble_map;
    QToolButton* _session_btn = nullptr;
    QPointer<TextBubble> _ai_progress_bubble;
    QStringList _ai_progress_lines;
signals:
    void sig_append_send_chat_msg(std::shared_ptr<TextChatData> msg);
};

#endif // CHATPAGE_H
