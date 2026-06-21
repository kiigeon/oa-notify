import requests
from bs4 import BeautifulSoup
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

# ============ 配置 ============
CAS_BASE = "https://cas.ncjti.edu.cn/cas"
PORTAL_URL = "https://my.ncjti.edu.cn/personal-center"

OA_USERNAME = os.environ.get("OA_USERNAME", "07113")
OA_PASSWORD = os.environ.get("OA_PASSWORD", "")

# 通知API
NOTICE_API = "https://my.ncjti.edu.cn/api/info/getTeaTzggListMoreURL?num=10"
DOCUMENT_API = "https://my.ncjti.edu.cn/api/info/getOADocumentList?pageNumber=1&pageSize=10"

# 邮件配置
SMTP_SERVER = "smtp.qq.com"
SMTP_PORT = 587
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")  # QQ邮箱授权码
EMAIL_FROM = os.environ.get("EMAIL_FROM", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")  # 逗号分隔多个收件人

# 企业微信Webhook
WECHAT_WEBHOOK = os.environ.get("WECHAT_WEBHOOK", "")

# Supabase配置
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")  # service_role key

# 历史记录文件（去重用，降级方案）
HISTORY_FILE = Path(__file__).parent / "history.json"


def load_history():
    """加载已推送的历史记录ID"""
    if HISTORY_FILE.exists():
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"notices": [], "documents": []}


def save_history(history):
    """保存已推送的历史记录ID"""
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def rsa_encrypt_zf(modulus_hex, exponent_hex, plaintext):
    """正方软件CAS的RSA加密（零填充，与JS RSAUtils.encryptedString一致）"""
    n = int(modulus_hex, 16)
    e = int(exponent_hex, 16)
    key_bytes = (n.bit_length() + 7) // 8
    chunk_size = key_bytes - 1  # JS: key.chunkSize = key.digitSize - 1

    # 字符串转字节数组
    a = [ord(c) for c in plaintext]
    # 零填充到chunk_size的倍数
    while len(a) % chunk_size != 0:
        a.append(0)

    # 分块加密
    result_parts = []
    for i in range(0, len(a), chunk_size):
        block = 0
        j = 0
        for k in range(i, min(i + chunk_size, len(a)), 2):
            digit = a[k]
            if k + 1 < len(a):
                digit += a[k + 1] << 8
            block += digit << (16 * j)
            j += 1
        crypt = pow(block, e, n)
        result_parts.append(format(crypt, "x"))

    return " ".join(result_parts)


def cas_login(session):
    """正方CAS登录：GET页面 -> 获取公钥 -> RSA加密密码 -> POST登录"""
    service_url = quote(PORTAL_URL, safe="")
    login_url = f"{CAS_BASE}/login?service={service_url}"

    # 1. GET登录页，提取execution
    resp = session.get(login_url, timeout=30)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "lxml")
    execution_inputs = soup.find_all("input", {"name": "execution"})
    if not execution_inputs:
        print("[ERROR] 无法提取execution字段")
        return False

    execution = execution_inputs[0].get("value", "")

    # 2. 获取RSA公钥
    pubkey_resp = session.get(f"{CAS_BASE}/v2/getPubKey", timeout=30)
    pubkey_resp.raise_for_status()
    pubkey_data = pubkey_resp.json()

    modulus = pubkey_data.get("modulus", "")
    exponent = pubkey_data.get("exponent", "")
    if not modulus or not exponent:
        print("[ERROR] 获取RSA公钥失败")
        return False

    # 3. RSA加密密码（先反转）
    reversed_pwd = OA_PASSWORD[::-1]
    encrypted_pwd = rsa_encrypt_zf(modulus, exponent, reversed_pwd)

    # 4. POST登录
    data = {
        "username": OA_USERNAME,
        "password": encrypted_pwd,
        "execution": execution,
        "_eventId": "submit",
    }

    session.headers.update({
        "Referer": login_url,
        "Origin": "https://cas.ncjti.edu.cn",
    })

    resp = session.post(login_url, data=data, timeout=30, allow_redirects=True)

    # 登录成功：重定向到门户（URL含personal-center且不含cas/login）
    if "personal-center" in resp.url and "cas/login" not in resp.url:
        print("[OK] CAS登录成功")
        return True

    # 检查错误
    soup = BeautifulSoup(resp.text, "lxml")
    msg = soup.find("span", id="msg")
    if msg:
        print(f"[ERROR] CAS登录失败: {msg.get_text(strip=True)}")
    else:
        print(f"[ERROR] CAS登录失败，最终URL: {resp.url}")

    return False


