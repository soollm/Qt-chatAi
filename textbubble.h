#ifndef TEXTBUBBLE_H
#define TEXTBUBBLE_H
#include <QTextEdit>
#include <QHBoxLayout>
#include "bubbleframe.h"


class TextBubble : public BubbleFrame
{
    Q_OBJECT
public:
    TextBubble(ChatRole role, const QString& text, QWidget* parent = nullptr);
    void setText(const QString& text);
protected:
    bool eventFilter(QObject* o, QEvent* e);
private:
    void adjustTextHeight();
    void initStyleSheet();
private:
    QTextEdit* m_pTextEdit;
};

#endif // TEXTBUBBLE_H
