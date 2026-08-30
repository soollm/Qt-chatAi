#include "chatpage.h"
#include "ui_chatpage.h"
#include "chatitembase.h"
#include <QStyleOption>
#include <QPainter>
#include "chatitembase.h"
#include "textbubble.h"
#include "picturebubble.h"
#include "messagetextedit.h"
#include "usermgr.h"
#include <QJsonArray>
#include <QJsonObject>
#include <QJsonDocument>
#include "tcpmgr.h"
#include <QUuid>
#include <QMenu>
#include <QToolButton>
#include "service_ai/deerservice.h"

ChatPage::ChatPage(QWidget *parent) :
    QWidget(parent),
    ui(new Ui::ChatPage)
{
    ui->setupUi(this);
    // 设置按钮样式
    ui->receive_btn->SetState("normal", "hover","press");
    ui->send_btn->SetState("normal", "hover", "press");

    // 设置图标样式
    ui->emo_lb->SetState("normal", "hover", "press", "normal", "hover", "press");
    ui->file_lb->SetState("normal", "hover", "press", "normal", "hover", "press");

    // 添加回车发送消息信号
    connect(ui->chatEdit, &MessageTextEdit::send, this, &ChatPage::on_send_btn_clicked);
    ui->horizontalLayout_5->addStretch();
    _session_btn = new QToolButton(ui->title_wid);
    _session_btn->setText(QStringLiteral("历史会话"));
    _session_btn->setToolTip(QStringLiteral("继续 DeerEverywhere CLI 或 Qt 的历史会话"));
    _session_btn->setPopupMode(QToolButton::InstantPopup);
    _session_btn->setMenu(new QMenu(_session_btn));
    ui->horizontalLayout_5->addWidget(_session_btn);
    _session_btn->hide();
    connect(DeerService::instance(), &DeerService::statusChanged, this, &ChatPage::updateAIProgress);
    connect(DeerService::instance(), &DeerService::sessionListReady, this, [this](const QJsonArray& sessions) {
        QMenu* menu = _session_btn->menu();
        menu->clear();
        menu->addAction(QStringLiteral("新建会话"), this, [this]() {
            updateAIProgress(QStringLiteral("正在创建新会话……"));
            DeerService::instance()->startNewSession(currentAIUserId());
        });
        menu->addAction(QStringLiteral("刷新列表"), this, [this]() {
            DeerService::instance()->requestSessions(currentAIUserId());
        });
        menu->addSeparator();
        for (const QJsonValue& value : sessions) {
            const QJsonObject session = value.toObject();
            QString label = session.value(QStringLiteral("title")).toString();
            const QString updated = session.value(QStringLiteral("updated_at")).toString();
            if (label.size() > 32) label = label.left(32) + QStringLiteral("…");
            QAction* action = menu->addAction(QStringLiteral("%1  %2").arg(label, updated.left(16)));
            const QString threadId = session.value(QStringLiteral("thread_id")).toString();
            connect(action, &QAction::triggered, this, [this, threadId]() {
                updateAIProgress(QStringLiteral("正在载入历史会话……"));
                DeerService::instance()->selectSession(threadId, currentAIUserId());
            });
        }
        _session_btn->setText(QStringLiteral("历史会话 (%1)").arg(sessions.size()));
    });
    connect(DeerService::instance(), &DeerService::sessionHistoryReady, this, [this](const QJsonArray& messages) {
        if (!_user_info || _user_info->_uid != -1) return;
        clearItems();
        const auto self = UserMgr::GetInstance()->GetUserInfo();
        for (const QJsonValue& value : messages) {
            const QJsonObject message = value.toObject();
            const QString text = message.value(QStringLiteral("text")).toString();
            if (message.value(QStringLiteral("role")).toString() == QStringLiteral("user")) {
                ChatRole role = ChatRole::Self;
                ChatItemBase* item = new ChatItemBase(role);
                item->setUserName(self ? self->_name : QStringLiteral("我"));
                item->setUserIcon(QPixmap(self ? self->_icon : QString()));
                item->setWidget(new TextBubble(role, text));
                ui->chat_data_list->appendChatItem(item);
            } else {
                appendAIMessage(text, QStringLiteral("DeerEverywhere · 历史"));
            }
        }
        appendAIMessage(messages.isEmpty() ? QStringLiteral("已创建新会话。")
                                           : QStringLiteral("历史会话已载入，可以继续追问。"),
                        QStringLiteral("系统"));
    });
    connect(DeerService::instance(), &DeerService::replyDone, this, [this](const QString& response) {
        if (!_user_info || _user_info->_uid != -1) return;
        updateAIProgress(QStringLiteral("处理完成"));
        _ai_progress_bubble = nullptr;
        _ai_progress_lines.clear();
        appendAIMessage(response);
    });
    connect(DeerService::instance(), &DeerService::replyError, this, [this](const QString& reason) {
        if (!_user_info || _user_info->_uid != -1) return;
        updateAIProgress(QStringLiteral("处理失败"));
        _ai_progress_bubble = nullptr;
        _ai_progress_lines.clear();
        appendAIMessage(QStringLiteral("AI 回复失败：") + reason);
    });
}

