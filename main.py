import requests
from bs4 import BeautifulSoup
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import json
import os
import time
import io
import struct
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urljoin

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


def extract_file_text(content_bytes, filename):
    """从附件文件中提取纯文本，支持 PDF/DOCX/DOC/PPTX"""
    fname_lower = filename.lower()

    # PDF
    if fname_lower.endswith(".pdf"):
        try:
            import pdfplumber
            pdf = pdfplumber.open(io.BytesIO(content_bytes))
            pages = []
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    pages.append(text)
            pdf.close()
            return "\n".join(pages)
        except Exception as e:
            return f"[PDF提取失败: {e}]"

    # DOCX
    if fname_lower.endswith(".docx"):
        try:
            from docx import Document
            doc = Document(io.BytesIO(content_bytes))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            # 也提取表格内容
            tables_text = []
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells)
                    if row_text.strip(" |"):
                        tables_text.append(row_text)
            return "\n".join(paragraphs + tables_text)
        except Exception as e:
            return f"[DOCX提取失败: {e}]"

    # PPTX
    if fname_lower.endswith(".pptx"):
        try:
            from pptx import Presentation
            prs = Presentation(io.BytesIO(content_bytes))
            slides = []
            for slide in prs.slides:
                texts = []
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        texts.append(shape.text.strip())
                if texts:
                    slides.append("\n".join(texts))
            return "\n".join(slides)
        except Exception as e:
            return f"[PPTX提取失败: {e}]"

    # 旧版 .doc (OLE2格式)
    if fname_lower.endswith(".doc"):
        try:
            import olefile
            return _extract_doc_ole(content_bytes)
        except ImportError:
            return "[DOC提取失败: 缺少olefile库]"
        except Exception as e:
            return f"[DOC提取失败: {e}]"

    # XLS/XLSX 简单处理
    if fname_lower.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(content_bytes), read_only=True)
            rows_text = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(max_row=50, values_only=True):
                    row_str = " | ".join(str(c) for c in row if c is not None)
                    if row_str.strip(" |"):
                        rows_text.append(row_str)
            wb.close()
            return "\n".join(rows_text)
        except Exception as e:
            return f"[XLSX提取失败: {e}]"

    return "[不支持的文件格式]"


def _extract_doc_ole(content_bytes):
    """从OLE2格式的.doc文件提取文本（支持WPS格式）"""
    import olefile
    ole = olefile.OleFileIO(io.BytesIO(content_bytes))

    text = ""

    # 先尝试从WordDocument流提取
    if ole.exists("WordDocument"):
        wd = ole.openstream("WordDocument").read()

        # 从WordDocument流中提取UTF-16LE中文文本
        # 扫描连续的CJK字符段
        segments = []
        current = []

        i = 0
        while i < len(wd) - 1:
            code = struct.unpack_from("<H", wd, i)[0]
            if (0x4E00 <= code <= 0x9FFF or      # CJK统一汉字
                0x3000 <= code <= 0x303F or        # CJK符号
                0xFF00 <= code <= 0xFFEF or        # 全角字符
                0x0020 <= code <= 0x007E or        # ASCII可打印
                code in (0x000A, 0x000D, 0x0009)): # 换行/制表
                current.append(chr(code))
            else:
                if len(current) > 5:
                    segments.append("".join(current))
                current = []
            i += 2

        if len(current) > 5:
            segments.append("".join(current))

        # 过滤掉纯数字/符号段，保留含中文的段
        meaningful = []
        for seg in segments:
            has_cjk = any("\u4e00" <= c <= "\u9fff" for c in seg)
            if has_cjk or len(seg) > 20:
                meaningful.append(seg)

        text = "\n".join(meaningful)

    # WPS格式：正文在Data流中（WordDocument流可能为空或只有格式数据）
    # 当WordDocument流提取不到有效文本时，尝试从Data流提取
    if not text and ole.exists("Data"):
        data_stream = ole.openstream("Data").read()
        segments = []
        current = []
        i = 0
        while i < len(data_stream) - 1:
            code = struct.unpack_from("<H", data_stream, i)[0]
            if (0x4E00 <= code <= 0x9FFF or
                0x3000 <= code <= 0x303F or
                0xFF00 <= code <= 0xFFEF or
                0x0020 <= code <= 0x007E or
                code in (0x000A, 0x000D, 0x0009)):
                current.append(chr(code))
            else:
                if len(current) > 5:
                    segments.append("".join(current))
                current = []
            i += 2

        if len(current) > 5:
            segments.append("".join(current))

        meaningful = []
        for seg in segments:
            has_cjk = any("\u4e00" <= c <= "\u9fff" for c in seg)
            if has_cjk or len(seg) > 20:
                meaningful.append(seg)

        text = "\n".join(meaningful)

    ole.close()

    # 尝试用libreoffice转换后提取（适用于WPS格式等复杂DOC文件）
    lo_text = _extract_doc_via_libreoffice(content_bytes)
    if lo_text:
        return lo_text

    # 质量检查：如果提取结果没有可读的中文句子，视为无效
    # 可读中文 = 包含中文标点（，。：；！？等）的连续文本
    if text:
        import re
        # 检查是否存在"中文标点+周围有中文字"的模式
        # 至少要有2个中文标点才算可读文本
        cn_puncts = set('，。：；！？、（）《》【】”“')
        punct_count = sum(1 for c in text if c in cn_puncts)
        if punct_count < 5:
            return ""

    return text

    return text


