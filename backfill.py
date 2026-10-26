# -*- coding: utf-8 -*-
"""一次性补抓：源站全量列表 - 旧库现有 = 缺失 → 抓正文 → upsert 写回"""
import os
import requests
import main as m

SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")

def get_existing_ids(table):
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
    ids = []
    step = 1000
    for start in range(0, 20000, step):
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/{table}?select=id",
            headers=headers, timeout=30,
            params={"order": "id", "limit": step, "offset": start},
        )
        if r.status_code != 200:
            print(f"[WARN] 拉取{table}现有ID失败: {r.status_code} {r.text[:100]}")
            break
        rows = r.json()
        ids.extend(x["id"] for x in rows)
        if len(rows) < step:
            break
    print(f"[EXIST] {table}: {len(ids)} 条")
    return set(ids)

def fetch_all_notices(session, num=500):
    r = session.get(f"https://my.ncjti.edu.cn/api/info/getTeaTzggListMoreURL?num={num}", timeout=30)
    return r.json().get("data", {}).get("list", [])

def fetch_all_docs(session, page_size=200):
    items = []
    for pn in range(1, 6):
        r = session.get(f"https://my.ncjti.edu.cn/api/info/getOADocumentList?pageNumber={pn}&pageSize={page_size}", timeout=30)
        rows = r.json().get("data", {}).get("list", {})
        rows = rows.get("items", []) if isinstance(rows, dict) else rows
        if not rows:
            break
        items.extend(rows)
        if len(rows) < page_size:
            break
    return items

def upsert_rows(table, rows):
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }
    r = requests.post(f"{SUPABASE_URL}/rest/v1/{table}", headers=headers, json=rows, timeout=60)
    if r.status_code in (200, 201):
        print(f"[OK] {table} 写入 {len(rows)} 条")
    else:
        print(f"[ERROR] {table} 写入失败: {r.status_code} {r.text[:200]}")

def main():
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[FATAL] 缺少 SUPABASE 环境变量")
        return
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36"})
    if not m.cas_login(session):
        print("[FATAL] CAS login failed")
        return
    try:
        session.get(m.PORTAL_URL, timeout=30)
    except Exception:
        pass

    # 通知
    notes = fetch_all_notices(session)
    exist_n = get_existing_ids("notices")
    missing_n = [x for x in notes if m.extract_id(x) not in exist_n]
    print(f"[DIFF] notices: 源站{len(notes)} - 旧库{len(exist_n)} = 缺{len(missing_n)}")
    if missing_n:
        rows = []
        for item in missing_n:
            url = m.extract_url(item)
            content = m.fetch_content(session, url) if url else ""
            rows.append({"id": m.extract_id(item), "title": m.extract_title(item),
                         "date": m.extract_date(item), "url": url,
                         "category": "notice", "content": content})
        upsert_rows("notices", rows)

    # 公文
    docs = fetch_all_docs(session)
    exist_d = get_existing_ids("documents")
    missing_d = [x for x in docs if m.extract_id(x) not in exist_d]
    print(f"[DIFF] documents: 源站{len(docs)} - 旧库{len(exist_d)} = 缺{len(missing_d)}")
    if missing_d:
        rows = []
        for item in missing_d:
            url = m.extract_url(item)
            content = m.fetch_content(session, url) if url else ""
            rows.append({"id": m.extract_id(item), "title": m.extract_title(item),
                         "date": m.extract_date(item), "url": url,
                         "category": "document", "content": content})
        upsert_rows("documents", rows)

if __name__ == "__main__":
    main()
