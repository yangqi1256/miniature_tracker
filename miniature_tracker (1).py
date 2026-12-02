#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mini A Ture (miniature.com) 价格追踪 & 囤货推荐
================================================

它会做什么
  1. 抓取 miniature.com（Shopify 店铺）公开的商品数据，只看你关心的尺码（默认 3y/98cm）
  2. 每次运行把价格 / 库存记进本地 SQLite，慢慢攒出价格历史
  3. 按「折扣、历史最低价、品类心理价、是否补货」打分，给出 🔥强烈推荐 / 👍值得买
  4. 生成 HTML 报告（带图、带链接）+ CSV；可选推送到手机
     （ntfy / Telegram / Server酱→微信 / 任意 webhook）

常用命令
  python3 miniature_tracker.py                            # 全店扫描，3y/98cm，比利时站
  python3 miniature_tracker.py --sizes 3y/98cm,4y/104cm   # 顺便囤下一码
  python3 miniature_tracker.py --collections sale         # 只扫 Outlet（更快）
  python3 miniature_tracker.py --config config.json       # 用配置文件（推荐）
  python3 miniature_tracker.py --from-json a.json         # 用保存好的 JSON 离线测试

只依赖 Python 3.8+ 标准库，不用 pip 安装任何东西。
请保持礼貌：一天跑 1~3 次就足够了，脚本自带请求间隔。
"""
from __future__ import annotations

import argparse
import copy
import csv
import datetime as dt
import html
import itertools
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://miniature.com"
USER_AGENT = "Mozilla/5.0 (personal price tracker; Python urllib)"
PAGE_LIMIT = 250  # Shopify products.json 每页上限

# --------------------------------------------------------------------------
# 默认配置（可被 config.json / 命令行覆盖）
# --------------------------------------------------------------------------
DEFAULT_CONFIG = {
    # 市场/国家：影响价格和币种。比利时=BE，法国=FR，德国=DE，荷兰=NL ...
    "country": "BE",
    # 目标尺码，可以写多个（囤下一码时很有用）。也支持 "3y" 或 "98" 这种写法
    "sizes": ["3y/98cm"],
    # 帽子/手套常用 "2-4y"、"92-98cm" 这类区间尺码，是否也算命中
    "include_size_ranges": True,
    # 扫哪些系列："all" = 全店；也可以写 "sale", "jackets", "pants" ...
    "collections": ["all"],
    # 打折力度阈值（%）
    "min_discount_good": 30,   # ≥30% 算「值得买」
    "min_discount_great": 50,  # ≥50% 算「强烈推荐」
    # 品类心理价（欧元）：现价 ≤ 心理价 也算「值得买」，≤ 心理价×0.8 且有折扣算「强烈推荐」
    "target_prices": {
        "suit": 110,       # 连体衣 / 滑雪服 / 软壳连体
        "jacket": 75,      # 外套
        "pants": 55,       # 滑雪裤 / 外裤
        "fleece": 35,      # 抓绒
        "base": 18,        # T恤 / 卫衣 / 短裤 / 打底
        "swim": 20,        # 泳衣 / 防晒服
        "accessory": 15,   # 帽子 / 手套 / 围脖
        "other": 30,
    },
    # 关注清单：商品名或 handle 里包含这些关键词就一直盯着（不管有没有打折）
    "watchlist": ["matwisti", "matwilbo"],
    # 不想要的关键词（比如 "swim" 冬天不想看泳衣）
    "exclude_keywords": [],
    # 包邮门槛（欧元），用于凑单建议
    "free_shipping_threshold": 70,
    # 输出文件
    "db": "miniature_prices.db",
    "report_html": "miniature_report.html",
    "report_csv": "miniature_report.csv",
    # 请求间隔（秒）
    "request_delay_sec": 1.5,
    # 每日邮件日报（Gmail 需用「应用专用密码」，不是登录密码）
    "email": {
        "to": "",                  # 收件人，多个用逗号分隔
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,          # 465=SSL，587=STARTTLS
        "smtp_user": "",           # 发件邮箱
        "smtp_password": "",       # 建议放环境变量 MAT_SMTP_PASS，不要写进文件
        "send_daily": True,        # True=每次运行都发日报；False=只有新好价/变化才发
        "attach_report": True,     # 附上完整 HTML 报告和 CSV
    },
    # 推送（都留空 = 不推送）
    "notify": {
        "ntfy_topic": "",          # https://ntfy.sh 手机装 ntfy App 订阅同名 topic
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "serverchan_key": "",      # Server酱 SendKey，推送到微信
        "webhook_url": "",         # 任意接收 JSON 的地址
    },
}

# 品类识别（按顺序匹配标题 + product_type；末尾带 * 表示前缀匹配）
CATEGORY_RULES = [
    ("swim", ["swim*", "bathing", "uv suit", "uv-suit"]),
    ("accessory", ["hat", "beanie", "cap", "balaclava", "mitten", "glove", "scarf",
                   "neck warmer", "neckwarmer", "tube", "sock", "bag", "boot",
                   "accessor*", "headband", "earflap"]),
    ("suit", ["snowsuit", "coverall", "overall", "suit"]),
    ("jacket", ["jacket", "coat", "parka", "anorak", "vest"]),
    ("pants", ["pants", "trousers", "bib", "salopette"]),
    ("fleece", ["fleece"]),
    ("base", ["t-shirt", "tee", "sweatshirt", "hoodie", "shorts", "tights", "leggings",
              "top", "body", "underwear", "set", "dress", "skirt", "cardigan",
              "pullover", "wool", "shirt", "jumpsuit"]),
]
CATEGORY_ZH = {
    "suit": "连体衣/滑雪服", "jacket": "外套", "pants": "外裤/滑雪裤", "fleece": "抓绒",
    "base": "T恤/卫衣/打底", "swim": "泳衣/防晒", "accessory": "配件", "other": "其他",
}
OUTERWEAR = {"suit", "jacket", "pants"}

SUMMER_RE = re.compile(r"\b(swim\w*|shorts?|t-shirts?|tees?|uv|sun\w*|sandals?|ss)\b", re.I)
ALLSEASON_RE = re.compile(r"\b(spring|transitional|rain\w*|softshell|all season|lightweight)\b", re.I)
WINTER_RE = re.compile(r"\b(snow\w*|winter|thermo\w*|wool|puffer|padded|down|mittens?|"
                       r"beanies?|balaclava|fleece lined)\b", re.I)


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(args) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if args.config:
        with open(args.config, "r", encoding="utf-8") as f:
            cfg = deep_merge(cfg, json.load(f))
    if args.sizes:
        cfg["sizes"] = [s.strip() for s in args.sizes.split(",") if s.strip()]
    if args.collections:
        cfg["collections"] = [c.strip() for c in args.collections.split(",") if c.strip()]
    if args.country:
        cfg["country"] = args.country
    if args.db:
        cfg["db"] = args.db
    # 推送密钥也可以放在环境变量里（适合 GitHub Actions secrets，避免写进文件）
    env_map = {"MAT_NTFY_TOPIC": "ntfy_topic", "MAT_TELEGRAM_TOKEN": "telegram_bot_token",
               "MAT_TELEGRAM_CHAT": "telegram_chat_id", "MAT_SERVERCHAN_KEY": "serverchan_key",
               "MAT_WEBHOOK_URL": "webhook_url"}
    for env, key in env_map.items():
        if os.environ.get(env):
            cfg["notify"][key] = os.environ[env]
    email_env = {"MAT_EMAIL_TO": "to", "MAT_SMTP_USER": "smtp_user", "MAT_SMTP_PASS": "smtp_password",
                 "MAT_SMTP_HOST": "smtp_host", "MAT_SMTP_PORT": "smtp_port"}
    for env, key in email_env.items():
        if os.environ.get(env):
            cfg["email"][key] = int(os.environ[env]) if key == "smtp_port" else os.environ[env]
    if args.out_dir:
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for key in ("db", "report_html", "report_csv"):
            cfg[key] = str(out / Path(cfg[key]).name)
    return cfg


# --------------------------------------------------------------------------
# 抓取
# --------------------------------------------------------------------------
def fetch_json(url: str, retries: int = 4) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504):
                wait = 10 * (attempt + 1)
                print(f"  ! HTTP {e.code}，{wait}s 后重试 …", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"抓取失败：{url}（{last_err}）")


def fetch_collection(collection: str, country: str, delay: float):
    path = "/products.json" if collection == "all" else f"/collections/{collection}/products.json"
    page = 1
    while True:
        query = {"limit": PAGE_LIMIT, "page": page}
        if country:
            query["country"] = country
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(query)}"
        print(f"  · 抓取 {collection} 第 {page} 页")
        products = fetch_json(url).get("products", [])
        if not products:
            break
        yield from products
        if len(products) < PAGE_LIMIT:
            break
        page += 1
        time.sleep(delay)


def fetch_all(cfg: dict):
    """返回 (products, {product_id: set(collections)})"""
    seen, membership = {}, {}
    for coll in cfg["collections"]:
        for p in fetch_collection(coll, cfg.get("country"), cfg["request_delay_sec"]):
            seen[p["id"]] = p
            membership.setdefault(p["id"], set()).add(coll)
        time.sleep(cfg["request_delay_sec"])
    return list(seen.values()), membership


def load_from_files(paths):
    seen, membership = {}, {}
    for path in paths:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        prods = data.get("products", []) if isinstance(data, dict) else data
        for p in prods:
            seen[p["id"]] = p
            membership.setdefault(p["id"], set()).add(Path(path).stem)
    return list(seen.values()), membership


# --------------------------------------------------------------------------
# 解析：尺码 / 品类 / 季节
# --------------------------------------------------------------------------
def parse_size_spec(spec: str) -> dict:
    s = spec.lower().replace(" ", "")
    m_age = re.search(r"(\d+)y", s)
    m_cm = re.search(r"(\d{2,3})cm", s) or re.fullmatch(r"(\d{2,3})", s)
    return {"raw": s, "label": spec,
            "age": int(m_age.group(1)) if m_age else None,
            "cm": int(m_cm.group(1)) if m_cm else None}


def size_matches(value: str, spec: dict, allow_ranges: bool = True) -> bool:
    v = (value or "").lower().replace(" ", "")
    if not v:
        return False
    if v == spec["raw"]:
        return True
    m = re.fullmatch(r"(\d+)y/(\d{2,3})cm", v)            # 3y/98cm
    if m:
        if spec["cm"] is not None:
            return int(m.group(2)) == spec["cm"]
        return spec["age"] is not None and int(m.group(1)) == spec["age"]
    m = re.fullmatch(r"(\d{2,3})(?:cm)?", v)               # 98 / 98cm
    if m:
        return spec["cm"] is not None and int(m.group(1)) == spec["cm"]
    m = re.fullmatch(r"(\d+)y", v)                         # 3y
    if m:
        return spec["age"] is not None and int(m.group(1)) == spec["age"]
    if not allow_ranges:
        return False
    m = re.match(r"(\d+)-(\d+)y", v)                       # 2-4y / 2-4y/92-104cm
    if m and spec["age"] is not None:
        return int(m.group(1)) <= spec["age"] <= int(m.group(2))
    m = re.fullmatch(r"(\d{2,3})[-/](\d{2,3})(?:cm)?", v)  # 92-98cm / 98/104
    if m and spec["cm"] is not None:
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        return lo <= spec["cm"] <= hi
    return False


def _kw_pattern(kw: str) -> str:
    if kw.endswith("*"):
        return r"\b" + re.escape(kw[:-1])
    return r"\b" + re.escape(kw) + r"s?\b"


_CATEGORY_PATTERNS = [(cat, [re.compile(_kw_pattern(k), re.I) for k in kws])
                      for cat, kws in CATEGORY_RULES]


def categorize(title: str, product_type: str) -> str:
    text = f"{title} {product_type}".lower()
    for cat, patterns in _CATEGORY_PATTERNS:
        if any(p.search(text) for p in patterns):
            return cat
    return "other"


def season_of(title: str, category: str) -> str:
    if category == "swim" or SUMMER_RE.search(title):
        return "summer"
    if ALLSEASON_RE.search(title):
        return "all"
    if WINTER_RE.search(title):
        return "winter"
    return "all"


def is_off_season(season: str, month: int) -> bool:
    if season == "summer":
        return month in (10, 11, 12, 1, 2, 3)
    if season == "winter":
        return month in (4, 5, 6, 7, 8, 9)
    return False


def option_index(product: dict, keywords) -> int | None:
    for i, opt in enumerate(product.get("options") or []):
        name = (opt.get("name") or "").lower() if isinstance(opt, dict) else str(opt).lower()
        if any(k in name for k in keywords):
            return i + 1
    return None


def to_float(x):
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def image_url(product: dict, variant: dict) -> str:
    src = ((variant.get("featured_image") or {}).get("src")
           or ((product.get("images") or [{}])[0]).get("src") or "")
    if src and "cdn.shopify.com" in src:
        src += ("&" if "?" in src else "?") + "width=500"
    return src


def extract_rows(products, membership, specs, cfg) -> list[dict]:
    rows = []
    excl = [k.lower() for k in cfg.get("exclude_keywords", [])]
    allow_ranges = cfg.get("include_size_ranges", True)
    for p in products:
        title = p.get("title", "")
        if any(k in title.lower() or k in p.get("handle", "") for k in excl):
            continue
        size_idx = option_index(p, ("size", "størrelse", "str", "taille", "größe"))
        color_idx = option_index(p, ("color", "colour", "farve", "couleur", "farbe"))
        category = categorize(title, p.get("product_type", ""))
        season = season_of(title, category)
        variants = p.get("variants") or []

        # 同颜色下有多少尺码还有货（断码判断用）
        color_stock = {}
        for v in variants:
            c = v.get(f"option{color_idx}") if color_idx else ""
            tot, av = color_stock.get(c, (0, 0))
            color_stock[c] = (tot + 1, av + (1 if v.get("available") else 0))

        for v in variants:
            if size_idx:
                size_values = [v.get(f"option{size_idx}")]
            else:
                size_values = [v.get("option1"), v.get("option2"), v.get("option3")]
            matched = None
            for spec in specs:
                if any(size_matches(sv, spec, allow_ranges) for sv in size_values if sv):
                    matched = spec
                    break
            if not matched:
                continue
            color = v.get(f"option{color_idx}") if color_idx else (v.get("option2") or "")
            tot, av = color_stock.get(color if color_idx else "", (0, 0))
            price = to_float(v.get("price"))
            if price is None:
                continue
            rows.append({
                "variant_id": v["id"],
                "product_id": p["id"],
                "handle": p.get("handle", ""),
                "title": title,
                "product_type": p.get("product_type", ""),
                "category": category,
                "season": season,
                "size": next((sv for sv in size_values if sv), ""),
                "size_label": matched["label"],
                "color": color or "",
                "price": price,
                "compare_at": to_float(v.get("compare_at_price")),
                "available": bool(v.get("available")),
                "sizes_total_in_color": tot,
                "sizes_avail_in_color": av,
                "image": image_url(p, v),
                "url": f"{BASE_URL}/products/{p.get('handle', '')}?variant={v['id']}",
                "collections": sorted(membership.get(p["id"], [])),
                "tags": p.get("tags") or [],
            })
    return rows


# --------------------------------------------------------------------------
# 数据库
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    sizes TEXT,
    n_rows INTEGER
);
CREATE TABLE IF NOT EXISTS variants (
    variant_id INTEGER PRIMARY KEY,
    product_id INTEGER, handle TEXT, title TEXT, category TEXT,
    size TEXT, color TEXT, url TEXT, image TEXT,
    first_seen TEXT, last_seen TEXT
);
CREATE TABLE IF NOT EXISTS observations (
    run_id INTEGER, variant_id INTEGER,
    price REAL, compare_at REAL, available INTEGER,
    PRIMARY KEY (run_id, variant_id)
);
CREATE INDEX IF NOT EXISTS idx_obs_variant ON observations(variant_id);
"""