def _extract_doc_via_libreoffice(content_bytes):
    """用libreoffice将DOC转为DOCX后提取文本（仅GitHub Actions ubuntu环境可用）"""
    import subprocess
    import tempfile
    import os

    try:
        # 检查libreoffice是否可用
        result = subprocess.run(
            ["libreoffice", "--version"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode != 0:
            return ""
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""

    with tempfile.TemporaryDirectory() as tmpdir:
        doc_path = os.path.join(tmpdir, "input.doc")
        with open(doc_path, "wb") as f:
            f.write(content_bytes)

        try:
            # 转换为DOCX
            subprocess.run(
                ["libreoffice", "--headless", "--convert-to", "docx", "--outdir", tmpdir, doc_path],
                capture_output=True, text=True, timeout=30
            )
            docx_path = os.path.join(tmpdir, "input.docx")
            if not os.path.exists(docx_path):
                return ""

            with open(docx_path, "rb") as f:
                docx_content = f.read()

            return extract_file_text(docx_content, "input.docx")[:3000]
        except Exception:
            return ""


def fetch_content(session, url):
    """抓取通知/公文详情页正文+附件文本"""
    if not url:
        return ""
    if "cas.ncjti.edu.cn:81" in url:
        # 旧OA的SSO入口跳内网(172.16.40.x)，公网不可达，直接跳过，避免白等超时
        return ""
    try:
        full_url = url if url.startswith("http") else f"https://my.ncjti.edu.cn{url}"
        timeout = 60 if "sso.zf" in full_url else 30
        resp = session.get(full_url, timeout=timeout, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        base_url = resp.url.rsplit("?", 1)[0].rsplit("/", 1)[0] + "/"

        # === 检测是否为公文页面 ===
        # runflow.do: 标准公文页面（iframe嵌套内容页）
        # gwxxb.do: 另一种公文页面（可能直接显示内容或也有iframe）
        is_document = "runflow.do" in resp.url or "gwxxb.do" in resp.url
        
        if is_document:
            # 公文需要两步：先从外层页面提取隐藏字段，再请求内容页
            return _fetch_document_content(session, soup, base_url)

        # === 1. 通知：提取页面正文 ===
        body_text = ""
        for selector in [
            "div.newcont",        # 通知正文
            "div#tzggb.nrtr",     # 通知正文(带ID)
            "div.nrtr",           # 通用正文
            "div.article-content", "div.content", "div.detail-content",
            "div.notice-content", "div.doc-content",
            "div#content", "div#article", "article",
            "div.rich-text", "div.edui-body-container",
            "div.detail-body",
        ]:
            el = soup.select_one(selector)
            if el:
                text = el.get_text(separator="\n", strip=True)
                if len(text) > 20:
                    body_text = text[:5000]
                    break

        if not body_text:
            best_text = ""
            for tag in soup.find_all(["div", "article", "section", "td"]):
                cls = " ".join(tag.get("class", []))
                if any(kw in cls.lower() for kw in ["nav", "sidebar", "header", "footer", "menu", "breadcrumb"]):
                    continue
                text = tag.get_text(separator="\n", strip=True)
                if len(text) > len(best_text) and len(text) > 50:
                    best_text = text
            body_text = best_text[:5000] if best_text else ""

        # === 2. 通知：提取附件 ===
        attachment_texts = _extract_attachments(session, soup, base_url)

        # === 3. 组合 ===
        parts = []
        if body_text:
            parts.append(body_text)
        if attachment_texts:
            parts.append("\n---附件---\n" + "\n\n".join(attachment_texts))

        result = "\n\n".join(parts)
        return result[:8000] if result else ""

    except Exception as e:
        print(f"  [WARN] fetch_content failed {url[:60]}: {e}")
        return ""


def _extract_as_notice(session, soup, base_url):
    """公文页面 fallback：用通知的逻辑提取正文+附件"""
    body_text = ""
    for selector in [
        "div.newcont", "div#tzggb.nrtr", "div.nrtr",
        "div.article-content", "div.content", "div.detail-content",
        "div.notice-content", "div.doc-content",
        "div#content", "div#article", "article",
        "div.rich-text", "div.edui-body-container", "div.detail-body",
    ]:
        el = soup.select_one(selector)
        if el:
            text = el.get_text(separator="\n", strip=True)
            if len(text) > 20:
                body_text = text[:5000]
                break

    if not body_text:
        best_text = ""
        for tag in soup.find_all(["div", "article", "section", "td"]):
            cls = " ".join(tag.get("class", []))
            if any(kw in cls.lower() for kw in ["nav", "sidebar", "header", "footer", "menu", "breadcrumb"]):
                continue
            text = tag.get_text(separator="\n", strip=True)
            if len(text) > len(best_text) and len(text) > 50:
                best_text = text
        body_text = best_text[:5000] if best_text else ""

    attachment_texts = _extract_attachments(session, soup, base_url)

    parts = []
    if body_text:
        parts.append(body_text)
    if attachment_texts:
        parts.append("\n---附件---\n" + "\n\n".join(attachment_texts))

    result = "\n\n".join(parts)
    return result[:8000] if result else ""


def _fetch_document_content(session, outer_soup, base_url):
    """公文专用：两步抓取（外层页面→内容页→下载附件）"""
    body_text = ""
    attachment_texts = []

    # Step 1: 从外层页面提取隐藏字段
    gw_id_el = outer_soup.find("input", {"id": "gwxxb.id"})
    gw_rec_el = outer_soup.find("input", {"id": "gwxxb.gw_recordid"})
    htwj_el = outer_soup.find("input", {"id": "gwxxb.htwj_recordid"})

    if not gw_id_el or not gw_rec_el:
        # gwxxb.do?viewNewOne 格式的公文页面可能没有这些隐藏字段
        # fallback: 尝试用通知逻辑提取正文+附件
        return _extract_as_notice(session, outer_soup, base_url)

    gw_id = gw_id_el.get("value", "")
    gw_recordid = gw_rec_el.get("value", "")
    htwj_recordid = htwj_el.get("value", "") if htwj_el else ""

    # Step 2: 请求内容页（获取附件链接）
    # 实际iframe src格式: document.do?theAction=editContent&gwid={gw_id}&canedit=no&showhj=no&fullScreen=no&isff=yes
    # isff=yes 表示显示附件，fullScreen=no 非全屏模式
    if gw_id:
        try:
            content_url = (
                f"{base_url}document.do?theAction=editContent"
                f"&gwid={gw_id}"
                f"&canedit=no&showhj=no&fullScreen=no&isff=yes"
            )
            resp3 = session.get(content_url, timeout=30, allow_redirects=True)
            content_soup = BeautifulSoup(resp3.text, "lxml")

            # 先提取内容页正文（公文正文可能直接在内容页中）
            if not body_text:
                for selector in ["div.nrtr", "div.newcont", "div#content", "div.content"]:
                    el = content_soup.select_one(selector)
                    if el:
                        text = el.get_text(separator="\n", strip=True)
                        if len(text) > 20:
                            body_text = text[:5000]
                            break

            # 提取内容页中的附件链接
            for a_tag in content_soup.find_all("a", href=True):
                href = a_tag.get("href", "")
                text = a_tag.get_text(strip=True)
                if not href or not text or len(text) < 3:
                    continue
                # 公文附件链接格式: gwxxbviewhtml.do?theAction=downdoc&...
                # 或者直接包含下载关键词
                if "downdoc" in href or "download" in href.lower():
                    dl_url = urljoin(base_url, href)
                    file_text = _download_and_extract(session, dl_url, text)
                    if file_text:
                        attachment_texts.append(f"[附件: {text}]\n{file_text}")
                    else:
                        attachment_texts.append(f"[附件: {text}] (提取失败)")
        except Exception as e:
            print(f"  [WARN] document content page failed: {e}")

    # Step 3: 如果有htwj_recordid，下载公文正文文件
    if htwj_recordid and not body_text:
        try:
            doc_dl_url = (
                f"{base_url}gwxxbviewhtml.do?theAction=downdoc"
                f"&htwj_recordid={htwj_recordid}"
                f"&htwjimage_recordid={htwj_recordid}"
            )
            doc_text = _download_and_extract(session, doc_dl_url, "公文正文.doc")
            if doc_text:
                body_text = doc_text
        except Exception as e:
            print(f"  [WARN] document downdoc failed: {e}")

    # 组合
    parts = []
    if body_text:
        parts.append(body_text)
    if attachment_texts:
        parts.append("\n---附件---\n" + "\n\n".join(attachment_texts))

    result = "\n\n".join(parts)
    return result[:8000] if result else ""


def _download_and_extract(session, url, filename):
    """下载文件并提取文本"""
    try:
        dl_resp = session.get(url, timeout=30, allow_redirects=True)
        if dl_resp.status_code != 200 or len(dl_resp.content) < 100:
            return ""

        content = dl_resp.content
        fb = content[:4]

        # 根据文件头判断格式
        if fb[:2] == b"PK":
            # DOCX
            return extract_file_text(content, "file.docx")[:3000]
        elif fb[:4] == b"\xd0\xcf\x11\xe0":
            # DOC (OLE2)
            return extract_file_text(content, "file.doc")[:3000]
        elif fb[:4] == b"%PDF":
            # PDF
            return extract_file_text(content, "file.pdf")[:3000]
        else:
            # 尝试用文件名推断
            return extract_file_text(content, filename)[:3000]
    except Exception as e:
        print(f"  [WARN] download failed {url[:60]}: {e}")
        return ""


def _extract_attachments(session, soup, base_url):
    """从通知页面提取附件文本"""
    attachment_texts = []
    attach_selectors = ["div.fjtr a", "div.download a", "div#tzggb.fjtr a"]
    attach_links = []
    for sel in attach_selectors:
        attach_links = soup.select(sel)
        if attach_links:
            break

    if not attach_links:
        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            text = a_tag.get_text(strip=True)
            if any(ext in text.lower() or ext in href.lower()
                   for ext in [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"]):
                attach_links.append(a_tag)

    for a_tag in attach_links[:5]:
        href = a_tag.get("href", "")
        filename = a_tag.get_text(strip=True)
        if not href or not filename:
            continue

        download_url = urljoin(base_url, href)

        ext = ""
        for e in [".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"]:
            if e in filename.lower() or e in download_url.lower():
                ext = e
                break

        if not ext:
            continue

        try:
            dl_resp = session.get(download_url, timeout=30, allow_redirects=True)
            if dl_resp.status_code != 200 or len(dl_resp.content) < 100:
                attachment_texts.append(f"[附件: {filename}] (下载失败)")
                continue

            file_text = extract_file_text(dl_resp.content, filename)
            if len(file_text) > 3000:
                file_text = file_text[:3000] + "...[截断]"

            if file_text and not file_text.startswith("["):
                attachment_texts.append(f"[附件: {filename}]\n{file_text}")
            elif file_text:
                attachment_texts.append(f"[附件: {filename}] {file_text}")
            else:
                attachment_texts.append(f"[附件: {filename}] (无文本内容)")

        except Exception as e:
            attachment_texts.append(f"[附件: {filename}] (提取失败: {e})")

    return attachment_texts


RECENT_DAYS = 45


def parse_item_date(item):
    """把条目的日期字段解析成 datetime，解析失败返回 None"""
    d = (extract_date(item) or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(d[:19], fmt)
        except Exception:
            continue
    return None


def filter_recent(items, days=RECENT_DAYS):
    """只保留最近 days 天内的条目；日期解析失败的保守保留"""
    cutoff = datetime.now() - timedelta(days=days)
    out = []
    for item in items:
        dt = parse_item_date(item)
        if dt is None or dt >= cutoff:
            out.append(item)
    return out


def item_key(item):
    return f"{extract_title(item)}|{extract_date(item)}"


def fetch_db_keys():
    """读取库内全部 title|date 去重键（用于避免重复入库）"""
    keys = set()
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return keys
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }
    for table in ("notices", "documents"):
        offset = 0
        while True:
            try:
                resp = requests.get(
                    f"{SUPABASE_URL}/rest/v1/{table}?select=title,date&limit=1000&offset={offset}",
                    headers=headers, timeout=60,
                )
                if resp.status_code != 200:
                    print(f"[WARN] 读取库内{table}去重键失败: {resp.status_code}")
                    break
                batch = resp.json()
                for r in batch:
                    keys.add(f"{r.get('title', '')}|{r.get('date', '')}")
                if len(batch) < 1000:
                    break
                offset += 1000
            except Exception as e:
                print(f"[WARN] 读取库内{table}去重键异常: {e}")
                break
    return keys


def post_rows(table, rows, headers, batch_size=100):
    """分批 upsert，失败重试，返回是否全部成功"""
    total = len(rows)
    ok = True
    batches = (total + batch_size - 1) // batch_size
    for i in range(0, total, batch_size):
        batch = rows[i:i + batch_size]
        success = False
        for attempt in range(3):
            try:
                resp = requests.post(
                    f"{SUPABASE_URL}/rest/v1/{table}",
                    headers=headers, json=batch, timeout=60,
                )
                if resp.status_code in (200, 201):
                    success = True
                    break
                print(f"[WARN] {table} 第{i // batch_size + 1}批 返回 {resp.status_code}: {resp.text[:100]}")
            except Exception as e:
                print(f"[WARN] {table} 第{i // batch_size + 1}批 异常(第{attempt + 1}次): {e}")
            time.sleep(2 * (attempt + 1))
        if not success:
            ok = False
    print(f"[{'OK' if ok else 'ERROR'}] {table} 写入 {total} 条，分 {max(1, batches)} 批")
    return ok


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
    pieces = _split_markdown(content)
    if not pieces:
        print("[WARN] 企业微信内容为空，跳过")
        return False
    total = len(pieces)
    if total > 1:
        pieces = [f"({i + 1}/{total}){chr(10)}{p}" for i, p in enumerate(pieces)]
    ok = True
    for i, piece in enumerate(pieces):
        if not _wechat_send(piece):
            # 单段失败重试一次
            time.sleep(2)
            if not _wechat_send(piece):
                ok = False
        time.sleep(1)
    if ok:
        print(f"[OK] 企业微信推送成功（{total} 段）")
    else:
        print(f"[ERROR] 企业微信推送部分失败（共{total}段）")
    return ok


def send_email(subject, html_content):
    """发送邮件"""
    if os.environ.get("SKIP_EMAIL") == "1":
        print("[INFO] SKIP_EMAIL=1，跳过邮件（改由本机脚本发送）")
        return True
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

    candidates = [
        ("smtp-ssl-465", "ssl", SMTP_SERVER, 465),
        ("smtp-tls-587", "tls", SMTP_SERVER, 587),
        ("smtp-ssl-587", "ssl", SMTP_SERVER, 587),
    ]
    last_err = None
    for name, mode, host, port in candidates:
        try:
            if mode == "ssl":
                server = smtplib.SMTP_SSL(host, port, timeout=30)
            else:
                server = smtplib.SMTP(host, port, timeout=30)
                server.ehlo()
                server.starttls()
                server.ehlo()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.sendmail(EMAIL_FROM, recipients, msg.as_string())
            server.quit()
            print(f"[OK] 邮件发送成功({name}) -> {', '.join(recipients)}")
            return True
        except Exception as e:
            last_err = e
            print(f"[WARN] 邮件通道 {name} 失败: {e}")
    print(f"[ERROR] 邮件发送失败（全部通道）: {last_err}")
    return False


def save_to_supabase(session, notices, documents):
    """将新通知/公文写入Supabase数据库（含正文）"""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return False

    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",  # upsert模式
    }

    ok = True

    # 写入通知（含正文）
    if notices:
        rows = []
        for item in notices:
            url = extract_url(item)
            content = fetch_content(session, url) if url else ""
            rows.append({
                "id": extract_id(item),
                "title": extract_title(item),
                "date": extract_date(item),
                "url": url,
                "category": "notice",
                "content": content,
            })
            title = extract_title(item)
            has_content = "Y" if content else "N"
            print(f"  notice [{has_content}] {title[:30]}")
        if not post_rows("notices", rows, headers):
            print("[ERROR] 通知写入未全部成功")
            ok = False

    # 写入公文（含正文）
    if documents:
        rows = []
        for item in documents:
            url = extract_url(item)
            content = fetch_content(session, url) if url else ""
            rows.append({
                "id": extract_id(item),
                "title": extract_title(item),
                "date": extract_date(item),
                "url": url,
                "category": "document",
                "content": content,
            })
            title = extract_title(item)
            has_content = "Y" if content else "N"
            print(f"  document [{has_content}] {title[:30]}")
        if not post_rows("documents", rows, headers):
            print("[ERROR] 公文写入未全部成功")
            ok = False

    return ok


# DeepSeek配置
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_MODEL = "deepseek-v4-flash"

# 用户身份（注入DeepSeek prompt）
USER_PROFILE = "南昌交通学院教师，入校5年，职称讲师，部门文法学院-大学英语教研室，教授科目英语-体育英语"


def backfill_content(session):
    """补抓Supabase中content为空或缺少附件的旧记录"""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return

    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }
    update_headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }

    for table in ["notices", "documents"]:
        try:
            # 查询content为空 或 content中无附件标记的记录（需要补抓附件）
            resp = requests.get(
                f"{SUPABASE_URL}/rest/v1/{table}?select=id,url,content&limit=50",
                headers=headers,
                timeout=30,
            )
            if resp.status_code != 200:
                print(f"[WARN] 查询{table}失败: {resp.status_code}")
                continue

            all_items = resp.json()
            # 筛选需要补抓的：content为空 / 没有附件内容 / 附件提取失败
            need_backfill = []
            for item in all_items:
                content = item.get("content", "") or ""
                url = item.get("url", "")
                if not url:
                    continue
                if "cas.ncjti.edu.cn:81" in url:
                    # 旧OA链接公网不可达，跳过补抓
                    continue
                # content为空
                if not content:
                    need_backfill.append(("empty", item))
                elif "提取失败" in content or "下载失败" in content:
                    # 附件或正文提取失败，需要重试
                    need_backfill.append(("extract_fail", item))
                elif "附件" not in content and "---附件---" not in content:
                    # 有正文但没附件，可能需要重新抓取
                    need_backfill.append(("no_attach", item))

            if not need_backfill:
                print(f"[INFO] {table}: 无需补抓")
                continue

            empty_count = sum(1 for t, _ in need_backfill if t == "empty")
            no_attach_count = sum(1 for t, _ in need_backfill if t == "no_attach")
            fail_count = sum(1 for t, _ in need_backfill if t == "extract_fail")
            print(f"[INFO] {table}: {empty_count}条空正文, {no_attach_count}条缺附件, {fail_count}条提取失败, 开始补抓...")

            for reason, item in need_backfill:
                item_id = item["id"]
                url = item.get("url", "")

                content = fetch_content(session, url)
                if content:
                    patch_resp = requests.patch(
                        f"{SUPABASE_URL}/rest/v1/{table}?id=eq.{item_id}",
                        headers=update_headers,
                        json={"content": content},
                        timeout=30,
                    )
                    status = "OK" if patch_resp.status_code in (200, 204) else f"ERR({patch_resp.status_code})"
                    # 判断是否有成功附件（排除提取失败/下载失败的）
                    has_real_attach = ("附件" in content and "提取失败" not in content and "下载失败" not in content)
                    has_attach = "A" if has_real_attach else "-"
                    print(f"  backfill {item_id[:12]}... [{status}{has_attach}] {content[:50]}...")
                else:
                    print(f"  backfill {item_id[:12]}... [SKIP] no content")

        except Exception as e:
            print(f"[ERROR] {table}补抓异常: {e}")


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
    db_keys = fetch_db_keys()
    recent_notices = filter_recent(all_notices)
    recent_documents = filter_recent(all_documents)
    new_notices = [n for n in filter_new(recent_notices, "notices", history)
                   if item_key(n) not in db_keys]
    new_documents = [d for d in filter_new(recent_documents, "documents", history)
                     if item_key(d) not in db_keys]
    print(f"[INFO] 窗口内通知: {len(recent_notices)} / 公文: {len(recent_documents)}；库内去重键: {len(db_keys)}")

    print(f"[INFO] 新通知: {len(new_notices)} 条, 新公文: {len(new_documents)} 条")

    # 如果没有新内容，不发邮件（首次运行除外）
    is_first_run = not history.get("notices") and not history.get("documents")

    if not new_notices and not new_documents:
        if is_first_run:
            new_notices = [n for n in filter_recent(all_notices) if item_key(n) not in db_keys]
            new_documents = [d for d in filter_recent(all_documents) if item_key(d) not in db_keys]
            print("[INFO] 首次运行，推送窗口内所有条目")
        else:
            now_str = datetime.now().strftime("%m-%d %H:%M")
            _wechat_send(f"## OA通知检查 ({now_str})\n> 暂无新通知/公文，程序运行正常 ✅")
            print("[INFO] 无新通知/公文，已推送状态消息，检查补抓...")
            backfill_content(session)
            print("[DONE] 完成")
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
        supabase_ok = save_to_supabase(session, new_notices, new_documents)
        if supabase_ok:
            print("[OK] 通知已写入Supabase数据库")
        else:
            print("[WARN] Supabase写入未全部成功，保留history不更新，下次运行自动重试")
            return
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

    # 8. 补抓旧记录正文（content为空的记录）
    backfill_content(session)

    # 9. 8:00推送每日汇总（最近10条 + 24h/72h/一周 DeepSeek摘要）
    current_hour = datetime.now().hour
    if current_hour < 10:  # UTC 0:00-9:59 对应北京时间 8:00-17:59，覆盖8点那轮
        send_daily_summary()

    print("[DONE] 完成")


def send_daily_summary():
    """8:00推送：最近10条通知/公文 + 24h/72h/一周 DeepSeek摘要"""
    if not WECHAT_WEBHOOK:
        print("[WARN] 未配置企业微信Webhook，跳过每日汇总")
        return
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        print("[WARN] 未配置Supabase，跳过每日汇总")
        return

    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }

    # 从Supabase读取最近数据
    try:
        notices_resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/notices?select=id,title,date,url,content&order=created_at.desc&limit=20",
            headers=headers, timeout=30
        )
        docs_resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/documents?select=id,title,date,url,content&order=created_at.desc&limit=20",
            headers=headers, timeout=30
        )
        all_notices = notices_resp.json() if notices_resp.status_code == 200 else []
        all_docs = docs_resp.json() if docs_resp.status_code == 200 else []
    except Exception as e:
        print(f"[ERROR] 读取Supabase数据失败: {e}")
        return

    # --- 第1条：最近10条通知+公文列表 ---
    combined = []
    for n in all_notices:
        combined.append({"type": "通知", "title": n.get("title", ""), "date": n.get("date", ""), "url": n.get("url", "")})
    for d in all_docs:
        combined.append({"type": "公文", "title": d.get("title", ""), "date": d.get("date", ""), "url": d.get("url", "")})
    combined.sort(key=lambda x: x.get("date", ""), reverse=True)
    top10 = combined[:10]

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    list_lines = [f"## 南昌交通学院 OA 通知日报\n> {now_str}\n"]
    for i, item in enumerate(top10, 1):
        date_str = f"（{item['date']}）" if item.get("date") else ""
        list_lines.append(f"{i}. [{item['type']}] {item['title']} {date_str}")
    if not top10:
        list_lines.append("> 暂无数据")

    _wechat_send("\n".join(list_lines))
    print("[OK] 日报列表已推送")

    # --- 第2-4条：DeepSeek摘要 ---
    if not DEEPSEEK_API_KEY:
        print("[WARN] 未配置DEEPSEEK_API_KEY，跳过AI摘要")
        return

    # 合并所有数据供筛选
    all_items = []
    for n in all_notices:
        all_items.append({"type": "通知", **n})
    for d in all_docs:
        all_items.append({"type": "公文", **d})

    for hours, label in [(24, "24小时"), (72, "72小时"), (168, "一周")]:
        _send_ai_summary(all_items, hours, label)