ChatPage::~ChatPage()
{
    delete ui;
}

void ChatPage::SetUserInfo(std::shared_ptr<UserInfo> user_info)
{
    _user_info = user_info;
    // 设置界面显示
    ui->title_lb->setText(_user_info->_name);
    ui->chat_data_list->removeAllItem();
    _ai_progress_bubble = nullptr;
    _ai_progress_lines.clear();
    const bool isAI = _user_info->_uid == -1;
    _session_btn->setVisible(isAI);
    if (isAI) {
        _session_btn->setText(QStringLiteral("历史会话 (…)"));
        DeerService::instance()->requestSessions(currentAIUserId());
    }
    for(auto& msg : user_info->_chat_msgs)
    {
        AppendChatMsg(msg);
    }
}

void ChatPage::AppendChatMsg(std::shared_ptr<TextChatData> msg)
{
    auto self_info = UserMgr::GetInstance()->GetUserInfo();
    ChatRole role;
    if(msg->_from_uid == self_info->_uid)
    {
        role = ChatRole::Self;
        ChatItemBase* pChatItem = new ChatItemBase(role);

        pChatItem->setUserName(self_info->_name);
        pChatItem->setUserIcon(QPixmap(self_info->_icon));

        QWidget* pBubble = nullptr;
        pBubble = new TextBubble(role, msg->_msg_content);
        pChatItem->setWidget(pBubble);
        ui->chat_data_list->appendChatItem(pChatItem);
    }
    else
    {
        role = ChatRole::Other;
        ChatItemBase* pChatItem = new ChatItemBase(role);
        auto friend_info = UserMgr::GetInstance()->GetFriendById(msg->_from_uid);
        if(friend_info == nullptr)
        {
            delete pChatItem;
            return;
        }

        pChatItem->setUserName(friend_info->_name);
        pChatItem->setUserIcon(QPixmap(friend_info->_icon));

        QWidget* pBubble = nullptr;
        pBubble  = new TextBubble(role, msg->_msg_content);
        pChatItem->setWidget(pBubble);
        ui->chat_data_list->appendChatItem(pChatItem);
    }
}

void ChatPage::paintEvent(QPaintEvent *event)
{
    Q_UNUSED(event);
    QStyleOption opt;
    opt.initFrom(this);
    QPainter p(this);
    style()->drawPrimitive(QStyle::PE_Widget, &opt, &p, this);

}

void ChatPage::on_send_btn_clicked()
{
       if(_user_info == nullptr)
       {
           qDebug()<<"friend_info is empty";
           return;
       }

       // 检查是否是AI对话
       if(_user_info->_uid == -1)
       {
           auto pTextEdit = ui->chatEdit;
           const QVector<MsgInfo>& msgList = pTextEdit->getMsgList();

           auto user_info = UserMgr::GetInstance()->GetUserInfo();
           ChatRole role = ChatRole::Self;

           for(int i=0; i<msgList.size(); ++i)
           {
               if(msgList[i].msgFlag == "text")
               {
                   ChatItemBase *pChatItem = new ChatItemBase(role);
                   pChatItem->setUserName(user_info->_name);
                   pChatItem->setUserIcon(QPixmap(user_info->_icon));
                   QWidget *pBubble = new TextBubble(role, msgList[i].content);
                   pChatItem->setWidget(pBubble);
                   ui->chat_data_list->appendChatItem(pChatItem);

                   handleAIChat(msgList[i].content);
               }
           }
           return;
       }

       auto user_info = UserMgr::GetInstance()->GetUserInfo();
       auto pTextEdit = ui->chatEdit;
       ChatRole role = ChatRole::Self;
       QString userName = user_info->_name;
       QString userIcon = user_info->_icon;

       const QVector<MsgInfo>& msgList = pTextEdit->getMsgList();
       QJsonObject textObj;
       QJsonArray textArray;
       int txt_size = 0;
       for(int i=0; i<msgList.size(); ++i)
       {
           //消息内容长度超过最大长度就跳过
           if(msgList[i].content.length() > 1024)
               continue;

           QString type = msgList[i].msgFlag;
           ChatItemBase *pChatItem = new ChatItemBase(role);

           pChatItem->setUserName(userName);
           pChatItem->setUserIcon(QPixmap(userIcon));

           QWidget *pBubble = nullptr;
           if(type == "text")
           {
               QUuid uuid = QUuid::createUuid();
               QString uuidString = uuid.toString();

               pBubble = new TextBubble(role, msgList[i].content);
               // 发送已累积的消息并重置.
               if(txt_size + msgList[i].content.length() > 1024)
               {
                   textObj["fromuid"] = user_info->_uid;
                   textObj["touid"] = _user_info->_uid;
                   textObj["text_array"] = textArray;
                   QJsonDocument doc(textObj);
                   QByteArray jsonData = doc.toJson(QJsonDocument::Compact);
                   // //发送并清空之前累计的文本列表
                   txt_size = 0;
                   textArray = QJsonArray();
                   textObj = QJsonObject();

                   emit TcpMgr::GetInstance()->sig_send_data(ReqId::ID_TEXT_CHAT_MSG_REQ, jsonData);
               }

               //将bubble和uid绑定，以后可以等网络返回消息后设置是否送达
               // _bubble_map[uuidString] = pBubble;
               txt_size += msgList[i].content.length();
               QJsonObject obj;
               QByteArray utf8Message = msgList[i].content.toUtf8();
               obj["content"] = QString::fromUtf8(utf8Message);
               obj["msgid"] = uuidString;
               textArray.append(obj);

               // 触发信号更新本地聊天记录
               auto txt_msg = std::make_shared<TextChatData>(uuidString, obj["content"].toString(),
                   user_info->_uid, _user_info->_uid);

               emit sig_append_send_chat_msg(txt_msg);
           }
           else if(type == "image")
           {
               pBubble = new PictureBubble(QPixmap(msgList[i].content) , role);
           }
           else if(type == "file")
           {

           }
           // :) 添加气泡到聊天界面
           if(pBubble != nullptr)
           {
               pChatItem->setWidget(pBubble);
               ui->chat_data_list->appendChatItem(pChatItem);
           }
       }

       qDebug() << "textArray is " << textArray;
      //发送给服务器
      textObj["text_array"] = textArray;
      textObj["fromuid"] = user_info->_uid;
      textObj["touid"] = _user_info->_uid;
      QJsonDocument doc(textObj);
      QByteArray jsonData = doc.toJson(QJsonDocument::Compact);
      //发送并清空之前累计的文本列表
      txt_size = 0;
      textArray = QJsonArray();
      textObj = QJsonObject();
      //发送tcp请求给chat server
      emit TcpMgr::GetInstance()->sig_send_data(ReqId::ID_TEXT_CHAT_MSG_REQ, jsonData);
}