def open_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def load_history(conn) -> dict:
    """variant_id -> {min, max, max_compare, count, last_price, last_available, first_seen}"""
    hist = {}
    for vid, mn, mx, mc, cnt in conn.execute(
            "SELECT variant_id, MIN(price), MAX(price), MAX(compare_at), COUNT(*) "
            "FROM observations GROUP BY variant_id"):
        hist[vid] = {"min": mn, "max": mx, "max_compare": mc, "count": cnt}
    for vid, price, avail in conn.execute(
            "SELECT o.variant_id, o.price, o.available FROM observations o "
            "JOIN (SELECT variant_id, MAX(run_id) r FROM observations GROUP BY variant_id) l "
            "ON o.variant_id = l.variant_id AND o.run_id = l.r"):
        hist.setdefault(vid, {}).update({"last_price": price, "last_available": bool(avail)})
    for vid, first_seen in conn.execute("SELECT variant_id, first_seen FROM variants"):
        hist.setdefault(vid, {})["first_seen"] = first_seen
    return hist


def save_run(conn, rows, cfg, ts) -> int:
    cur = conn.execute("INSERT INTO runs (ts, sizes, n_rows) VALUES (?, ?, ?)",
                       (ts, ",".join(cfg["sizes"]), len(rows)))
    run_id = cur.lastrowid
    for r in rows:
        conn.execute(
            "INSERT INTO variants (variant_id, product_id, handle, title, category, size, color, "
            "url, image, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(variant_id) DO UPDATE SET title=excluded.title, url=excluded.url, "
            "image=excluded.image, last_seen=excluded.last_seen",
            (r["variant_id"], r["product_id"], r["handle"], r["title"], r["category"],
             r["size"], r["color"], r["url"], r["image"], ts, ts))
        conn.execute("INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?)",
                     (run_id, r["variant_id"], r["price"], r["compare_at"], int(r["available"])))
    conn.commit()
    return run_id


