# -*- coding: utf-8 -*-
"""一次性探测：新 OA 正文/详情是否公网可取（跑一次即删）"""
import json
import re
import sys

import requests

import main

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")


def show(tag, obj, n=1200):
    print("=== %s ===" % tag)
    if isinstance(obj, str):
        print(obj[:n])
    else:
        print(json.dumps(obj, ensure_ascii=False)[:n])


s = requests.Session()
s.headers.update({"User-Agent": UA})

if not main.cas_login(s):
    print("[FATAL] CAS 登录失败")
    sys.exit(1)

try:
    s.get(main.PORTAL_URL, timeout=30)
except Exception as e:
    print("[WARN] portal:", e)

notices = main.fetch_notices(s)
docs = main.fetch_documents(s)
print("notices:", len(notices), "docs:", len(docs))

if notices:
    print("notice keys:", list(notices[0].keys()))
    show("notice item0", notices[0])
    u = main.extract_url(notices[0])
    print("notice url:", u)
    try:
        r = s.get(u, timeout=25, allow_redirects=True)
        print("notice detail:", r.status_code, "final:", r.url[:120], "len:", len(r.text))
        txt = re.sub(r"<script.*?</script>", " ", r.text, flags=re.S)
        txt = re.sub(r"<[^>]+>", " ", txt)
        txt = re.sub(r"\s+", " ", txt)
        print("notice text:", txt[:200])
    except Exception as e:
        print("notice detail ERR:", repr(e)[:200])

if docs:
    print("doc keys:", list(docs[0].keys()))
    show("doc item0", docs[0], 800)
    u = main.extract_url(docs[0])
    print("doc url:", u)
    try:
        r = s.get(u, timeout=25, allow_redirects=True)
        print("doc detail:", r.status_code, "final:", r.url[:120], "len:", len(r.text))
    except Exception as e:
        print("doc detail ERR:", repr(e)[:200])

print("=== 登录后门户 ===")
r = s.get("https://my.ncjti.edu.cn/", timeout=30, allow_redirects=True)
print("portal:", r.status_code, r.url[:110], "len:", len(r.text))
apis = sorted(set(re.findall(r"/api/[A-Za-z0-9_/\-]+", r.text)))
print("portal apis:", apis[:30])
js = re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', r.text)
print("js assets:", js[:20])
for j in js[:8]:
    u = j if j.startswith("http") else "https://my.ncjti.edu.cn/" + j.lstrip("/")
    try:
        rr = s.get(u, timeout=25)
        hits = sorted(set(re.findall(r"/api/[A-Za-z0-9_/\-]+", rr.text)))
        if hits:
            print("JS", u[:90], "->", hits[:25])
    except Exception as e:
        print("JS ERR", u[:70], repr(e)[:80])

print("[PROBE DONE]")