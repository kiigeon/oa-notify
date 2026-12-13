# -*- coding: utf-8 -*-
"""一次性企业微信通道实测（跑完即删）"""
import os
import time

import requests

wh = os.environ.get("WECHAT_WEBHOOK", "").strip()
print("WEBHOOK_SET:", bool(wh))
if not wh:
    print("[ERROR] 未配置 WECHAT_WEBHOOK")
    raise SystemExit(1)


def send(name, content):
    b = len(content.encode("utf-8"))
    try:
        r = requests.post(wh, json={"msgtype": "markdown", "markdown": {"content": content}}, timeout=30)
        try:
            d = r.json()
        except Exception:
            d = {"errcode": "?", "errmsg": r.text[:120]}
    except Exception as e:
        print("[%s] bytes=%d 异常: %r" % (name, b, e))
        return
    print("[%s] bytes=%d errcode=%s errmsg=%s" % (name, b, d.get("errcode"), str(d.get("errmsg"))[:100]))


stamp = time.strftime("%Y-%m-%d %H:%M:%S")

# 1. 短消息
send("短消息", "## OA 通道测试\n> 收到这条，说明企业微信推送正常。\n> 时间：%s" % stamp)

# 2. 模拟真实通知推送格式
lines = "\n".join(
    "- 第%d条：这是模拟通知推送的多行内容，用于验证 markdown 列表格式是否正常显示。" % i
    for i in range(1, 11)
)
send("真实格式", "## 南昌交通学院 OA 通知（测试）\n> 新增 10 条通知 / 2 条公文\n\n%s" % lines)

# 3. 接近 3500 分段余量的长消息（约 3800 字节，未超 4096）
base = "## 长消息测试（分段逻辑余量验证）\n> 本条约 3800 字节，脚本实际分段阈值是 3500 字节。\n\n"
unit = "· 填充内容行，包含中文、数字、符号，用于接近字节上限但不越界。\n"
content = base
while len(content.encode("utf-8")) < 3800:
    content += unit
send("长消息3800B", content)

# 4. 超限测试（预期 errcode 40058，用来证明分段确有必要）
over = "## 超限测试（预期失败）\n" + "\n".join("· " + "超限内容" * 40 for _ in range(10))
send("超限预期40058", over)

print("[WECHAT TEST DONE]")