# --------------------------------------------------------------------------
# 评估 & 推荐
# --------------------------------------------------------------------------
def evaluate(rows, hist, cfg, first_run: bool, month: int):
    good, great = cfg["min_discount_good"], cfg["min_discount_great"]
    targets = cfg["target_prices"]
    watch = [w.lower() for w in cfg.get("watchlist", [])]
    for r in rows:
        h = hist.get(r["variant_id"], {})
        price = r["price"]
        refs = [x for x in (r["compare_at"], h.get("max_compare"), h.get("max")) if x]
        ref = max(refs) if refs else None
        r["ref_price"] = ref if ref and ref > price + 0.005 else None
        r["discount"] = round((1 - price / ref) * 100) if r["ref_price"] else 0
        r["hist_min"] = min(h["min"], price) if h.get("min") is not None else None
        r["hist_count"] = h.get("count", 0)
        r["target_price"] = targets.get(r["category"], targets.get("other", 30))

        ev = []
        last_price, last_avail = h.get("last_price"), h.get("last_available")
        if not h.get("count"):
            if not first_run:
                ev.append("new")
        else:
            if last_price is not None and price < last_price - 0.005:
                ev.append("price_drop")
            if last_price is not None and price > last_price + 0.005:
                ev.append("price_up")
            if last_avail is False and r["available"]:
                ev.append("back_in_stock")
            if last_avail is True and not r["available"]:
                ev.append("sold_out")
            if h.get("min") is not None and price < h["min"] - 0.005:
                ev.append("new_low")
        r["events"] = ev
        r["prev_price"] = last_price

        low_stock = (r["available"] and r["sizes_total_in_color"] >= 3
                     and r["sizes_avail_in_color"] / r["sizes_total_in_color"] <= 0.3)
        r["low_stock"] = low_stock
        r["off_season"] = is_off_season(r["season"], month)
        r["watch"] = any(w in r["handle"].lower() or w in r["title"].lower() for w in watch)

        tier = None
        if r["available"]:
            d = r["discount"]
            if d >= great or (d >= good and ("new_low" in ev or price <= r["target_price"] * 0.8)):
                tier = "great"
            elif d >= good or price <= r["target_price"]:
                tier = "good"
        r["tier"] = tier

        score = r["discount"]
        score += 10 if "new_low" in ev else 0
        score += 8 if price <= r["target_price"] else 0
        score += 5 if "back_in_stock" in ev else 0
        score += 5 if "price_drop" in ev else 0
        score += 5 if r["category"] in OUTERWEAR else 0
        score += 3 if low_stock else 0
        r["score"] = score if r["available"] else -1
    return rows