def _send_ai_summary(all_items, hours, label):
    """调DeepSeek生成要闻摘要并推送企业微信"""
    from datetime import timedelta

    cutoff = datetime.now() - timedelta(hours=hours)
    filtered = []
    for item in all_items:
        date_str = item.get("date", "")
        if not date_str:
            continue
        try:
            item_date = datetime.strptime(date_str.replace("/", "-"), "%Y-%m-%d")
        except ValueError:
            continue
        if item_date >= cutoff:
            filtered.append(item)

    if not filtered:
        _wechat_send(f"## {label}要闻\n> 暂无新通知/公文")
        print(f"[OK] {label}要闻：无数据，已推送")
        return

    # 拼接内容（单条截断800字）
    context_parts = []
    for item in filtered:
        part = f"[{item.get('type', '')}] {item.get('title', '')} ({item.get('date', '')})"
        content = item.get("content", "") or ""
        if content:
            content = content[:800] + ("...(已截断)" if len(content) > 800 else "")
            part += f"\n{content}"
        context_parts.append(part)

    context_text = "\n\n---\n\n".join(context_parts)

    system_prompt = f"""你是南昌交通学院OA通知分析助手。

用户身份：{USER_PROFILE}

以下是过去{label}内的所有通知和公文，请完成以下分析：

1. **要闻速览**：按重要程度列出关键通知/公文（每条用一句话概括）
2. **重点工作判断**：学校近期在推进哪些重点工作？有哪些趋势？
3. **注意事项**：有哪些截止日期、需要提交的材料、会议安排等需要特别关注？
4. **行动建议**：作为文法学院大学英语教研室的讲师，我应该做哪些准备或回应？特别关注与体育英语教学、教研室工作、讲师职称相关的内容。

数据如下：

{context_text}

请用结构化的中文回答，适当使用列表和加粗。**字数控制在400字以内，言简意赅，只给结论和关键信息。**如需详细了解，请前往网页端追问。"""

    try:
        resp = requests.post(
            f"{DEEPSEEK_BASE_URL}/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}"
            },
            json={
                "model": DEEPSEEK_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"请分析过去{label}的学校要闻"}
                ],
                "temperature": 0.7,
                "max_tokens": 800
            },
            timeout=60
        )
        data = resp.json()
        reply = data["choices"][0]["message"]["content"]
    except Exception as e:
        print(f"[ERROR] DeepSeek {label}摘要失败: {e}")
        _wechat_send(f"## {label}要闻分析\n> AI分析失败，请稍后重试")
        return

    # 推送摘要
    summary_text = f"## {label}要闻分析\n> {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n{reply}"
    _wechat_send(summary_text)
    print(f"[OK] {label}要闻摘要已推送 ({len(filtered)}条数据)")


