# 测试模式说明

## 修改内容

### 1. 创建测试配置文件 `test/testconfig.h`
```cpp
#ifndef TESTCONFIG_H
#define TESTCONFIG_H

// 测试模式配置
inline constexpr bool TEST_MODE = true;

// 测试用户信息
inline constexpr const char* TEST_EMAIL = "test@example.com";
inline constexpr const char* TEST_PASSWORD = "test123";
inline constexpr int TEST_UID = 10001;
inline constexpr const char* TEST_TOKEN = "test_token_123456";
inline constexpr const char* TEST_NAME = "测试用户";

#endif // TESTCONFIG_H
```

### 2. 修改的文件

#### logindialog.cpp
- 添加头文件：`test/testconfig.h`、`usermgr.h`、`<QTimer>`
- 在 `on_login_btn_clicked()` 中添加测试模式判断，直接跳转聊天界面

#### registdialog.cpp
- 添加头文件：`test/testconfig.h`、`<QTimer>`
- 在 `on_get_code_clicked()` 中添加测试模式，显示验证码为 123456
- 在 `on_confirm_btn_clicked()` 中添加测试模式，直接注册成功

#### resetdialog.cpp
- 添加头文件：`test/testconfig.h`、`<QTimer>`
- 在 `on_verify_btn_clicked()` 中添加测试模式，显示验证码为 123456
- 在 `on_sure_btn_clicked()` 中添加测试模式，直接重置成功

#### tcpmgr.cpp
- 添加头文件：`test/testconfig.h`
- 在 `slot_send_data()` 中添加测试模式判断，跳过所有TCP发送

#### searchlist.cpp
- 添加头文件：`test/testconfig.h`、`usermgr.h`、`<QTimer>`
- 在搜索用户时添加测试模式，模拟返回搜索结果

## 使用方法

1. 编译运行项目
2. 输入任意邮箱（格式正确）和密码（6-15位）
3. 点击登录即可进入聊天界面
4. 搜索功能会返回模拟用户数据

## 测试模式功能

- ✅ 登录：跳过服务器验证，直接进入
- ✅ 注册：验证码123456，直接成功
- ✅ 重置密码：验证码123456，直接成功
- ✅ 搜索用户：返回模拟用户数据
- ✅ 发送消息：不发送到服务器
- ✅ 添加好友：不发送到服务器
- ✅ 心跳包：不发送到服务器

## 关闭测试模式

将 `test/testconfig.h` 中的 `TEST_MODE` 改为 `false`