TIER_RANK = {"great": 2, "good": 1, None: 0}


def group_cards(rows) -> list[dict]:
    """按商品聚合（一个商品一张卡片，列出目标尺码下有货的颜色）"""
    cards = {}
    for r in rows:
        c = cards.setdefault(r["product_id"], {
            "product_id": r["product_id"], "title": r["title"], "handle": r["handle"],
            "category": r["category"], "season": r["season"], "image": r["image"],
            "url": r["url"], "variants": [], "tier": None, "score": -1, "events": set(),
            "watch": r["watch"], "off_season": r["off_season"],
        })
        c["variants"].append(r)
        c["events"].update(r["events"])
        if r["available"] and (c["score"] < r["score"]):
            c["score"] = r["score"]
            c["image"], c["url"] = r["image"], r["url"]
        if TIER_RANK[r["tier"]] > TIER_RANK[c["tier"]]:
            c["tier"] = r["tier"]
    out = []
    for c in cards.values():
        avail = [v for v in c["variants"] if v["available"]]
        best = min(avail, key=lambda v: v["price"]) if avail else min(c["variants"], key=lambda v: v["price"])
        c["price"] = best["price"]
        c["ref_price"] = best["ref_price"]
        c["discount"] = best["discount"]
        c["hist_min"] = min((v["hist_min"] for v in c["variants"] if v["hist_min"] is not None), default=None)
        c["target_price"] = best["target_price"]
        c["available"] = bool(avail)
        c["low_stock"] = any(v["low_stock"] for v in avail)
        c["options"] = sorted({(v["size_label"], v["color"], v["available"]) for v in c["variants"]})
        out.append(c)
    out.sort(key=lambda c: (TIER_RANK[c["tier"]], c["score"]), reverse=True)
    return out