def _wechat_send(content):
    """发送企业微信markdown消息，返回是否成功"""
    if not WECHAT_WEBHOOK:
        return False
    try:
        resp = requests.post(
            WECHAT_WEBHOOK,
            json={"msgtype": "markdown", "markdown": {"content": content}},
            timeout=30
        )
        data = resp.json()
        if data.get("errcode") != 0:
            print(f"[ERROR] 企业微信推送失败: {data.get('errmsg', '')}")
            return False
        return True
    except Exception as e:
        print(f"[ERROR] 企业微信推送异常: {e}")
        return False


def _split_markdown(text, max_bytes=3500):
    """按 UTF-8 字节数把 markdown 切成多段，优先在换行处切"""
    NL = chr(10)
    lines = text.split(NL)
    chunks, cur, size = [], [], 0
    for line in lines:
        b = len((line + NL).encode("utf-8"))
        if size + b > max_bytes and cur:
            chunks.append(NL.join(cur))
            cur, size = [], 0
        cur.append(line)
        size += b
    if cur:
        chunks.append(NL.join(cur))
    out = []
    for c in chunks:
        if len(c.encode("utf-8")) <= max_bytes:
            out.append(c)
            continue
        s = ""
        for ch in c:
            if len((s + ch).encode("utf-8")) > max_bytes:
                out.append(s)
                s = ch
            else:
                s += ch
        if s:
            out.append(s)
    return [c for c in out if c.strip()]

if __name__ == "__main__":
    main()
