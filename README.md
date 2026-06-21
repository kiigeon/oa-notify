# OA通知自动推送

定时抓取南昌交通学院OA通知和公文，每天汇总推送到邮箱。

## 环境变量

| 变量名 | 说明 | 必填 |
|--------|------|------|
| OA_USERNAME | OA账号 | 是 |
| OA_PASSWORD | OA密码 | 是 |
| SMTP_USERNAME | QQ邮箱地址 | 是 |
| SMTP_PASSWORD | QQ邮箱授权码 | 是 |
| EMAIL_FROM | 发件人邮箱 | 是 |
| EMAIL_TO | 收件人邮箱(逗号分隔) | 是 |

## 本地测试

```bash
# Windows
set OA_PASSWORD=你的OA密码
set SMTP_USERNAME=你的QQ邮箱
set SMTP_PASSWORD=你的QQ邮箱授权码
set EMAIL_FROM=你的QQ邮箱
set EMAIL_TO=收件人邮箱

py main.py
```

## 部署

GitHub Actions 自动运行，每天 8:00 和 14:00 (北京时间)。