def shipping_combo(cards, threshold: float):
    """以评分最高的好价为主件，找「刚好够包邮、花钱最少」的搭配（最多再加 3 件）"""
    pool = [c for c in cards if c["tier"] and c["available"]][:15]
    if not pool:
        return [], 0.0
    anchor = pool[0]
    if anchor["price"] >= threshold:
        return [anchor], round(anchor["price"], 2)
    best, best_total = None, None
    for k in (1, 2, 3):
        for extra in itertools.combinations(pool[1:], k):
            total = anchor["price"] + sum(c["price"] for c in extra)
            if total >= threshold and (best_total is None or total < best_total - 1e-9):
                best, best_total = [anchor, *extra], total
    if best is None:  # 好价加起来也不够包邮
        return pool, round(sum(c["price"] for c in pool), 2)
    return best, round(best_total, 2)


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------
EVENT_ZH = {"new": "🆕新上架", "price_drop": "📉降价", "price_up": "📈涨价",
            "back_in_stock": "🔁补货", "sold_out": "❌售罄", "new_low": "⭐历史新低"}
SEASON_ZH = {"summer": "夏季款", "winter": "冬季款", "all": "四季"}


def eur(x) -> str:
    return "—" if x is None else f"€{x:,.2f}".replace(",", " ").replace(".", ",")


def badges(c) -> list[str]:
    b = [EVENT_ZH[e] for e in ("new_low", "price_drop", "back_in_stock", "new", "price_up", "sold_out")
         if e in c["events"]]
    if c["low_stock"]:
        b.append("⚠️断码中")
    if c["off_season"]:
        b.append("🧊反季囤")
    if c["price"] <= c["target_price"]:
        b.append("✅低于心理价")
    if c["watch"]:
        b.append("👀关注")
    return b


