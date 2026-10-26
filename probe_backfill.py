# -*- coding: utf-8 -*-
"""一次性探测：源站 num/翻页 能否拉回 history.json 中缺失的 ID"""
import json
import requests
import main as m

def probes(session):
    hist = m.load_history()
    h_notices = set(hist.get("notices", []))
    h_docs = set(hist.get("documents", []))
    print(f"[HISTORY] notices={len(h_notices)} documents={len(h_docs)}")

    # 通知：尝试加大 num
    for num in [10, 50, 200, 500]:
        try:
            r = session.get(f"https://my.ncjti.edu.cn/api/info/getTeaTzggListMoreURL?num={num}", timeout=30)
            data = r.json()
            items = data.get("data", {}).get("list", [])
            ids = [m.extract_id(i) for i in items]
            cover = len(h_notices & set(ids))
            print(f"[NOTICE num={num}] items={len(items)} cover_hist={cover}")
        except Exception as e:
            print(f"[NOTICE num={num}] ERR {e}")

    # 公文：翻页
    for pn, ps in [(1,10),(1,50),(2,50),(3,50),(1,200)]:
        try:
            r = session.get(f"https://my.ncjti.edu.cn/api/info/getOADocumentList?pageNumber={pn}&pageSize={ps}", timeout=30)
            data = r.json()
            items = data.get("data", {}).get("list", {})
            items = items.get("items", []) if isinstance(items, dict) else items
            ids = [m.extract_id(i) for i in items]
            cover = len(h_docs & set(ids))
            print(f"[DOC pn={pn} ps={ps}] items={len(items)} cover_hist={cover}")
        except Exception as e:
            print(f"[DOC pn={pn} ps={ps}] ERR {e}")

    # 探测总体缺失数（假设拉全量）
    print(f"[MISSING] notices_missing_vs_db_unknown (需要接入DB后核算)")

if __name__ == "__main__":
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36"})
    if not m.cas_login(session):
        print("[FATAL] CAS login failed")
        raise SystemExit(1)
    try:
        session.get(m.PORTAL_URL, timeout=30)
    except Exception:
        pass
    probes(session)
