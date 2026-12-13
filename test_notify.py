# -*- coding: utf-8 -*-
"""一次性通道测试：验证邮件多通道与企业微信分段（跑完即删）"""
import main

print("SMTP_SERVER:", main.SMTP_SERVER)
print("EMAIL_FROM:", main.EMAIL_FROM)
print("EMAIL_TO:", main.EMAIL_TO)

# 1. 邮件通道
ok_email = main.send_email(
    "OA通知通道测试",
    "<p>这是一封通道测试邮件，用于验证 SSL465 / TLS587 的回退链路，可忽略。</p>",
)
print("EMAIL_RESULT:", ok_email)

# 2. 企业微信分段
long_text = "## 企业微信分段测试\n" + "\n".join(
    "第%d行：这是一段用于验证分段发送的较长文本，包含中文与符号，确保 UTF-8 字节切分正确。" % i
    for i in range(1, 201)
)
pieces = main._split_markdown(long_text)
print("WECHAT_PIECES:", len(pieces), "BYTES:", [len(p.encode("utf-8")) for p in pieces])
ok_wx = True
for i, p in enumerate(pieces):
    if not main._wechat_send(p):
        ok_wx = False
        print("WECHAT_PIECE_FAIL:", i + 1)
print("WECHAT_RESULT:", ok_wx)

print("[TEST DONE]")