def render_html(cards, cfg, ts, combo, total_rows) -> str:
    def card_html(c):
        opts = []
        for size, color, avail in c["options"]:
            cls = "ok" if avail else "no"
            opts.append(f'<span class="opt {cls}">{html.escape(size)} · {html.escape(color or "—")}'
                        f'{"" if avail else " 缺货"}</span>')
        was = f'<span class="was">{eur(c["ref_price"])}</span>' if c["ref_price"] else ""
        disc = f'<span class="disc">-{c["discount"]}%</span>' if c["discount"] else ""
        hist = (f'历史最低 {eur(c["hist_min"])}' if c["hist_min"] is not None else "首次记录")
        bd = "".join(f'<span class="badge">{html.escape(x)}</span>' for x in badges(c))
        img = (f'<img loading="lazy" src="{html.escape(c["image"])}" alt="">'
               if c["image"] else '<div class="noimg"></div>')
        return (f'<a class="card" href="{html.escape(c["url"])}" target="_blank" rel="noopener">{img}'
                f'<div class="body"><div class="title">{html.escape(c["title"])}</div>'
                f'<div class="meta">{CATEGORY_ZH.get(c["category"], c["category"])} · '
                f'{SEASON_ZH[c["season"]]}</div>'
                f'<div class="prices"><span class="price">{eur(c["price"])}</span>{was}{disc}</div>'
                f'<div class="meta">{hist} · 心理价 {eur(c["target_price"])}</div>'
                f'<div>{bd}</div><div class="opts">{"".join(opts)}</div></div></a>')

    def section(title, items, note=""):
        if not items:
            return f'<h2>{title}</h2><p class="empty">暂时没有</p>'
        return (f'<h2>{title} <small>{len(items)} 件</small></h2>'
                + (f'<p class="note">{note}</p>' if note else "")
                + '<div class="grid">' + "".join(card_html(c) for c in items) + "</div>")

    great = [c for c in cards if c["tier"] == "great"]
    good = [c for c in cards if c["tier"] == "good"]
    watch = [c for c in cards if c["watch"] and not c["tier"]]
    changed = [c for c in cards if c["events"] - {"new"} and not c["tier"]]
    if combo[0]:
        combo_txt = " + ".join(html.escape(c["title"]) for c in combo[0])
        ok = combo[1] >= cfg["free_shipping_threshold"]
        combo_html = (f'<div class="combo">🛒 凑单建议：{combo_txt} = <b>{eur(combo[1])}</b> '
                      f'{"✅ 已达包邮" if ok else "（还差 " + eur(cfg["free_shipping_threshold"] - combo[1]) + " 包邮）"}</div>')
    else:
        combo_html = ""
    sizes = "、".join(cfg["sizes"])
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mini A Ture 囤货报告 {html.escape(ts[:10])}</title>
<style>
body{{font-family:-apple-system,"PingFang SC","Microsoft YaHei",Segoe UI,sans-serif;background:#f6f3ef;
color:#3b3330;margin:0;padding:24px;line-height:1.45}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:19px;margin:32px 0 12px}} h2 small{{color:#8a7f7a;font-weight:400}}
.sub,.note,.empty{{color:#7a6f6a;font-size:14px}}
.combo{{background:#fff;border-left:4px solid #2e6b4f;padding:12px 14px;border-radius:8px;margin:16px 0;font-size:14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:16px}}
.card{{background:#fff;border-radius:12px;overflow:hidden;text-decoration:none;color:inherit;
box-shadow:0 1px 3px rgba(0,0,0,.08);display:flex;flex-direction:column}}
.card:hover{{box-shadow:0 4px 14px rgba(0,0,0,.12)}}
.card img,.noimg{{width:100%;aspect-ratio:1/1;object-fit:cover;background:#eee}}
.body{{padding:10px 12px 14px}} .title{{font-weight:600;font-size:15px}}
.meta{{color:#8a7f7a;font-size:12px;margin-top:2px}}
.prices{{margin-top:6px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}}
.price{{font-size:20px;font-weight:700;color:#a3261e}} .was{{text-decoration:line-through;color:#9a9a9a;font-size:13px}}
.disc{{background:#a3261e;color:#fff;font-size:12px;padding:1px 6px;border-radius:5px}}
.badge{{display:inline-block;font-size:12px;padding:1px 6px;border-radius:5px;margin:6px 4px 0 0;background:#eef3ef;color:#2e6b4f}}
.opts{{margin-top:8px}} .opt{{display:inline-block;font-size:11px;padding:1px 5px;margin:2px 3px 0 0;border-radius:4px}}
.opt.ok{{background:#f1ede8}} .opt.no{{background:#f7f7f7;color:#aaa;text-decoration:line-through}}
footer{{margin-top:40px;color:#9a8f8a;font-size:12px}}
</style></head><body>
<h1>Mini A Ture 囤货报告</h1>
<div class="sub">{html.escape(ts)} · 尺码 {html.escape(sizes)} · 站点 {html.escape(cfg.get("country") or "默认")} ·
共追踪 {total_rows} 个目标尺码 SKU，{sum(1 for c in cards if c["available"])} 款有货</div>
{combo_html}
{section("🔥 强烈推荐", great, f"折扣 ≥ {cfg['min_discount_great']}%，或有折扣且低于心理价 8 折 / 创历史新低")}
{section("👍 值得买", good, f"折扣 ≥ {cfg['min_discount_good']}%，或低于品类心理价")}
{section("👀 关注清单（还没到好价）", watch)}
{section("📊 其他价格/库存变化", changed)}
<footer>价格以官网结算页为准；「历史最低」只统计本脚本运行以来的记录。数据来源：miniature.com 公开商品数据。</footer>
</body></html>"""


def write_csv(rows, path):
    cols = ["tier", "score", "title", "category", "season", "size", "color", "price", "ref_price",
            "discount", "hist_min", "target_price", "available", "low_stock", "events", "url"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in sorted(rows, key=lambda r: (TIER_RANK[r["tier"]], r["score"]), reverse=True):
            w.writerow([r["tier"] or "", r["score"], r["title"], r["category"], r["season"], r["size"],
                        r["color"], r["price"], r["ref_price"] or "", r["discount"],
                        r["hist_min"] if r["hist_min"] is not None else "", r["target_price"],
                        int(r["available"]), int(r["low_stock"]), "|".join(r["events"]), r["url"]])


def card_line(c) -> str:
    colors = sorted({col for _, col, a in c["options"] if a})
    was = f"（原价 {eur(c['ref_price'])}，-{c['discount']}%）" if c["ref_price"] else ""
    extra = " ".join(badges(c))
    return f"{c['title']} {eur(c['price'])}{was} {extra}\n   颜色: {', '.join(colors) or '—'}\n   {c['url']}"


def print_console(cards, combo, cfg):
    great = [c for c in cards if c["tier"] == "great"]
    good = [c for c in cards if c["tier"] == "good"]
    print(f"\n🔥 强烈推荐 {len(great)} 款 | 👍 值得买 {len(good)} 款")
    for label, items in (("🔥", great), ("👍", good[:10])):
        for c in items:
            print(f"{label} {card_line(c)}")
    if combo[0]:
        print(f"\n🛒 凑单（包邮 {eur(cfg['free_shipping_threshold'])}）："
              f"{' + '.join(c['title'] for c in combo[0])} = {eur(combo[1])}")


# --------------------------------------------------------------------------
# 推送
# --------------------------------------------------------------------------
def _post(url, data: bytes, headers: dict):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **headers})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status


def notify(cfg, title: str, lines: list[str], payload: list[dict]):
    n = cfg.get("notify") or {}
    body = "\n\n".join(lines)
    try:
        if n.get("ntfy_topic"):
            _post("https://ntfy.sh/", json.dumps({"topic": n["ntfy_topic"], "title": title,
                                                  "message": body[:3900]}).encode("utf-8"),
                  {"Content-Type": "application/json"})
            print("  ✓ 已推送 ntfy")
    except Exception as e:  # noqa: BLE001
        print(f"  ! ntfy 推送失败：{e}", file=sys.stderr)
    try:
        if n.get("telegram_bot_token") and n.get("telegram_chat_id"):
            _post(f"https://api.telegram.org/bot{n['telegram_bot_token']}/sendMessage",
                  json.dumps({"chat_id": n["telegram_chat_id"], "text": f"{title}\n\n{body}"[:4000],
                              "disable_web_page_preview": True}).encode("utf-8"),
                  {"Content-Type": "application/json"})
            print("  ✓ 已推送 Telegram")
    except Exception as e:  # noqa: BLE001
        print(f"  ! Telegram 推送失败：{e}", file=sys.stderr)
    try:
        if n.get("serverchan_key"):
            _post(f"https://sctapi.ftqq.com/{n['serverchan_key']}.send",
                  urllib.parse.urlencode({"title": title[:32], "desp": body.replace("\n", "\n\n")}).encode(),
                  {"Content-Type": "application/x-www-form-urlencoded"})
            print("  ✓ 已推送 Server酱（微信）")
    except Exception as e:  # noqa: BLE001
        print(f"  ! Server酱 推送失败：{e}", file=sys.stderr)
    try:
        if n.get("webhook_url"):
            _post(n["webhook_url"], json.dumps({"title": title, "text": body, "items": payload},
                                               ensure_ascii=False).encode("utf-8"),
                  {"Content-Type": "application/json"})
            print("  ✓ 已推送 webhook")
    except Exception as e:  # noqa: BLE001
        print(f"  ! webhook 推送失败：{e}", file=sys.stderr)


def render_email_html(cards, cfg, ts, combo, alerts) -> str:
    """邮件版：用表格排版（Gmail / Outlook / 手机邮箱都能正常显示）"""
    def row(c):
        img = (f'<img src="{html.escape(c["image"])}" width="88" height="88" '
               f'style="display:block;border-radius:8px;object-fit:cover" alt="">' if c["image"] else "")
        was = (f' <span style="color:#999;text-decoration:line-through;font-size:13px">{eur(c["ref_price"])}</span>'
               f' <span style="background:#a3261e;color:#fff;font-size:12px;padding:1px 5px;border-radius:4px">'
               f'-{c["discount"]}%</span>') if c["ref_price"] else ""
        colors = ", ".join(sorted({f"{s} {col}" for s, col, a in c["options"] if a})) or "目标尺码缺货"
        bd = " ".join(badges(c))
        return (f'<tr><td style="padding:10px 10px 10px 0;vertical-align:top;width:88px">'
                f'<a href="{html.escape(c["url"])}">{img}</a></td>'
                f'<td style="padding:10px 0;vertical-align:top;border-bottom:1px solid #eee">'
                f'<a href="{html.escape(c["url"])}" style="color:#3b3330;font-weight:600;text-decoration:none">'
                f'{html.escape(c["title"])}</a><br>'
                f'<span style="font-size:18px;font-weight:700;color:#a3261e">{eur(c["price"])}</span>{was}<br>'
                f'<span style="font-size:12px;color:#2e6b4f">{html.escape(bd)}</span><br>'
                f'<span style="font-size:12px;color:#8a7f7a">有货：{html.escape(colors)}</span></td></tr>')

    def block(title, items):
        if not items:
            return ""
        return (f'<h3 style="margin:22px 0 4px;font-size:16px">{title}（{len(items)}）</h3>'
                f'<table cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse">'
                + "".join(row(c) for c in items) + "</table>")

    great = [c for c in cards if c["tier"] == "great"]
    good = [c for c in cards if c["tier"] == "good"]
    watch = [c for c in cards if c["watch"] and not c["tier"]]
    alert_ids = {c["product_id"] for c in alerts}
    news = [c for c in cards if c["product_id"] in alert_ids]
    combo_html = ""
    if combo[0]:
        combo_html = (f'<p style="background:#f1f6f3;padding:10px;border-radius:8px;font-size:13px">🛒 凑单建议：'
                      + " + ".join(html.escape(c["title"]) for c in combo[0])
                      + f' = <b>{eur(combo[1])}</b>（满 {eur(cfg["free_shipping_threshold"])} 包邮）</p>')
    summary = (f"🔥 强烈推荐 {len(great)} 款 · 👍 值得买 {len(good)} 款 · 🔔 今日变化 {len(news)} 款"
               if cards else "今天没有抓到目标尺码的商品")
    return (f'<div style="font-family:-apple-system,PingFang SC,Microsoft YaHei,Arial,sans-serif;'
            f'max-width:640px;margin:0 auto;color:#3b3330">'
            f'<h2 style="margin:0">Mini A Ture 囤货日报</h2>'
            f'<p style="color:#8a7f7a;font-size:13px;margin:4px 0">{html.escape(ts)} · 尺码 '
            f'{html.escape("、".join(cfg["sizes"]))}</p><p style="font-size:14px">{summary}</p>'
            f'{combo_html}{block("🔔 今日新变化（降价 / 补货 / 新低 / 新上架）", news)}'
            f'{block("🔥 强烈推荐", great)}{block("👍 值得买", good[:15])}{block("👀 关注中，还没到好价", watch)}'
            f'<p style="color:#9a8f8a;font-size:12px;margin-top:24px">价格以官网结算页为准。'
            f'完整报告见附件 miniature_report.html。</p></div>')


def send_email(cfg, subject: str, html_body: str, attachments=()):
    import smtplib
    import ssl
    from email.message import EmailMessage
    e = cfg.get("email") or {}
    to = [x.strip() for x in str(e.get("to", "")).split(",") if x.strip()]
    if not (to and e.get("smtp_user") and e.get("smtp_password")):
        return False
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, e["smtp_user"], ", ".join(to)
    msg.set_content("请用支持 HTML 的邮箱查看本日报。")
    msg.add_alternative(html_body, subtype="html")
    for path in attachments:
        p = Path(path)
        if p.exists():
            sub = "html" if p.suffix == ".html" else "csv"
            msg.add_attachment(p.read_bytes(), maintype="text", subtype=sub, filename=p.name)
    port = int(e.get("smtp_port", 465))
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(e["smtp_host"], port, context=ctx, timeout=30) as s:
            s.login(e["smtp_user"], e["smtp_password"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(e["smtp_host"], port, timeout=30) as s:
            s.starttls(context=ctx)
            s.login(e["smtp_user"], e["smtp_password"])
            s.send_message(msg)
    return True


def build_alerts(cards, first_run: bool) -> list[dict]:
    """首轮：推送前 8 个推荐；之后：只推送有变化的好价 / 关注商品，避免刷屏"""
    if first_run:
        return [c for c in cards if c["tier"]][:8]
    hot = {"new", "price_drop", "back_in_stock", "new_low"}
    return [c for c in cards if c["available"] and c["events"] & hot and (c["tier"] or c["watch"])]


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Mini A Ture 价格追踪 & 囤货推荐")
    ap.add_argument("--config", help="配置文件 JSON 路径")
    ap.add_argument("--sizes", help="目标尺码，逗号分隔，如 3y/98cm,4y/104cm")
    ap.add_argument("--collections", help="系列，逗号分隔，如 all 或 sale,jackets")
    ap.add_argument("--country", help="国家代码，如 BE / FR / DE / NL")
    ap.add_argument("--db", help="SQLite 数据库路径")
    ap.add_argument("--out-dir", help="把数据库和报告都放到这个文件夹")
    ap.add_argument("--from-json", nargs="+", help="离线模式：读取保存好的 products.json 文件")
    ap.add_argument("--no-notify", action="store_true", help="本次不推送")
    ap.add_argument("--now", help="（测试用）指定当前时间 ISO 格式")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    cfg = load_config(args)
    now = dt.datetime.fromisoformat(args.now) if args.now else dt.datetime.now()
    ts = now.strftime("%Y-%m-%d %H:%M")
    specs = [parse_size_spec(s) for s in cfg["sizes"]]

    print(f"Mini A Ture 追踪 · {ts} · 尺码 {', '.join(cfg['sizes'])} · 站点 {cfg.get('country')}")
    if args.from_json:
        products, membership = load_from_files(args.from_json)
    else:
        products, membership = fetch_all(cfg)
    print(f"  共 {len(products)} 个商品")

    rows = extract_rows(products, membership, specs, cfg)
    print(f"  目标尺码 SKU：{len(rows)}（有货 {sum(r['available'] for r in rows)}）")

    conn = open_db(cfg["db"])
    first_run = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    hist = load_history(conn)
    evaluate(rows, hist, cfg, first_run, now.month)
    save_run(conn, rows, cfg, ts)
    conn.close()

    cards = group_cards(rows)
    combo = shipping_combo(cards, cfg["free_shipping_threshold"])
    Path(cfg["report_html"]).write_text(render_html(cards, cfg, ts, combo, len(rows)), encoding="utf-8")
    write_csv(rows, cfg["report_csv"])
    print_console(cards, combo, cfg)
    print(f"\n报告：{cfg['report_html']}  |  明细：{cfg['report_csv']}  |  数据库：{cfg['db']}")

    alerts = build_alerts(cards, first_run)
    if alerts and not args.no_notify:
        title = (f"Mini A Ture 今日好价 {len(alerts)} 款" if first_run
                 else f"Mini A Ture 有 {len(alerts)} 款降价/补货")
        payload = [{"title": c["title"], "price": c["price"], "ref_price": c["ref_price"],
                    "discount": c["discount"], "events": sorted(c["events"]), "url": c["url"]}
                   for c in alerts]
        notify(cfg, title, [card_line(c) for c in alerts], payload)

    e = cfg.get("email") or {}
    if e.get("to") and not args.no_notify and (e.get("send_daily", True) or alerts):
        n_great = sum(1 for c in cards if c["tier"] == "great")
        n_good = sum(1 for c in cards if c["tier"] == "good")
        subject = (f"Mini A Ture 囤货日报 {now:%m/%d}：🔥{n_great} 👍{n_good}"
                   + (f" · 🔔{len(alerts)} 款有变化" if alerts and not first_run else ""))
        body = render_email_html(cards, cfg, ts, combo, [] if first_run else alerts)
        files = (cfg["report_html"], cfg["report_csv"]) if e.get("attach_report", True) else ()
        try:
            if send_email(cfg, subject, body, files):
                print(f"  ✓ 日报邮件已发送到 {e['to']}")
            else:
                print("  ! 邮件没发：缺少 smtp_user / smtp_password", file=sys.stderr)
        except Exception as ex:  # noqa: BLE001
            print(f"  ! 邮件发送失败：{ex}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