def fetch_notices(session):
    """获取OA通知列表"""
    try:
        resp = session.get(NOTICE_API, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data", {}).get("list", [])
        print(f"[OK] 获取通知列表: {len(items)} 条")
        return items
    except Exception as e:
        print(f"[ERROR] 获取通知列表失败: {e}")
        return []


def fetch_documents(session):
    """获取公文列表"""
    try:
        resp = session.get(DOCUMENT_API, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data", {}).get("list", {})
        if isinstance(items, dict):
            items = items.get("items", [])
        print(f"[OK] 获取公文列表: {len(items)} 条")
        return items
    except Exception as e:
        print(f"[ERROR] 获取公文列表失败: {e}")
        return []


def extract_id(item):
    """从通知/公文中提取唯一标识"""
    for key in ["id", "ID", "gwId", "tzggId", "noticeId", "docId"]:
        if key in item and item[key]:
            return str(item[key])
    title = item.get("title", "")
    date = item.get("time", item.get("date", ""))
    return f"{title}_{date}"


def extract_title(item):
    """提取标题"""
    for key in ["title", "BT", "mc", "name"]:
        if key in item and item[key]:
            return str(item[key])
    return "无标题"


def extract_date(item):
    """提取日期"""
    for key in ["time", "date", "FBSJ", "cjsj", "createTime", "publishDate"]:
        if key in item and item[key]:
            return str(item[key])
    return ""


def extract_url(item):
    """提取链接"""
    for key in ["url", "link", "href", "path"]:
        if key in item and item[key]:
            return str(item[key])
    return ""


def filter_new(items, history_key, history):
    """过滤出新的、未推送过的条目"""
    existing_ids = set(history.get(history_key, []))
    new_items = []
    for item in items:
        item_id = extract_id(item)
        if item_id not in existing_ids:
            new_items.append(item)
    return new_items


def build_email_html(notices, documents):
    """构建邮件HTML内容"""
    now = datetime.now().strftime("%Y年%m月%d日 %H:%M")

    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
body {{ font-family: "Microsoft YaHei", sans-serif; background: #f5f5f5; padding: 20px; }}
.container {{ max-width: 700px; margin: 0 auto; background: #fff; border-radius: 8px; padding: 24px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); }}
h1 {{ font-size: 20px; color: #1a73e8; border-bottom: 2px solid #1a73e8; padding-bottom: 8px; }}
h2 {{ font-size: 16px; color: #333; margin-top: 24px; }}
.item {{ padding: 10px 0; border-bottom: 1px solid #eee; }}
.item:last-child {{ border-bottom: none; }}
.title {{ font-size: 14px; color: #1a1a1a; text-decoration: none; }}
.title:hover {{ color: #1a73e8; }}
.date {{ font-size: 12px; color: #999; margin-left: 8px; }}
.empty {{ color: #999; font-size: 14px; padding: 16px 0; text-align: center; }}
.footer {{ margin-top: 24px; font-size: 12px; color: #bbb; text-align: center; }}
</style>
</head>
<body>
<div class="container">
<h1>南昌交通学院 OA 通知汇总</h1>
<p style="color:#666;font-size:13px;">生成时间：{now}</p>
"""

    # 通知部分
    html += "<h2>OA 通知</h2>"
    if notices:
        for item in notices:
            title = extract_title(item)
            date = extract_date(item)
            url = extract_url(item)
            date_display = f'<span class="date">{date}</span>' if date else ""
            if url:
                if url.startswith("/"):
                    url = f"https://my.ncjti.edu.cn{url}"
                html += f'<div class="item"><a class="title" href="{url}" target="_blank">{title}</a>{date_display}</div>'
            else:
                html += f'<div class="item"><span class="title">{title}</span>{date_display}</div>'
    else:
        html += '<p class="empty">暂无新通知</p>'

    # 公文部分
    html += "<h2>最新公文</h2>"
    if documents:
        for item in documents:
            title = extract_title(item)
            date = extract_date(item)
            url = extract_url(item)
            date_display = f'<span class="date">{date}</span>' if date else ""
            if url:
                if url.startswith("/"):
                    url = f"https://my.ncjti.edu.cn{url}"
                html += f'<div class="item"><a class="title" href="{url}" target="_blank">{title}</a>{date_display}</div>'
            else:
                html += f'<div class="item"><span class="title">{title}</span>{date_display}</div>'
    else:
        html += '<p class="empty">暂无新公文</p>'

    html += """
<div class="footer">本邮件由 OA 通知自动推送系统生成 | 南昌交通学院</div>
</div>
</body>
</html>"""
    return html


def build_markdown(notices, documents):
    """构建企业微信Markdown格式内容"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"## 南昌交通学院OA通知汇总\n> {now}\n"]

    lines.append("**OA通知**")
    if notices:
        for item in notices:
            title = extract_title(item)
            date = extract_date(item)
            date_str = f"（{date}）" if date else ""
            lines.append(f"- {title}{date_str}")
    else:
        lines.append("> 暂无新通知")

    lines.append("\n**最新公文**")
    if documents:
        for item in documents:
            title = extract_title(item)
            date = extract_date(item)
            date_str = f"（{date}）" if date else ""
            lines.append(f"- {title}{date_str}")
    else:
        lines.append("> 暂无新公文")

    return "\n".join(lines)


def send_wechat(notices, documents):
    """通过企业微信Webhook推送通知"""
    if not WECHAT_WEBHOOK:
        print("[WARN] 未配置企业微信Webhook，跳过")
        return False

    content = build_markdown(notices, documents)
    payload = {
        "msgtype": "markdown",
        "markdown": {"content": content}
    }

    try:
        resp = requests.post(WECHAT_WEBHOOK, json=payload, timeout=30)
        data = resp.json()
        if data.get("errcode") == 0:
            print("[OK] 企业微信推送成功")
            return True
        else:
            print(f"[ERROR] 企业微信推送失败: {data.get('errmsg', 'unknown')}")
            return False
    except Exception as e:
        print(f"[ERROR] 企业微信推送异常: {e}")
        return False


def send_email(subject, html_content):
    """发送邮件"""
    if not SMTP_USERNAME or not SMTP_PASSWORD or not EMAIL_FROM:
        print("[WARN] 邮件配置不完整，跳过发送")
        return False

    recipients = [addr.strip() for addr in EMAIL_TO.split(",") if addr.strip()]
    if not recipients:
        print("[WARN] 无收件人，跳过发送")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = EMAIL_FROM
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(html_content, "html", "utf-8"))

    try:
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30)
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.sendmail(EMAIL_FROM, recipients, msg.as_string())
        server.quit()
        print(f"[OK] 邮件发送成功 -> {', '.join(recipients)}")
        return True
    except Exception as e:
        print(f"[ERROR] 邮件发送失败: {e}")
        return False


def save_to_supabase(notices, documents):
    """将新通知/公文写入Supabase数据库"""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return False

    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",  # upsert模式
    }

    ok = True

    # 写入通知
    if notices:
        rows = []
        for item in notices:
            rows.append({
                "id": extract_id(item),
                "title": extract_title(item),
                "date": extract_date(item),
                "url": extract_url(item),
                "category": "notice",
            })
        try:
            resp = requests.post(
                f"{SUPABASE_URL}/rest/v1/notices",
                headers=headers,
                json=rows,
                timeout=30,
            )
            if resp.status_code in (200, 201):
                print(f"[OK] 写入 {len(rows)} 条通知到Supabase")
            else:
                print(f"[ERROR] 写入通知失败: {resp.status_code} {resp.text[:100]}")
                ok = False
        except Exception as e:
            print(f"[ERROR] Supabase通知写入异常: {e}")
            ok = False

    # 写入公文
    if documents:
        rows = []
        for item in documents:
            rows.append({
                "id": extract_id(item),
                "title": extract_title(item),
                "date": extract_date(item),
                "url": extract_url(item),
                "category": "document",
            })
        try:
            resp = requests.post(
                f"{SUPABASE_URL}/rest/v1/documents",
                headers=headers,
                json=rows,
                timeout=30,
            )
            if resp.status_code in (200, 201):
                print(f"[OK] 写入 {len(rows)} 条公文到Supabase")
            else:
                print(f"[ERROR] 写入公文失败: {resp.status_code} {resp.text[:100]}")
                ok = False
        except Exception as e:
            print(f"[ERROR] Supabase公文写入异常: {e}")
            ok = False

    return ok


def main():
    if not OA_PASSWORD:
        print("[ERROR] 未设置OA密码，请设置环境变量 OA_PASSWORD")
        return

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    })

    # 1. CAS登录
    if not cas_login(session):
        print("[FATAL] 登录失败，退出")
        return

    # 2. 访问门户首页（必须，否则API返回203）
    try:
        session.get(PORTAL_URL, timeout=30)
    except Exception:
        pass  # 门户SPA可能返回500，但cookie已设置

    # 3. 抓取通知和公文
    all_notices = fetch_notices(session)
    all_documents = fetch_documents(session)

    if not all_notices and not all_documents:
        print("[WARN] 未获取到任何通知或公文，可能是API接口变更")
        return

    # 4. 过滤新条目（去重）
    history = load_history()
    new_notices = filter_new(all_notices, "notices", history)
    new_documents = filter_new(all_documents, "documents", history)

    print(f"[INFO] 新通知: {len(new_notices)} 条, 新公文: {len(new_documents)} 条")

    # 如果没有新内容，不发邮件（首次运行除外）
    is_first_run = not history.get("notices") and not history.get("documents")

    if not new_notices and not new_documents:
        if is_first_run:
            new_notices = all_notices
            new_documents = all_documents
            print("[INFO] 首次运行，推送当前所有条目")
        else:
            print("[INFO] 无新通知/公文，不发邮件")
            return

    # 5. 发送邮件 + 企业微信
    today = datetime.now().strftime("%Y-%m-%d")
    subject = f"南昌交通学院OA通知汇总 ({today})"
    html = build_email_html(new_notices, new_documents)
    email_ok = send_email(subject, html)
    wechat_ok = send_wechat(new_notices, new_documents)

    # 邮件发送失败时保存到本地文件（方便调试）
    if not email_ok:
        output_file = Path(__file__).parent / f"notify_{today}.html"
        with open(output_file, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"[INFO] 邮件未发送，内容已保存到 {output_file}")

    # 6. 写入Supabase数据库
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        supabase_ok = save_to_supabase(new_notices, new_documents)
        if supabase_ok:
            print("[OK] 通知已写入Supabase数据库")
    else:
        print("[WARN] 未配置Supabase，跳过数据库写入")

    # 7. 更新历史记录（JSON降级去重）
    for item in new_notices:
        history.setdefault("notices", []).append(extract_id(item))
    for item in new_documents:
        history.setdefault("documents", []).append(extract_id(item))

    # 只保留最近500条ID
    for key in ["notices", "documents"]:
        if len(history.get(key, [])) > 500:
            history[key] = history[key][-500:]

    save_history(history)
    print("[DONE] 完成")


if __name__ == "__main__":
    main()