void ChatPage::on_receive_btn_clicked()
{
    auto pTextEdit = ui->chatEdit;
    ChatRole role = ChatRole::Other;
    QString userName = _user_info->_name;
    QString userIcon = _user_info->_icon;

    const QVector<MsgInfo>& msgList = pTextEdit->getMsgList();
    for(int i=0; i<msgList.size(); ++i)
    {
        QString type = msgList[i].msgFlag;
        ChatItemBase *pChatItem = new ChatItemBase(role);
        pChatItem->setUserName(userName);
        pChatItem->setUserIcon(QPixmap(userIcon));
        QWidget *pBubble = nullptr;
        if(type == "text")
        {
            pBubble = new TextBubble(role, msgList[i].content);
        }
        else if(type == "image")
        {
            pBubble = new PictureBubble(QPixmap(msgList[i].content) , role);
        }
        else if(type == "file")
        {

        }
        if(pBubble != nullptr)
        {
            pChatItem->setWidget(pBubble);
            ui->chat_data_list->appendChatItem(pChatItem);
        }
    }
}

void ChatPage::clearItems()
{
    _ai_progress_bubble = nullptr;
    _ai_progress_lines.clear();
    ui->chat_data_list->removeAllItem();
}

void ChatPage::appendAIMessage(const QString& text, const QString& name)
{
    ChatRole role = ChatRole::Other;
    ChatItemBase* item = new ChatItemBase(role);
    item->setUserName(name);
    item->setUserIcon(QPixmap(":/res/deepseek.png"));
    item->setWidget(new TextBubble(role, text));
    ui->chat_data_list->appendChatItem(item);
}

void ChatPage::updateAIProgress(const QString& status)
{
    if (!_user_info || _user_info->_uid != -1 || status.trimmed().isEmpty()) {
        return;
    }
    if (!_ai_progress_bubble) {
        ChatRole role = ChatRole::Other;
        ChatItemBase* item = new ChatItemBase(role);
        item->setUserName(QStringLiteral("DeerEverywhere · 执行进度"));
        item->setUserIcon(QPixmap(":/res/deepseek.png"));
        _ai_progress_bubble = new TextBubble(role, status);
        item->setWidget(_ai_progress_bubble);
        ui->chat_data_list->appendChatItem(item);
    }
    if (_ai_progress_lines.isEmpty() || _ai_progress_lines.last() != status) {
        _ai_progress_lines.append(status);
    }
    while (_ai_progress_lines.size() > 10) {
        _ai_progress_lines.removeFirst();
    }
    _ai_progress_bubble->setText(_ai_progress_lines.join('\n'));
}

QString ChatPage::currentAIUserId() const
{
    const auto user = UserMgr::GetInstance()->GetUserInfo();
    return user ? QString::number(user->_uid) : QStringLiteral("local");
}

void ChatPage::handleAIChat(const QString& userMsg)
{
    DeerService::instance()->sendMessage(userMsg, currentAIUserId());
}
