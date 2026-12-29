"""Reboss Market: telefon ustalari uchun ehtiyot qism boti (Vercel serverless, Flask).

Displey_Uzz asosida. Ustalar uchun: usta narxi 1 donadan, chatda model qidirish va savat,
buyurtmalar tarixi, takroriy buyurtma, nasiya (qarz) hisobi.

Vercel > Settings > Environment Variables ga quyidagilarni qo'shing:
  BOT_TOKEN        - @BotFather dan olingan YANGI token (eskisini revoke qiling!)
  ADMIN_ID         - adminlarning Telegram ID raqamlari, vergul bilan: 111,222,333
                     (birinchisi asosiy admin: mijozlar "Adminga yozish" tugmasi bilan unga yozadi)
  WEBHOOK_SECRET   - istalgan uzun tasodifiy satr (faqat A-Z a-z 0-9 _ -)
  WEB_APP_URL      - (ixtiyoriy) market.html manzili
  CONTACT_ADMIN_ID - (ixtiyoriy) "Admin bilan bog'lanish" va mijoz savollari shu adminga boradi
  ADMIN_USERNAME   - (ixtiyoriy) admin @username. Berilmasa, adminlarning Telegram profilidan olinadi;
                     u ham bo'lmasa, mijoz savoli bot orqali adminlarga yetkaziladi (admin reply bilan javob beradi)
  UPSTASH_REDIS_REST_URL, UPSTASH_REDIS_REST_TOKEN - doimiy baza (Vercel Marketplace > Upstash)
  REDIS_PREFIX     - (ixtiyoriy) bazadagi kalitlar oldiga qo'shiladi, standart "us:".
                     Ekranchi bilan bitta Upstash bazasidan foydalansangiz ham ma'lumotlar aralashmaydi.

Webhookni ulash: https://<sayt>/api/index?ulash=1&key=<WEBHOOK_SECRET>
"""
from flask import Flask, request, jsonify
import telebot
from telebot.types import ReplyKeyboardMarkup, ReplyKeyboardRemove, KeyboardButton, WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton, MenuButtonDefault, MenuButtonWebApp
from html import escape
import json, os, io, csv, hmac, hashlib, time, logging, re, secrets, types, requests, base64

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("reboss_market")

PUBLIC_URL_DEFAULT = "https://reboss-market.vercel.app"
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = [int(x) for x in re.findall(r"-?\d+", os.environ.get("ADMIN_ID", "") or "") if int(x) != 0]
ADMIN_ID = ADMIN_IDS[0] if ADMIN_IDS else 0   # asosiy admin
# "Admin bilan bog'lanish" va mijoz savollari uchun admin (berilmasa, hamma adminlar)
CONTACT_ADMIN_ID = int(re.sub(r"[^0-9-]", "", os.environ.get("CONTACT_ADMIN_ID", "")) or 0)

def contact_admins():
    return [CONTACT_ADMIN_ID] if CONTACT_ADMIN_ID else ADMIN_IDS
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
WEB_APP_URL = os.environ.get("WEB_APP_URL", PUBLIC_URL_DEFAULT + "/market.html?v=rb_v1")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").lstrip("@").strip()
PAYMENT_TEXT = "💬 To'lovni admin siz bilan o'zi kelishadi. Savol bo'lsa, pastdagi tugma orqali yozing."

PUBLIC_URL = os.environ.get("PUBLIC_URL", PUBLIC_URL_DEFAULT).rstrip("/")

SHOP_NAME = "Reboss Market"
PRICE_MODE = "Usta"         # usta narxi: 1 donadan ham bir xil
MAX_QTY_PER_ITEM = 9999
ALLOWED_DELIVERY = {"BTS", "Taksi", "Olib ketish"}

# Vercel Marketplace Upstash integratsiyasi KV_REST_API_* nomlarini qo'shadi
REDIS_URL = (os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL") or "").rstrip("/")
REDIS_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN") or ""
REDIS_PREFIX = os.environ.get("REDIS_PREFIX", "us:")

# Boshlang'ich katalog: baza bo'sh bo'lsa yoki CATALOG_VERSION o'zgarsa yoziladi. Keyin narx va qoldiq admin paneldan boshqariladi.
# Manba: PRICE 21.10.2026; qoldig'i 0 bo'lganlar yo'q.
# ID lar 1001 dan boshlanadi, eski buyurtmalardagi ID lar (1-456) yangi mahsulotlarga tushib qolmasin.
CATALOG_VERSION = "2026-12-11"
# Faqat narxlar yangilanganda: qoldiq, yashirilgan mahsulotlar va nomlar bazada qoladi, dona narx SEED_CATALOG dan olinadi.
PRICE_VERSION = "2026-10-26b"
# Faqat yangi tovar qo'shilganda: seed'dagi, lekin bazada yo'q ID lar qo'shiladi, mavjud tovarlar (narx, qoldiq, rasm) o'zgarmaydi.
SEED_ADD_VERSION = "2026-12-29-xiaomi-service-pack"
# Bazadagi bor tovarning turi va narxini seed'dagidek qilish kerak bo'lganda: shu ID larning type va retail i seed'dan olinadi
# (qoldiq, rasm, nom va yashirilgani o'zgarmaydi). 3301-3307 korpuslar rangli bo'ldi (Korpus Black).
SEED_SYNC_VERSION = "2026-12-13-korpus-rang"
SEED_SYNC_IDS = ("3301", "3302", "3303", "3304", "3305", "3306", "3307")
# Bir martalik: 3301-3307 (Korpus Black) ga yuklangan rasmlar oq korpusniki, shu modelning White rangiga ko'chiriladi
IMG_MOVE_VERSION = "2026-12-13-korpus-oq-rasm"
IMG_MOVES = {"3301": "3316", "3302": "3365", "3303": "3361", "3304": "3357", "3305": "3355", "3306": "3341", "3307": "3344"}
def _load_seed():
    """Boshlang'ich katalog bitta faylda turadi: catalog.seed.json (do'kon sahifasi ham zaxira sifatida shuni o'qiydi)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "..", "catalog.seed.json"), os.path.join(os.getcwd(), "catalog.seed.json")):
        try:
            with open(path, encoding="utf-8") as f:
                return [{**p, "id": str(p["id"])} for p in json.load(f)]
        except FileNotFoundError:
            continue
        except Exception:
            log.exception("catalog.seed.json o'qilmadi: %s", path)
    log.error("catalog.seed.json topilmadi: katalog faqat bazadan olinadi")
    return []

SEED_CATALOG = _load_seed()


WARRANTY_TEXT = (
    "🛠 <b>O'rnatishdan oldin</b> qismni usta tekshiradi. Brak bo'lsa, <b>rasm yoki video</b> olib yuborasiz: "
    "yangisiga almashtiramiz yoki pulni qaytaramiz.\n"
    "🛡 <b>O'rnatilgandan keyin 1 oy kafolat faqat sensoriga</b> beriladi. Muammo bo'lsa, <b>video</b> bo'lishi shart, "
    "aks holda qaytarib olinmaydi."
)

# ===================== B USLUB: chek ko'rinishidagi xabarlar =====================
BRAND_HEAD = "⚡️ <b>REBOSS MARKET</b>\nUstalar uchun ehtiyot qismlar · usta narxi"
SEP = "<code>" + "-" * 30 + "</code>"
RW = 30   # chek kengligi (belgi)

def money(n):
    return f"{int(n or 0):,}".replace(",", " ")

def _short_model(it):
    name = str(it.get('n') or '').split(" / ")[0].strip()
    b = str(it.get('b') or '').strip()
    lbl = f"{b} {name}".strip() if b and not name.lower().startswith(b.lower()) else name
    return lbl if len(lbl) <= RW - 4 else lbl[:RW - 5] + "…"

def receipt(items, qty_key='aq', budget=None, show_total=True):
    """Buyurtma chek ko'rinishida (monospace, <pre> ichida). budget: matn uzunligi chegarasi (caption uchun)."""
    lines, t_qty, t_sum = [], 0, 0
    for it in items:
        q = int(it.get(qty_key, it.get('oq', 1)) or 0)
        t_qty += q; t_sum += q * int(it.get('p', 0) or 0)
    for i, it in enumerate(items, 1):
        q, p = int(it.get(qty_key, it.get('oq', 1)) or 0), int(it.get('p', 0) or 0)
        ty = str(it.get('ty') or '')[:11]
        row = f"{i}. {_short_model(it)}\n   {ty:<11}{q:>3} x{money(p):>9}"
        if q == 0:
            row = f"{i}. {_short_model(it)}\n   {ty:<11}  — yo'q"
        if budget and sum(len(x) + 1 for x in lines) + len(row) > budget:
            lines.append(f"... yana {len(items) - i + 1} xil model")
            break
        lines.append(row)
    if show_total:
        lines.append("-" * RW)
        left = f"JAMI {t_qty} dona"
        lines.append(f"{left}{money(t_sum):>{RW - len(left)}}")
    return "<pre>" + h("\n".join(lines)) + "</pre>"


def h(value):
    """Foydalanuvchi matnini HTML xabarga xavfsiz qo'yish."""
    return escape(str(value if value is not None else ""), quote=False)


# ===================== SAQLASH (Upstash Redis, bo'lmasa /tmp) =====================
# Kalit oladigan buyruqlar: DEL da hamma argument kalit, qolganlarida faqat birinchisi
_MULTI_KEY = {"DEL"}

def _redis(*cmd):
    cmd = list(cmd)
    if REDIS_PREFIX and len(cmd) > 1:
        if cmd[0].upper() in _MULTI_KEY:
            cmd[1:] = [REDIS_PREFIX + str(k) for k in cmd[1:]]
        else:
            cmd[1] = REDIS_PREFIX + str(cmd[1])
    r = requests.post(REDIS_URL, headers={"Authorization": f"Bearer {REDIS_TOKEN}"}, json=cmd, timeout=5)
    r.raise_for_status()
    return r.json().get("result")

_TMP = {"users": "/tmp/users.json", "orders": "/tmp/orders.json", "orders2": "/tmp/orders2.json",
        "last_order": "/tmp/last_order.json", "meta": "/tmp/meta.json",
        "catalog": "/tmp/catalog.json", "stock": "/tmp/stock.json", "watch": "/tmp/watch.json",
        "applogin": "/tmp/applogin.json", "relay": "/tmp/relay.json",
        "cart": "/tmp/cart.json", "debt": "/tmp/debt.json"}

def _file_load(name):
    try:
        with open(_TMP[name]) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}

def _file_save(name, data):
    with open(_TMP[name], "w") as f:
        json.dump(data, f)

def store_get(name, key):
    try:
        if REDIS_URL:
            raw = _redis("HGET", name, str(key))
            return json.loads(raw) if raw else None
        return _file_load(name).get(str(key))
    except Exception:
        log.exception("store_get %s %s", name, key)
        return None

def store_set(name, key, value):
    try:
        if REDIS_URL:
            _redis("HSET", name, str(key), json.dumps(value, ensure_ascii=False))
        else:
            data = _file_load(name)
            data[str(key)] = value
            _file_save(name, data)
    except Exception:
        log.exception("store_set %s %s", name, key)

def store_all(name):
    try:
        if REDIS_URL:
            flat = _redis("HGETALL", name) or []
            return {flat[i]: json.loads(flat[i + 1]) for i in range(0, len(flat), 2)}
        return _file_load(name)
    except Exception:
        log.exception("store_all %s", name)
        return {}

# ===================== KATALOG: narx va qoldiq bazada =====================
PRODUCT_FIELDS = ("brand", "type", "name", "retail", "active", "img")
IMG_RE = re.compile(r"^https://[^\s\"'<>]{4,490}$")

def _set_many(name, mapping):
    if not mapping:
        return
    if REDIS_URL:
        flat = []
        for k, v in mapping.items():
            flat += [str(k), v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)]
        for i in range(0, len(flat), 400):
            _redis("HSET", name, *flat[i:i + 400])
    else:
        data = _file_load(name)
        data.update({str(k): v for k, v in mapping.items()})
        _file_save(name, data)

_catalog_version_ok = False

def _reseed_if_new_version():
    """CATALOG_VERSION o'zgarsa, bazadagi katalog va qoldiqni SEED_CATALOG bilan bir marta almashtiradi."""
    global _catalog_version_ok
    if _catalog_version_ok:
        return
    # Preview deploy ham shu bazaga ulangan bo'lishi mumkin: faqat production qayta yozadi
    if os.environ.get("VERCEL_ENV", "production") != "production":
        return
    if not SEED_CATALOG:  # seed o'qilmagan bo'lsa, bazadagi katalogni o'chirib yubormaymiz
        return
    if store_get("meta", "catalog_version") != CATALOG_VERSION:
        log.info("Yangi katalog versiyasi %s: katalog va qoldiq qaytadan yoziladi", CATALOG_VERSION)
        if REDIS_URL:
            _redis("DEL", "catalog", "stock")
        else:
            _file_save("catalog", {})
            _file_save("stock", {})
        _set_many("catalog", {p["id"]: {k: p[k] for k in ("brand", "type", "name", "retail")} | {"active": True}
                              for p in SEED_CATALOG})
        _set_many("stock", {p["id"]: int(p.get("stock") or 0) for p in SEED_CATALOG})
        store_set("meta", "catalog_version", CATALOG_VERSION)
        store_set("meta", "price_version", PRICE_VERSION)
        store_set("meta", "seed_add_version", SEED_ADD_VERSION)
        store_set("meta", "seed_sync_version", SEED_SYNC_VERSION)
    elif store_get("meta", "price_version") != PRICE_VERSION:
        log.info("Yangi narx versiyasi %s: faqat narxlar yangilanadi", PRICE_VERSION)
        cat = store_all("catalog")
        seed = {p["id"]: p for p in SEED_CATALOG}
        _set_many("catalog", {pid: {**v, "retail": seed[pid]["retail"]}
                              for pid, v in cat.items() if pid in seed})
        store_set("meta", "price_version", PRICE_VERSION)
    if store_get("meta", "seed_add_version") != SEED_ADD_VERSION:
        cat = store_all("catalog")
        new = [p for p in SEED_CATALOG if p["id"] not in cat]
        if new:
            log.info("Seed'dan %d ta yangi tovar qo'shiladi", len(new))
            _set_many("catalog", {p["id"]: {k: p[k] for k in ("brand", "type", "name", "retail")} | {"active": True}
                                  for p in new})
            _set_many("stock", {p["id"]: int(p.get("stock") or 0) for p in new})
        store_set("meta", "seed_add_version", SEED_ADD_VERSION)
    if store_get("meta", "seed_sync_version") != SEED_SYNC_VERSION:
        cat = store_all("catalog")
        seed = {p["id"]: p for p in SEED_CATALOG}
        upd = {pid: {**cat[pid], "type": seed[pid]["type"], "retail": seed[pid]["retail"]}
               for pid in SEED_SYNC_IDS if pid in cat and pid in seed}
        if upd:
            log.info("Seed'dan %d ta tovarning turi va narxi yangilanadi", len(upd))
            _set_many("catalog", upd)
        store_set("meta", "seed_sync_version", SEED_SYNC_VERSION)
    if store_get("meta", "img_move_version") != IMG_MOVE_VERSION:
        cat = store_all("catalog")
        upd = {}
        for src, dst in IMG_MOVES.items():
            if src in cat and dst in cat and cat[src].get("img") and not cat[dst].get("img"):
                upd[dst] = {**cat[dst], "img": cat[src]["img"]}
                upd[src] = {**cat[src], "img": ""}
        if upd:
            log.info("Korpus rasmlari White rangiga ko'chirildi: %d ta", len(upd) // 2)
            _set_many("catalog", upd)
        store_set("meta", "img_move_version", IMG_MOVE_VERSION)
    _catalog_version_ok = True

def _ensure_catalog():
    """Baza bo'sh bo'lsa, boshlang'ich katalogni bir marta yozib qo'yadi."""
    _reseed_if_new_version()
    cat = store_all("catalog")
    if cat:
        # seed ga keyin qo'shilgan mahsulotlar (masalan 24.11 Samsung Change Glass, ID 2001-2024) bazaga qo'shiladi;
        # bazadagi narx, qoldiq va yashirilganlar o'zgarmaydi
        new = [p for p in SEED_CATALOG if p["id"] not in cat]
        if new:
            log.info("Yangi mahsulotlar qo'shilmoqda: %d ta", len(new))
            _set_many("catalog", {p["id"]: {k: p[k] for k in ("brand", "type", "name", "retail")} | {"active": True}
                                  for p in new})
            _set_many("stock", {p["id"]: int(p.get("stock") or 0) for p in new})
            cat = store_all("catalog")
        return cat
    log.info("Katalog bazaga yozilmoqda (%d ta)", len(SEED_CATALOG))
    _set_many("catalog", {p["id"]: {k: p[k] for k in ("brand", "type", "name", "retail")} | {"active": True}
                          for p in SEED_CATALOG})
    if not store_all("stock"):
        _set_many("stock", {p["id"]: int(p.get("stock") or 0) for p in SEED_CATALOG})
    return store_all("catalog")

def get_catalog(include_hidden=False):
    """{id: {...mahsulot, stock}} ko'rinishida to'liq katalog."""
    try:
        cat = _ensure_catalog()
        stock = store_all("stock")
    except Exception:
        log.exception("get_catalog")
        cat, stock = {}, {}
    if not cat:  # baza ishlamasa ham do'kon to'xtamasin
        cat = {p["id"]: {**p, "active": True} for p in SEED_CATALOG}
        stock = {p["id"]: p.get("stock", 0) for p in SEED_CATALOG}
    out = {}
    for pid, p in cat.items():
        if not isinstance(p, dict):
            continue
        if not include_hidden and p.get("active") is False:
            continue
        try:
            st = int(stock.get(pid, 0) or 0)
        except (TypeError, ValueError):
            st = 0
        out[str(pid)] = {"id": str(pid), **p, "stock": max(0, st)}
    return out

def stock_add(pid, delta):
    """Qoldiqni atomik o'zgartiradi, yangi qiymatni qaytaradi."""
    pid = str(pid)
    try:
        if REDIS_URL:
            return int(_redis("HINCRBY", "stock", pid, int(delta)))
        data = _file_load("stock")
        data[pid] = int(data.get(pid, 0) or 0) + int(delta)
        _file_save("stock", data)
        return data[pid]
    except Exception:
        log.exception("stock_add %s", pid)
        return None

def reserve_stock(pid, want):
    """Bor qoldiqdan `want` tagacha band qiladi, haqiqatda olingan sonni qaytaradi."""
    left = stock_add(pid, -want)
    if left is None:
        return want
    if left < 0:
        give_back = min(want, -left)
        stock_add(pid, give_back)
        return want - give_back
    return want

def release_order_stock(p, by="bot"):
    """Bekor qilingan buyurtma tovarlarini omborga qaytaradi (bir marta)."""
    if not p or p.get("stock_returned") or not p.get("stock_reserved"):
        return
    back = []
    for it in p.get("items", []):
        q = int(it.get("rq", it.get("aq", 0)) or 0)
        if q > 0:
            left = stock_add(it["id"], q)
            if left is not None and left - q <= 0 < left:
                back.append(str(it["id"]))
    p["stock_returned"] = True
    if back:
        notify_restock(back)


# ---- "Kelganda xabar bering": har bir mahsulotni kutayotgan mijozlar ----
WATCH_MAX_PER_ORDER = 50

def watch_add(pid, cid):
    pid, cid = str(pid), str(cid)
    try:
        if REDIS_URL:
            _redis("SADD", f"watch:{pid}", cid)
            return
        data = _file_load("watch")
        lst = data.get(pid) or []
        if cid not in lst:
            lst.append(cid)
        data[pid] = lst
        _file_save("watch", data)
    except Exception:
        log.exception("watch_add %s", pid)

def watch_pop(pid):
    """Mahsulotni kutayotganlar ro'yxatini qaytaradi va tozalaydi."""
    pid = str(pid)
    try:
        if REDIS_URL:
            key = f"watch:{pid}"
            members = _redis("SMEMBERS", key) or []
            if members:
                _redis("SREM", key, *members)
            return [str(x) for x in members]
        data = _file_load("watch")
        lst = data.pop(pid, None) or []
        if lst:
            _file_save("watch", data)
        return [str(x) for x in lst]
    except Exception:
        log.exception("watch_pop %s", pid)
        return []

def save_watch_request(cid, ids):
    """Mijoz yuborgan ID larni tekshirib, tugagan mahsulotlarga obuna qiladi. Obuna bo'lgan nomlarni qaytaradi."""
    catalog = get_catalog()
    names = []
    for raw in list(ids or [])[:WATCH_MAX_PER_ORDER]:
        try:
            pid = str(int(raw))
        except (TypeError, ValueError):
            continue
        p = catalog.get(pid)
        if not p or int(p.get("stock", 0) or 0) > 0 or any(pid == n[0] for n in names):
            continue
        watch_add(pid, cid)
        names.append((pid, f"{p.get('brand', '')} {p.get('name', '')}".strip()))
    return [n for _, n in names]

def notify_restock(pids):
    """Omborga qaytgan mahsulotlarni kutayotgan mijozlarga bitta xabar bilan yozadi."""
    if not pids:
        return
    catalog = get_catalog()
    per_user = {}
    for pid in dict.fromkeys(str(x) for x in pids):
        p = catalog.get(pid)
        if not p or int(p.get("stock", 0) or 0) <= 0:
            continue  # yashirilgan yoki hali ham yo'q: kutish davom etadi
        for cid in watch_pop(pid):
            per_user.setdefault(cid, []).append(p)
    for cid, items in per_user.items():
        rows = []
        for p in items[:15]:
            lbl = _short_model({"n": p.get("name", ""), "b": p.get("brand", "")})
            rows.append(f"{lbl}\n   {str(p.get('type') or '')[:15]:<15}{money(p.get('retail')):>9}")
        lines = "<pre>" + h("\n".join(rows)) + "</pre>"
        safe_send(cid, f"🔔 <b>Siz kutgan ekran omborga keldi!</b>\n{lines}\n"
                       f"Tugab qolmasidan oldin <b>«🛍 Do'konni ochish»</b> tugmasini bosing 👇",
                  parse_mode="HTML", reply_markup=main_kb())
    if per_user:
        log.info("Restock xabari: %d mijoz", len(per_user))


def get_user(uid):
    u = store_get("users", uid)
    return u if isinstance(u, dict) else {}

# ---- Buyurtmalar: har biri alohida ID bilan saqlanadi (tarix yo'qolmaydi) ----
STATUSES = {
    "yangi": "Yangi",
    "chek": "Rasm keldi",
    "tasdiqlandi": "Tasdiqlandi",
    "yuborildi": "Yuborildi",
    "yetkazildi": "Yetkazildi",
    "bekor": "Bekor qilindi",
}
STATUS_CUSTOMER_MSG = {
    "tasdiqlandi": "🧾 <b>CHEK № {id}</b>\n✅ Tasdiqlandi, tayyorlanmoqda.",
    "yuborildi": "🧾 <b>CHEK № {id}</b>\n🚚 Yuborildi, tez orada yetib boradi.",
    "yetkazildi": "🧾 <b>CHEK № {id}</b>\n📦 Yetkazildi. Xaridingiz uchun rahmat!",
    "bekor": "🧾 <b>CHEK № {id}</b>\n❌ Bekor qilindi. Savol bo'lsa, adminga yozing.",
}

def now_ms():
    return int(time.time() * 1000)

def next_order_id():
    try:
        if REDIS_URL:
            n = int(_redis("INCR", "order_seq"))
        else:
            meta = _file_load("meta")
            n = int(meta.get("order_seq", 0)) + 1
            meta["order_seq"] = n
            _file_save("meta", meta)
    except Exception:
        log.exception("order_seq")
        n = int(time.time()) % 1000000
    return f"E{1000 + n}"

def get_order(oid):
    o = store_get("orders2", oid)
    return o if isinstance(o, dict) else None

def get_payload(key):
    """key: buyurtma ID (E1001) yoki mijoz chat ID (oxirgi buyurtmasi)."""
    key = str(key)
    if key.startswith("E"):
        return get_order(key)
    oid = store_get("last_order", key)
    if oid:
        o = get_order(oid)
        if o:
            return o
    return store_get("orders", key)  # eski formatdagi buyurtma

def save_order(key, p):
    if p.get("id"):
        p["updated"] = now_ms()
        store_set("orders2", p["id"], p)
        store_set("last_order", p.get("cid", key), p["id"])
    else:
        store_set("orders", key, p)

def order_cid(key, p):
    return str((p or {}).get("cid") or key)

def rereserve_order_stock(p):
    """Bekor qilingan buyurtma qayta tiklanganda tovarlarni ombordan yana band qiladi.
    Omborda yetmasa, bor qismi olinadi va mavjud son (aq) shunga tushiriladi. Yetmagan modellar ro'yxatini qaytaradi."""
    if not p or not p.get("stock_reserved") or not p.get("stock_returned"):
        return []
    short = []
    for it in p.get("items", []):
        want = int(it.get("rq", it.get("aq", 0)) or 0)
        got = reserve_stock(it["id"], want) if want > 0 else 0
        it["rq"] = got
        if got < int(it.get("aq", 0) or 0):
            it["aq"] = got
        if got < want:
            short.append(f"{it.get('n', it['id'])}: {want} o'rniga {got} ta")
    p["stock_returned"] = False
    p["total"], p["qty"] = order_summary(p)
    return short

# ---- Nasiya (qarz): har bir usta uchun balans va harakatlar tarixi ----
DEBT_LOG_MAX = 60

def debt_get(cid):
    d = store_get("debt", str(cid))
    return d if isinstance(d, dict) else {"bal": 0, "log": []}

def debt_balance(cid):
    try:
        return int(debt_get(cid).get("bal", 0) or 0)
    except (TypeError, ValueError):
        return 0

def debt_add(cid, delta, note, by="admin"):
    """Qarzga qo'shadi (musbat) yoki to'lovni yozadi (manfiy). Yangi balansni qaytaradi."""
    d = debt_get(cid)
    d["bal"] = int(d.get("bal", 0) or 0) + int(delta)
    d["log"] = (d.get("log") or [])[-(DEBT_LOG_MAX - 1):] + [{"t": now_ms(), "d": int(delta), "note": str(note)[:120], "by": by}]
    store_set("debt", str(cid), d)
    return d["bal"]

def _sync_nasiya_on_status(p, status):
    """Nasiyadagi buyurtma bekor qilinsa qarz kamayadi; qayta tiklansa yana yoziladi."""
    if not p.get("nasiya"):
        return
    amt = int(p.get("nasiya_sum", 0) or 0)
    if status == "bekor" and not p.get("nasiya_off"):
        p["nasiya_off"] = True
        bal = debt_add(p["cid"], -amt, f"#{p['id']} bekor qilindi", by="bot")
        safe_send(p["cid"], f"📒 #{h(p['id'])} bekor qilingani uchun qarzingizdan {money(amt)} so'm olib tashlandi.\n"
                            f"Qolgan qarz: <b>{money(bal)} so'm</b>", parse_mode="HTML")
    elif status != "bekor" and p.get("nasiya_off"):
        p["nasiya_off"] = False
        bal = debt_add(p["cid"], amt, f"#{p['id']} qayta tiklandi", by="bot")
        safe_send(p["cid"], f"📒 #{h(p['id'])} qayta tiklandi, {money(amt)} so'm yana nasiyaga yozildi.\n"
                            f"Umumiy qarz: <b>{money(bal)} so'm</b>", parse_mode="HTML")


def set_status(p, status, note=None, by="bot"):
    if not p or not p.get("id") or status not in STATUSES:
        return p
    if p.get("status") != status or note:
        if status == "bekor":
            release_order_stock(p, by)
        elif p.get("status") == "bekor":
            short = rereserve_order_stock(p)
            if short:
                note = ((note + " | ") if note else "") + "Omborda yetmadi: " + "; ".join(short)[:300]
                notify_admin(f"⚠️ <b>#{h(p['id'])} qayta tiklandi, lekin omborda yetmadi:</b>\n" + "\n".join(h(x) for x in short[:15]))
        _sync_nasiya_on_status(p, status)
        p["status"] = status
        p.setdefault("history", []).append({"t": now_ms(), "s": status, "by": by, **({"note": note} if note else {})})
        save_order(p["cid"], p)
    return p


# ===================== BOT =====================
bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
# Telegram'ga ulanish 15 soniya kutilmasin: ulanmasa tezroq qayta urinamiz (rasm va webhook javoblari kechikmaydi)
telebot.apihelper.CONNECT_TIMEOUT = 6


class _HideToken(logging.Filter):
    """Xato loglarida Telegram so'rov manzili bilan birga bot tokeni ham chiqib qolardi: uni yashiramiz."""
    def filter(self, record):
        if not BOT_TOKEN:
            return True
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg = msg + "\n" + logging.Formatter().formatException(record.exc_info)
                record.exc_info = None
            record.exc_text = None
            record.msg, record.args = msg.replace(BOT_TOKEN, "<BOT_TOKEN>"), None
        except Exception:
            pass
        return True

log.addFilter(_HideToken())
app = Flask(__name__)

def user_link(uid, name):
    """Mijoz profiliga havola: username bo'lmasa ham ID orqali ochiladi."""
    if not str(uid).lstrip("-").isdigit():   # buyurtma raqami (E1001) kelib qolsa ham yiqilmasin
        return h(name or "Mijoz")
    return f'<a href="tg://user?id={int(uid)}">{h(name or "Mijoz")}</a>'

def contact_line(uid, name, username, phone):
    parts = [f"👤 <b>Mijoz:</b> {user_link(uid, name)}"]
    if username:
        parts.append(f"🔗 @{h(username)}")
    parts.append(f"🆔 <code>{h(uid)}</code>")
    line = " | ".join(parts)
    line += f"\n📞 <b>Raqam:</b> {h(phone)}" if phone else "\n📞 <b>Raqam:</b> ⏳ <i>mijozdan so'raldi</i>"
    return line

def is_admin(uid):
    try:
        return int(uid) in ADMIN_IDS
    except (TypeError, ValueError):
        return False

def admin_only(handler):
    """Admin tugmalarini boshqa odam bosa olmasligi uchun."""
    def wrapper(c):
        if not is_admin(c.from_user.id):
            try: bot.answer_callback_query(c.id, "Bu tugma faqat admin uchun.", show_alert=True)
            except Exception: pass
            return
        return handler(c)
    wrapper.__name__ = handler.__name__
    return wrapper

def safe_send(chat_id, text, **kw):
    try:
        return bot.send_message(int(chat_id), text, **kw)
    except Exception:
        log.exception("send_message -> %s", chat_id)

def notify_admin(text):
    for aid in ADMIN_IDS:
        safe_send(aid, text, parse_mode="HTML")

_admin_un = {"v": None, "t": 0}

def admin_username():
    """ADMIN_USERNAME yoki adminlarning Telegram profilidan @username (1 soat keshda)."""
    if ADMIN_USERNAME:
        return ADMIN_USERNAME
    if _admin_un["v"] is not None and time.time() - _admin_un["t"] < 3600:
        return _admin_un["v"]
    un = ""
    for aid in contact_admins():
        try:
            un = (bot.get_chat(aid).username or "").strip()
        except Exception:
            log.warning("admin %s profili o'qilmadi", aid)
        if un:
            break
    _admin_un.update(v=un, t=time.time())
    return un

def admin_contact_kb(relay=False):
    """Admin profiliga havola: @username bo'lsa t.me/..., bo'lmasa tg://user?id=... (admin maxfiylik sozlamasi
    ruxsat bergan bo'lsa ishlaydi). relay=True: savol bot orqali yetkaziladi (havola rad etilganda zaxira)."""
    admins = contact_admins()
    if not admins:
        return None
    if relay:
        return InlineKeyboardMarkup().add(InlineKeyboardButton("💬 Adminga yozish", callback_data="ask_admin"))
    un = admin_username()
    url = f"https://t.me/{un}" if un else f"tg://user?id={admins[0]}"
    return InlineKeyboardMarkup().add(InlineKeyboardButton("💬 Admin bilan bog'lanish", url=url))

def send_with_admin_btn(chat_id, text):
    """Admin bilan bog'lanish tugmasi bilan yuboradi; admin profili yopiq bo'lsa, tugmasiz yuboradi."""
    for kb in (admin_contact_kb(), admin_contact_kb(relay=True)):
        if not kb:
            break
        try:
            return bot.send_message(int(chat_id), text, parse_mode="HTML", reply_markup=kb)
        except Exception:
            log.warning("admin tugmasi rad etildi (profil yopiq bo'lishi mumkin), keyingi variant sinaladi")
    return safe_send(chat_id, text, parse_mode="HTML")


def do_ulash():
    key = request.args.get("key", "")
    if not WEBHOOK_SECRET or not hmac.compare_digest(key, WEBHOOK_SECRET):
        return "Forbidden: kalit noto'g'ri", 403
    try:
        # Vercel'da funksiya /api/index manzilida ishlaydi
        webhook_url = f"https://{request.host}/api/index"
        ok = bot.set_webhook(url=webhook_url, secret_token=WEBHOOK_SECRET,
                             allowed_updates=["message", "callback_query"], drop_pending_updates=False)
        ensure_menu_button(force=True)
        me = bot.get_me()
        if ok:
            return f"✅ Bot @{h(me.username)} <b>{h(webhook_url)}</b> manziliga ulandi. Endi Telegramda /start yozing.", 200
        return "❌ Webhook ulanmadi", 500
    except Exception as e:
        log.exception("set_webhook")
        return f"XATOLIK: {h(e)}", 500


_menu_ok = False

def ensure_menu_button(force=False):
    """Chap pastdagi menyu tugmasidan "Do'kon" (web app) olib tashlanadi: undan ochilgan do'kon buyurtmani botga
    yubora olmaydi. Do'kon faqat pastdagi «🛍 Do'konni ochish» tugmasi orqali ochiladi."""
    global _menu_ok
    if _menu_ok and not force:
        return True
    try:
        _menu_ok = bool(bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=WEB_APP_URL))))
    except Exception:
        log.exception("set_chat_menu_button")
    return _menu_ok


BTN_CART, BTN_ORDERS, BTN_DEBT, BTN_ASK = "🛒 Savat", "📋 Buyurtmalarim", "💳 Qarzim", "💬 Adminga yozish"

def main_kb():
    m = ReplyKeyboardMarkup(resize_keyboard=True)
    m.add(KeyboardButton("🛍 Do'konni ochish", web_app=WebAppInfo(url=WEB_APP_URL)))
    m.row(KeyboardButton(BTN_CART), KeyboardButton(BTN_ORDERS))
    m.row(KeyboardButton(BTN_DEBT), KeyboardButton(BTN_ASK))
    return m

SEARCH_HINT = "🔎 Model nomini yozing, masalan <b>S21</b> yoki <b>iPhone 13</b>: narxi va qoldig'ini darhol ko'rsataman."
SHOP_ASK = ("🏪 <b>Ustaxonangiz nomi va manzilini</b> bitta xabarda yozing.\n"
            "Masalan: <i>Mobil Servis, Urganch, Dehqon bozori</i>\n\n"
            "Buyurtmalar shu manzilga yuboriladi.")

def contact_kb():
    m = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    m.add(KeyboardButton("📱 Telefon raqamimni yuborish", request_contact=True))
    return m

def admin_order_kb(cid):
    m = InlineKeyboardMarkup(row_width=2)
    m.add(
        InlineKeyboardButton("🤝 To'lov kelishildi", callback_data=f"pay:{cid}:cash"),
        InlineKeyboardButton("⚡️ Bugun yetkazish", callback_data=f"pay:{cid}:today"),
        InlineKeyboardButton("📦 Ertaga yetkazish", callback_data=f"pay:{cid}:tomorrow"),
        InlineKeyboardButton("📒 Nasiyaga berish", callback_data=f"nas:{cid}"),
        InlineKeyboardButton("❌ Bekor qilish", callback_data=f"pay:{cid}:cancel"),
        InlineKeyboardButton("⚠️ Ayrim tovarlar yo'q / Kam", callback_data=f"missing_menu:{cid}")
    )
    return m


@bot.message_handler(commands=['start'])
def handle_start(m):
    ensure_menu_button()
    payload = (m.text or "").split(maxsplit=1)[1].strip() if len((m.text or "").split(maxsplit=1)) > 1 else ""
    if payload.startswith("app_"):
        return ask_app_login(m, payload[4:])
    name = h(m.from_user.first_name or "Mijoz")
    user = get_user(m.chat.id)
    if user.get('phone') and not user.get('shop'):
        user["step"] = "shop"
        store_set("users", m.chat.id, user)
        bot.send_message(m.chat.id, f"{BRAND_HEAD}\n\nSalom, <b>{name}</b>!\n\n{SHOP_ASK}", parse_mode="HTML")
    elif user.get('phone'):
        txt = (f"{BRAND_HEAD}\n\nSalom, <b>{name}</b>! Buyurtma uchun do'konni oching\n"
               f"yoki shu yerga model nomini yozing 👇\n\n{SEARCH_HINT}\n\n"
               f"<i>Usta narxi 1 donadan · nasiya · sensorga 1 oy kafolat</i>")
        bot.send_message(m.chat.id, txt, reply_markup=main_kb(), parse_mode="HTML")
    else:
        txt = (f"{BRAND_HEAD}\n\nSalom, <b>{name}</b>! Bu bot telefon <b>ustalari</b> uchun:\n"
               f"displey, change glass va batareyalar usta narxida, 1 donadan ham.\n\nRo'yxatdan o'tish uchun\n"
               f"<b>«📱 Telefon raqamimni yuborish»</b> tugmasini bosing 👇")
        bot.send_message(m.chat.id, txt, reply_markup=contact_kb(), parse_mode="HTML")


@bot.message_handler(commands=['stat'])
def handle_stat(m):
    if not is_admin(m.chat.id):
        return
    users = store_all("users")
    txt = (f"📊 <b>BOT STATISTIKASI:</b>\n━━━━━━━━━━━━━━━━━━━\n"
           f"📱 Raqam tasdiqlaganlar: <b>{len(users)} ta</b>")
    orders = [o for o in store_all("orders2").values() if isinstance(o, dict)]
    debts = [d for d in store_all("debt").values() if isinstance(d, dict) and int(d.get("bal", 0) or 0) > 0]
    txt += (f"\n🧾 Buyurtmalar: <b>{len(orders)} ta</b>"
            f"\n📒 Nasiya: <b>{len(debts)} ta usta, {money(sum(int(d['bal']) for d in debts))} so'm</b>"
            f"\n\n📊 To'liq ma'lumot: /panel\n📣 Hammaga xabar: /hammaga"
            f"\n🆕 Yangi tovar qo'shish: /panel → Tovarlar → Yangi model"
            f"\n📒 Qarzdorlar: /qarzlar\n💵 To'lov yozish: /tolov &lt;ID yoki raqam&gt; &lt;summa&gt;"
            f"\n➕ Qo'lda qarz yozish: /qarzga &lt;ID yoki raqam&gt; &lt;summa&gt; [izoh]")
    if not REDIS_URL:
        txt += "\n\n⚠️ Doimiy baza ulanmagan: ma'lumotlar /tmp da, vaqti-vaqti bilan o'chib ketadi."
    bot.send_message(m.chat.id, txt, parse_mode="HTML")


@bot.message_handler(content_types=['contact'])
def handle_contact(m):
    if not (m.contact and m.contact.user_id == m.from_user.id):
        bot.send_message(m.chat.id, "Iltimos, pastdagi tugma orqali o'z raqamingizni yuboring.", reply_markup=contact_kb())
        return
    num = m.contact.phone_number
    phone = num if num.startswith('+') else '+' + num
    old = get_user(m.chat.id)
    user = {**old, "phone": phone, "role": PRICE_MODE, "name": m.from_user.first_name,
            "username": m.from_user.username}
    if not user.get("shop"):
        user["step"] = "shop"
    store_set("users", m.chat.id, user)
    p = get_payload(m.chat.id)
    if p and not p.get("phone"):
        p["phone"] = phone
        save_order(m.chat.id, p)
        notify_admin(f"📞 <b>Buyurtma #{h(p.get('id', ''))} raqami keldi</b>\n{contact_line(m.chat.id, m.from_user.first_name, m.from_user.username, phone)}"
                     f"\n📍 {h(p.get('deliv'))} | {h(p.get('addr'))}")
        bot.send_message(m.chat.id, "✅ Rahmat! Raqamingiz buyurtmaga qo'shildi, admin tez orada bog'lanadi.",
                         reply_markup=main_kb())
        return
    if user.get("step") == "shop":
        bot.send_message(m.chat.id, f"✅ Raqamingiz tasdiqlandi: {h(phone)}\n\n{SHOP_ASK}",
                         reply_markup=ReplyKeyboardRemove(), parse_mode="HTML")
        return
    bot.send_message(m.chat.id, f"✅ Raqamingiz tasdiqlandi: {h(phone)}\n\n{SEARCH_HINT}",
                     reply_markup=main_kb(), parse_mode="HTML")


@bot.message_handler(content_types=['web_app_data'])
def handle_order(m):
    return process_order(m)


def process_order(m, src="bot"):
    """Buyurtmani qabul qiladi. Saqlangan buyurtmani qaytaradi; qabul qilinmasa None (sababi mijozga Telegramda yoziladi)."""
    cid = str(m.chat.id)
    try:
        data = json.loads(m.web_app_data.data)
    except (ValueError, TypeError):
        bot.send_message(m.chat.id, "⚠️ Buyurtmani o'qib bo'lmadi. Do'konni qayta ochib, yana urinib ko'ring.")
        return
    if not isinstance(data, dict):
        bot.send_message(m.chat.id, "⚠️ Buyurtmani o'qib bo'lmadi. Do'konni qayta ochib, yana urinib ko'ring.")
        return
    if data.get('t') == 'nt':
        names = save_watch_request(cid, data.get('w'))
        if names:
            lst = "".join(f"• {h(n[:50])}\n" for n in names[:15])
            bot.send_message(m.chat.id, f"🔔 <b>Kuzatuvga olindi:</b>\n{lst}\nOmborga kelishi bilan sizga shu yerda xabar beramiz.",
                             parse_mode="HTML", reply_markup=main_kb())
        else:
            bot.send_message(m.chat.id, "✅ Tanlagan modellaringiz allaqachon omborda bor. Do'konni ochib buyurtma bering.",
                             reply_markup=main_kb())
        return
    try:
        watched = save_watch_request(cid, data.get('nt')) if data.get('nt') else []
        if watched:
            safe_send(cid, "🔔 <b>Kuzatuvga olindi:</b>\n" + "".join(f"• {h(n[:50])}\n" for n in watched[:15])
                      + "Omborga kelishi bilan xabar beramiz.", parse_mode="HTML")
        user = get_user(cid)
        phone = user.get('phone')

        name = str(data.get('n', 'Mijoz'))[:30].strip() or 'Mijoz'
        deliv = data.get('d') if data.get('d') in ALLOWED_DELIVERY else 'BTS'
        addr = str(data.get('a', ''))[:80].strip() or str(user.get('shop') or '')[:80]
        tg_name = " ".join(x for x in [m.from_user.first_name, m.from_user.last_name] if x)
        geo = None   # ilovadan biriktirilgan joylashuv: [kenglik, uzunlik]
        try:
            g = data.get('g')
            if isinstance(g, (list, tuple)) and len(g) == 2 and -90 <= float(g[0]) <= 90 and -180 <= float(g[1]) <= 180:
                geo = [round(float(g[0]), 6), round(float(g[1]), 6)]
        except (TypeError, ValueError):
            geo = None

        # 1) Tovarlarni tekshirish: faqat katalogdagi ID lar, musbat butun son
        catalog = get_catalog()
        clean = {}
        for it in data.get('i', []) or []:
            try:
                item_id, q = str(int(it[0])), int(it[1])
            except (ValueError, TypeError, IndexError):
                continue
            if item_id in catalog and q > 0:
                clean[item_id] = min(MAX_QTY_PER_ITEM, clean.get(item_id, 0) + q)
        if not clean:
            bot.send_message(m.chat.id, "⚠️ Savatingiz bo'sh yoki noto'g'ri. Do'konni qayta ochib ko'ring.")
            return

        # 2) Qoldiqdan band qilish: omborda yetmasa, bori olinadi
        got, short_txt = {}, ""
        for item_id, q in clean.items():
            g = reserve_stock(item_id, q)
            got[item_id] = g
            if g < q:
                nm = catalog[item_id]['name']
                short_txt += (f"• <b>{h(nm[:30])}</b>: {q} ta so'radingiz, omborda <b>{g} ta</b> bor edi\n" if g
                              else f"• <b>{h(nm[:30])}</b>: omborda qolmagan\n")
        clean_ok = {k: v for k, v in got.items() if v > 0}
        if not clean_ok:
            bot.send_message(m.chat.id, "😔 Kechirasiz, tanlagan modellaringiz hozir omborda qolmagan. "
                             "Do'konni qayta ochib, boshqa model tanlang.", reply_markup=main_kb())
            notify_admin(f"⚠️ {h(tg_name or name)} buyurtma bermoqchi edi, lekin tovarlar omborda yo'q:\n{short_txt}")
            return

        # 3) Narxni SERVER hisoblaydi (mijoz yuborgan summaga ishonilmaydi). Faqat dona narx.
        t_qty = sum(clean_ok.values())
        pt = PRICE_MODE

        csv_buffer = io.StringIO()
        writer = csv.writer(csv_buffer)
        writer.writerow(["№", "Brend", "Model nomi", "Sifat (seriya)", "Soni", "Narxi (UZS)", "Umumiy summa (UZS)"])
        payload_items, items_txt, t_sum = [], "", 0
        for idx, (item_id, q) in enumerate(clean_ok.items(), 1):
            cat = catalog[item_id]
            price = int(cat['retail'])
            subtotal = q * price
            t_sum += subtotal
            it = {"id": item_id, "n": cat['name'], "b": cat.get('brand', ''), "ty": cat.get('type', ''),
                  "oq": q, "aq": q, "rq": q, "p": price, "asked": clean[item_id]}
            payload_items.append(it)
            writer.writerow([idx, it["b"], cat['name'], it["ty"], q, price, subtotal])
            if idx <= 15:
                items_txt += f"• <b>{h(item_label(it, 45))}</b>: {q} dona\n"
            elif idx == 16:
                items_txt += f"<i>... va yana (jami {len(clean_ok)} xil model)</i>\n"
        writer.writerow([])
        writer.writerow(["", "", "JAMI", "", t_qty, "", t_sum])

        oid = next_order_id()
        order = {"id": oid, "cid": cid, "created": now_ms(), "status": "yangi",
                 "history": [{"t": now_ms(), "s": "yangi", "by": "mijoz"}],
                 "name": name, "tg_name": tg_name, "username": m.from_user.username, "phone": phone,
                 "role": user.get('role'), "deliv": deliv, "addr": addr, "pt": pt,
                 "qty": t_qty, "total": t_sum, "items": payload_items, "note": "",
                 "stock_reserved": True, "src": src}
        if geo:
            order["geo"] = geo
        save_order(cid, order)

        csv_file = io.BytesIO(csv_buffer.getvalue().encode('utf-8-sig'))
        csv_file.name = f"Buyurtma_{oid}.csv"

        client_txt = (
            f"🧾 <b>CHEK № {oid}</b>\n{receipt(payload_items, budget=3000)}\n"
            + (f"⚠️ <b>Omborda yetmadi:</b>\n{short_txt}\n" if short_txt else "") +
            f"🚚 <code>{h(deliv)}</code> {h(addr)}\n📞 {h(phone or 'yuborilmagan')}\n\n"
            f"{WARRANTY_TEXT}\n\n{PAYMENT_TEXT}"
        )
        send_with_admin_btn(cid, client_txt)

        if not phone:
            bot.send_message(m.chat.id,
                "📞 Buyurtmangizni tasdiqlashimiz uchun telefon raqamingiz kerak. "
                "Pastdagi <b>«📱 Telefon raqamimni yuborish»</b> tugmasini bosing 👇",
                reply_markup=contact_kb(), parse_mode="HTML")

        client_ts = data.get('ts')
        mismatch = ""
        try:
            if client_ts is not None and int(client_ts) != t_sum:
                mismatch = f"\n⚠️ Ilovadagi summa boshqacha edi: {int(client_ts):,} so'm (server narxi ishlatildi)"
        except (ValueError, TypeError):
            pass

        if ADMIN_IDS:
            admin_txt = (
                f"🔔 <b>YANGI BUYURTMA #{oid}</b>{' 📱 ilovadan' if src == 'app' else ''}\n━━━━━━━━━━━━━━━━━━━\n"
                f"✍️ <b>Ism (formada):</b> {h(name)}\n"
                + (f"🏪 <b>Ustaxona:</b> {h(user.get('shop'))}\n" if user.get('shop') else "")
                + (f"📒 <b>Hozirgi qarzi:</b> {money(debt_balance(cid))} so'm\n" if debt_balance(cid) > 0 else "") +
                f"{contact_line(cid, tg_name or name, m.from_user.username, phone)}\n"
                f"🚚 <b>Yetkazish:</b> {h(deliv)} | 📍 {h(addr)}\n"
                + (f"🗺 <a href=\"https://maps.google.com/?q={geo[0]},{geo[1]}\">Xaritada ko'rish</a>\n" if geo else "") +
                f"📦 <b>Tovarlar:</b> {t_qty} dona ({len(clean_ok)} xil model)\n{items_caption_lines(payload_items, 1024 - 640 - len(short_txt))}"
                f"💰 <b>Jami summa:</b> <b>{t_sum:,} so'm</b>{h(mismatch)}\n"
                f"💬 <i>To'lovni mijoz bilan o'zingiz kelishasiz</i>\n"
                + (f"⚠️ <b>Omborda yetmadi:</b>\n{short_txt}" if short_txt else "") +
                f"━━━━━━━━━━━━━━━━━━━\n"
                f"📥 <i>To'liq ro'yxat pastdagi Excel (.csv) faylda 👇</i>"
            )
            for aid in ADMIN_IDS:   # har bir adminga alohida fayl nusxasi
                f = io.BytesIO(csv_file.getvalue()); f.name = csv_file.name
                try:
                    bot.send_document(aid, document=f, caption=admin_txt,
                                      reply_markup=admin_order_kb(oid), parse_mode="HTML")
                except Exception as e:
                    log.exception("send_document -> %s", aid)
                    safe_send(aid, f"⚠️ Buyurtma #{oid} faylini yuborishda xatolik: {h(e)}")
        return order
    except Exception as e:
        log.exception("handle_order")
        notify_admin(f"⚠️ Buyurtmani qayta ishlashda xato ({cid}): {h(e)}")
        safe_send(cid, "⚠️ Texnik xato yuz berdi. Admin bilan bog'laning, buyurtmangizni qo'lda qabul qilamiz.")


def show_missing_menu_screen(chat_id, message_id, p, cid):
    m = InlineKeyboardMarkup(row_width=1)
    for idx, it in enumerate(p.get('items', [])):
        oq, aq, n = it.get('oq', 1), it.get('aq', 1), item_label(it, 24)
        if aq == oq: st = f"✅ BOR: {n} ({aq}/{oq} ta)"
        elif aq == 0: st = f"❌ YO'Q: {n} (0/{oq} ta)"
        else: st = f"⚠️ KAM: {n} ({aq}/{oq} ta)"
        m.add(InlineKeyboardButton(st, callback_data=f"ed:{cid}:{idx}"))
    m.add(InlineKeyboardButton("📤 Mijozga xabar yuborish", callback_data=f"snd_miss:{cid}"),
          InlineKeyboardButton("⬅️ Orqaga", callback_data=f"back_ord:{cid}"))
    edit_text_or_caption(chat_id, message_id, "⚠️ <b>Omborda kam yoki yo'q ekranni tanlang:</b>", m)


def edit_text_or_caption(chat_id, message_id, text, markup):
    """Buyurtma xabari hujjat (CSV) bo'lgani uchun caption tahrirlanadi."""
    try:
        bot.edit_message_caption(text, chat_id, message_id, reply_markup=markup, parse_mode="HTML")
    except Exception:
        try: bot.edit_message_text(text, chat_id, message_id, reply_markup=markup, parse_mode="HTML")
        except Exception: log.exception("edit message")


@bot.callback_query_handler(func=lambda c: c.data.startswith('missing_menu:'))
@admin_only
def handle_missing_menu(c):
    cid = c.data.split(':')[1]
    p = get_payload(cid)
    if not p: return bot.answer_callback_query(c.id, "Buyurtma topilmadi!", show_alert=True)
    bot.answer_callback_query(c.id)
    show_missing_menu_screen(c.message.chat.id, c.message.message_id, p, cid)


def show_edit_item_screen(chat_id, message_id, p, idx, cid):
    it = p['items'][idx]
    oq, aq = it.get('oq', 1), it.get('aq', 1)
    m = InlineKeyboardMarkup().row(
        InlineKeyboardButton("-5", callback_data=f"st:{cid}:{idx}:-5"), InlineKeyboardButton("-1", callback_data=f"st:{cid}:{idx}:-1"),
        InlineKeyboardButton("+1", callback_data=f"st:{cid}:{idx}:1"), InlineKeyboardButton("+5", callback_data=f"st:{cid}:{idx}:5"))
    m.row(InlineKeyboardButton("❌ Yo'q (0 ta)", callback_data=f"st_set:{cid}:{idx}:0"),
          InlineKeyboardButton(f"✅ To'liq ({oq} ta)", callback_data=f"st_set:{cid}:{idx}:{oq}"))
    m.row(InlineKeyboardButton("⬅️ Ro'yxatga qaytish", callback_data=f"back_list:{cid}"))
    txt = f"🛠 <b>MODEL: {h(item_label(it))}</b>\n📦 Buyurtma: <b>{oq} dona</b>\n✅ Mavjud: <b>{aq} dona</b>\n❌ Kam: <b>{oq-aq} dona</b>"
    edit_text_or_caption(chat_id, message_id, txt, m)


@bot.callback_query_handler(func=lambda c: c.data.startswith('ed:'))
@admin_only
def handle_edit_item(c):
    _, cid, idx = c.data.split(':')
    idx = int(idx)
    p = get_payload(cid)
    if not p or idx >= len(p.get('items', [])): return bot.answer_callback_query(c.id, "Topilmadi")
    bot.answer_callback_query(c.id)
    show_edit_item_screen(c.message.chat.id, c.message.message_id, p, idx, cid)


@bot.callback_query_handler(func=lambda c: c.data.startswith('st:') or c.data.startswith('st_set:'))
@admin_only
def handle_change_qty(c):
    action, cid, idx, val = c.data.split(':')
    idx, val = int(idx), int(val)
    p = get_payload(cid)
    if not p or idx >= len(p.get('items', [])): return bot.answer_callback_query(c.id, "Xato!")
    if p.get('status') == 'bekor':
        return bot.answer_callback_query(c.id, "Buyurtma bekor qilingan, tarkibini o'zgartirib bo'lmaydi.", show_alert=True)
    item = p['items'][idx]
    oq, cur = item.get('oq', 1), item.get('aq', 1)
    new = max(0, min(oq, cur + val)) if action == 'st' else max(0, min(oq, val))
    # "Mijozga yuborish"dan keyin kamaytirilgan qism omborga qaytgan bo'ladi: ko'paytirilsa, yana band qilamiz
    held = int(item.get('rq', oq) or 0)
    if p.get('stock_reserved') and not p.get('stock_returned') and new > held:
        got = reserve_stock(item['id'], new - held)
        item['rq'] = held + got
        if got < new - held:
            new = held + got
            bot.answer_callback_query(c.id, f"Omborda faqat {got} ta qo'shimcha bor edi", show_alert=True)
            item['aq'] = new; save_order(cid, p)
            return show_edit_item_screen(c.message.chat.id, c.message.message_id, p, idx, cid)
    item['aq'] = new
    save_order(cid, p)
    bot.answer_callback_query(c.id, f"Mavjud: {item['aq']} ta")
    show_edit_item_screen(c.message.chat.id, c.message.message_id, p, idx, cid)


@bot.callback_query_handler(func=lambda c: c.data.startswith('back_list:'))
@admin_only
def handle_back_list(c):
    bot.answer_callback_query(c.id)
    cid = c.data.split(':')[1]
    p = get_payload(cid)
    if p: show_missing_menu_screen(c.message.chat.id, c.message.message_id, p, cid)


def item_label(it, max_name=None):
    """Buyurtmadagi ekranning to'liq nomi: brend + model + sifat (seriya). Masalan: Redmi POCO M3 / 9T [Incell HD+]
    max_name berilsa faqat model nomi qisqartiriladi, sifat hech qachon kesilmaydi."""
    name = str(it.get('n') or '').strip().rstrip(' /')
    b, ty = str(it.get('b') or '').strip(), str(it.get('ty') or '').strip()
    if ty == 'HD+':
        ty = 'In-Cell HD+'
    lbl = f"{b} {name}".strip() if b and not name.lower().startswith(b.lower()) else name
    if max_name and len(lbl) > max_name:
        lbl = lbl[:max_name - 1].rstrip(' /') + "…"
    return f"{lbl} [{ty}]" if ty else lbl


def items_caption_lines(items, budget=600, qty_key='aq'):
    """Telegram caption (1024 belgi) ga sig'adigan tovarlar ro'yxati: har qatorda sifat (seriya) albatta bor."""
    out = ""
    for i, it in enumerate(items):
        q = it.get(qty_key, it.get('oq', 1))
        line = f"• {h(item_label(it, 38))} — <b>{q} ta</b>\n"
        if len(out) + len(line) > budget:
            return out + f"<i>... yana {len(items) - i} xil model (to'liq ro'yxat faylda)</i>\n"
        out += line
    return out


def enrich_items(o, catalog=None):
    """Eski buyurtmalarda brend/sifat yo'q edi: katalogdan ID bo'yicha to'ldiradi va 'l' (to'liq nom) qo'shadi."""
    for it in o.get('items', []) or []:
        if not it.get('ty') or not it.get('b'):
            if catalog is None:
                catalog = get_catalog(include_hidden=True)
            c = catalog.get(str(it.get('id'))) or {}
            it.setdefault('b', c.get('brand', ''))
            if not it.get('ty'): it['ty'] = c.get('type', '')
            if not it.get('b'): it['b'] = c.get('brand', '')
        it['l'] = item_label(it)
    return catalog


def order_summary(p):
    s_tot = sum(it.get('aq', it.get('oq', 1)) * it.get('p', 0) for it in p.get('items', []))
    q_tot = sum(it.get('aq', it.get('oq', 1)) for it in p.get('items', []))
    return s_tot, q_tot


@bot.callback_query_handler(func=lambda c: c.data.startswith('back_ord:'))
@admin_only
def handle_back_ord(c):
    bot.answer_callback_query(c.id)
    cid = c.data.split(':')[1]
    p = get_payload(cid)
    if not p: return
    s_tot, q_tot = order_summary(p)
    txt = (f"🔔 <b>BUYURTMA #{h(p.get('id', ''))}: {h(p.get('name'))}</b>\n━━━━━━━━━━━━━━━━━━━\n"
           f"{contact_line(order_cid(cid, p), p.get('tg_name') or p.get('name'), p.get('username'), p.get('phone'))}\n"
           f"🚚 <b>Yetkazish:</b> {h(p.get('deliv'))} | 📍 {h(p.get('addr'))}\n"
           f"📦 <b>Jami soni:</b> {q_tot} dona\n"
           + items_caption_lines(p.get('items', []), 550) +
           f"💰 <b>Qayta hisoblangan summa:</b> <b>{s_tot:,} so'm</b>")
    edit_text_or_caption(c.message.chat.id, c.message.message_id, txt, admin_order_kb(cid))


@bot.callback_query_handler(func=lambda c: c.data.startswith('snd_miss:'))
@admin_only
def handle_snd_miss(c):
    cid = c.data.split(':')[1]
    p = get_payload(cid)
    if not p: return bot.answer_callback_query(c.id, "Buyurtma topilmadi!")
    items = p.get('items', [])
    if not any(it.get('aq', it.get('oq')) < it.get('oq') for it in items):
        return bot.answer_callback_query(c.id, "Hamma tovar yetarli!", show_alert=True)
    miss_t = part_t = av_t = ""
    for it in items:
        oq, aq, pr, n = it.get('oq', 1), it.get('aq', 1), it.get('p', 0), h(item_label(it))
        if aq == 0: miss_t += f"❌ <b>{n}</b> — umuman yo'q\n"
        elif aq < oq: part_t += f"⚠️ <b>{n}</b> — {oq} ta so'ralgan, <b>{aq} ta bor</b>\n"
        else: av_t += f"✅ <b>{n}</b> — {aq} dona ({aq * pr:,} so'm)\n"
    n_sum, n_qty = order_summary(p)
    if p.get("stock_reserved") and not p.get("stock_returned"):
        for it in items:  # omborda yo'q deb belgilangan qismini qoldiqqa qaytaramiz
            extra = int(it.get("rq", it.get("oq", 0)) or 0) - int(it.get("aq", 0) or 0)
            if extra > 0:
                stock_add(it["id"], extra)
                it["rq"] = it.get("aq", 0)
    if p.get("nasiya") and not p.get("nasiya_off") and n_sum != int(p.get("nasiya_sum", 0) or 0):
        debt_add(p["cid"], n_sum - int(p.get("nasiya_sum", 0) or 0), f"#{p['id']} tarkibi o'zgardi")
        p["nasiya_sum"] = n_sum
    if p.get("id"):
        p["total"], p["qty"] = n_sum, n_qty
        p.setdefault("history", []).append({"t": now_ms(), "s": p.get("status", "yangi"), "by": "admin",
                                            "note": f"Tarkib o'zgardi: {n_qty} ta, {n_sum:,} so'm"})
        save_order(p["cid"], p)
    msg = (f"🧾 <b>YANGILANGAN CHEK № {h(p.get('id', ''))}</b>\n"
           f"Ayrim modellar omborda kam yoki yo'q:\n{miss_t}{part_t}\n"
           f"{receipt(items, budget=3000)}\n\n{PAYMENT_TEXT}")
    send_with_admin_btn(order_cid(cid, p), msg)
    edit_text_or_caption(c.message.chat.id, c.message.message_id,
                         f"✅ <b>Mijozga xabar ketdi!</b>\n💰 Yangi summa: <b>{n_sum:,} so'm</b> ({n_qty} ta)", admin_order_kb(cid))
    bot.answer_callback_query(c.id, "Mijozga yuborildi!")


# ===================== OMMAVIY XABAR (/hammaga) =====================
# Holat bazada saqlanadi (serverless: har bir xabar alohida chaqiruv). Admin xabari copy_message bilan
# yuboriladi, shuning uchun matn, rasm, video va formatlash o'zgarmaydi. Bitta chaqiruvda BC_BUDGET soniyadan
# ko'p ishlamaydi; qolgani "Davom ettirish" tugmasi bilan yuboriladi (Telegram webhookni qayta yubormasligi uchun).
BC_BUDGET = 40
BC_GROUPS = {"all": "Hammaga"}

def bc_state():
    s = store_get("meta", "broadcast")
    return s if isinstance(s, dict) else {}

def bc_save(s):
    store_set("meta", "broadcast", s)

def bc_recipients(group):
    ids = []
    for uid, u in store_all("users").items():
        if not isinstance(u, dict) or not str(uid).lstrip("-").isdigit() or is_admin(uid):
            continue
        if group == "all" or u.get("role") == group:
            ids.append(int(uid))
    return sorted(ids)

def bc_counts():
    users = [u for k, u in store_all("users").items() if isinstance(u, dict) and not is_admin(k)]
    return {"all": len(users)}

def bc_choose_kb():
    n = bc_counts()
    kb = InlineKeyboardMarkup(row_width=1)
    for g, label in BC_GROUPS.items():
        kb.add(InlineKeyboardButton(f"📤 {label} ({n[g]} ta)", callback_data=f"bc:{g}"))
    kb.add(InlineKeyboardButton("❌ Bekor qilish", callback_data="bc:cancel"))
    return kb


# ===================== YANGI TOVAR (admin) =====================
# Rasm Telegram serverida saqlanadi (file_id), sayt uni /api/index?img=<file_id> orqali ko'rsatadi.
FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,250}$")

def img_url(file_id):
    return f"{PUBLIC_URL}/api/index?img={file_id}"



# Vercel serveridan api.telegram.org ga ulanish ba'zan uziladi (ConnectTimeout, Connection reset).
# Shuning uchun rasm olish va yuklashda bir necha marta qayta urinamiz.
TG_TRIES = 3

def _tg_retry(fn, what, tries=TG_TRIES, only_connect=False):
    """fn() ni qayta urinib chaqiradi. only_connect=True: faqat ulanish xatosida qayta urinadi (so'rov yuborilmagan bo'lishi kerak)."""
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            if only_connect and not isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
                break
            if i < tries - 1:
                log.warning("%s: %s-urinish o'tmadi (%s), qayta urinamiz", what, i + 1, type(e).__name__)
                time.sleep(0.4 * (i + 1))
    raise last


def serve_img(fid):
    if not FILE_ID_RE.match(fid or ""):
        return "Bad request", 400
    try:
        f = _tg_retry(lambda: bot.get_file(fid), "rasm manzili")
        data = _tg_retry(lambda: bot.download_file(f.file_path), "rasm fayli")
    except Exception:
        log.exception("rasm olinmadi")
        # Vaqtinchalik xato: keshlanmasin, Mini App birozdan keyin qayta so'raydi
        resp = app.response_class("Rasm vaqtincha olinmadi", status=503, mimetype="text/plain")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Retry-After"] = "2"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp
    path = (f.file_path or "").lower()
    ct = "image/png" if path.endswith(".png") else "image/webp" if path.endswith(".webp") else "image/jpeg"
    resp = app.response_class(data, mimetype=ct)
    resp.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


def upload_photo_bytes(raw, name="tovar.jpg"):
    """Rasmni adminga yuborib file_id oladi, keyin xabarni o'chiradi. Telegram rasm ombori vazifasini bajaradi."""
    for aid in ADMIN_IDS:
        try:
            msg = _tg_retry(lambda: bot.send_photo(aid, telebot.types.InputFile(io.BytesIO(raw), file_name=name),
                                                   disable_notification=True),
                            f"rasm yuklash -> {aid}", only_connect=True)
            fid = msg.photo[-1].file_id
            try: bot.delete_message(aid, msg.message_id)
            except Exception: pass
            return fid
        except Exception:
            log.exception("rasm yuklanmadi -> %s", aid)
    return None



@bot.message_handler(commands=['hammaga'])
def handle_broadcast_start(m):
    if not is_admin(m.chat.id):
        return
    s = bc_state()
    if s.get("step") == "sending" and time.time() - s.get("at", 0) < 120:
        bot.send_message(m.chat.id, "⏳ Oldingi xabar hali yuborilmoqda, tugashini kuting.")
        return
    bc_save({"step": "wait", "at": time.time()})
    bot.send_message(m.chat.id,
        "📣 <b>Ommaviy xabar</b>\nMijozlarga yuboriladigan xabarni hozir shu yerga yuboring: matn, rasm yoki video "
        "(rasm tagiga matn yozsa ham bo'ladi).\n\nBekor qilish: /bekor", parse_mode="HTML")


@bot.message_handler(commands=['bekor'])
def handle_broadcast_cancel(m):
    if not is_admin(m.chat.id):
        return
    s = bc_state()
    if s.get("step") == "sending":
        bot.send_message(m.chat.id, "⏳ Xabar yuborilmoqda, uni to'xtatib bo'lmaydi.")
        return
    bc_save({})
    bot.send_message(m.chat.id, "❌ Ommaviy xabar bekor qilindi.")


def _bc_waiting(m):
    if not is_admin(m.chat.id) or (m.text or "").startswith("/"):
        return False
    return bc_state().get("step") == "wait"

RELAY_TYPES = ['text', 'photo', 'video', 'animation', 'document', 'audio', 'voice', 'video_note', 'sticker']

def _relay_target(m):
    """Admin mijoz savoliga reply qilgan bo'lsa, o'sha mijozning chat ID si."""
    r = getattr(m, "reply_to_message", None)
    if not r or not is_admin(m.chat.id):
        return None
    return store_get("relay", f"{m.chat.id}:{r.message_id}")

@bot.message_handler(func=lambda m: _relay_target(m) is not None, content_types=RELAY_TYPES)
def handle_admin_reply(m):
    cid = _relay_target(m)
    try:
        bot.send_message(int(cid), "💬 <b>Admin javobi:</b>", parse_mode="HTML")
        bot.copy_message(int(cid), m.chat.id, m.message_id)
        bot.reply_to(m, "✅ Mijozga yuborildi.")
    except Exception as e:
        log.exception("relay -> %s", cid)
        bot.reply_to(m, f"⚠️ Mijozga yetmadi (botni bloklagan bo'lishi mumkin): {h(e)}")


@bot.message_handler(func=_bc_waiting, content_types=['text', 'photo', 'video', 'animation', 'document', 'audio', 'voice'])
def handle_broadcast_draft(m):
    bc_save({"step": "ready", "at": time.time(), "from": m.chat.id, "msg": m.message_id})
    bot.send_message(m.chat.id, "👇 <b>Mijozlarga xabar mana shunday boradi:</b>", parse_mode="HTML")
    bot.copy_message(m.chat.id, m.chat.id, m.message_id)
    bot.send_message(m.chat.id, "Kimga yuboramiz?", reply_markup=bc_choose_kb())


def bc_send_batch(s):
    """Ro'yxatdagi navbatdagi mijozlarga yuboradi; vaqt tugasa, joyini saqlab to'xtaydi."""
    start = time.time()
    ids, pos = s["ids"], s.get("pos", 0)
    while pos < len(ids):
        if time.time() - start > BC_BUDGET:
            break
        uid = ids[pos]
        for attempt in (1, 2):
            try:
                bot.copy_message(uid, s["from"], s["msg"])
                s["ok"] = s.get("ok", 0) + 1
                break
            except Exception as e:
                retry = getattr(e, "result_json", None) or {}
                wait = (retry.get("parameters") or {}).get("retry_after") if isinstance(retry, dict) else None
                if attempt == 1 and wait:
                    time.sleep(min(int(wait), 10))
                    continue
                s["fail"] = s.get("fail", 0) + 1
                break
        pos += 1
        s["pos"], s["at"] = pos, time.time()
        if pos % 20 == 0:
            bc_save(s)
        time.sleep(0.04)  # Telegram cheklovi: sekundiga ~30 ta xabar
    s["pos"], s["at"] = pos, time.time()
    s["step"] = "done" if pos >= len(ids) else "paused"
    bc_save(s)
    return s

def bc_report(s):
    head = "✅ <b>Xabar yuborildi</b>" if s["step"] == "done" else "⏸ <b>Vaqt tugadi, yuborish to'xtatildi</b>"
    txt = (f"{head} ({h(BC_GROUPS.get(s.get('group'), ''))})\n"
           f"📨 Yetib bordi: <b>{s.get('ok', 0)} ta</b>\n"
           f"🚫 Yetmadi (botni bloklagan): <b>{s.get('fail', 0)} ta</b>")
    kb = None
    if s["step"] == "paused":
        txt += f"\n⏳ Qoldi: <b>{len(s['ids']) - s['pos']} ta</b>"
        kb = InlineKeyboardMarkup().add(InlineKeyboardButton("▶️ Davom ettirish", callback_data="bc:resume"))
    return txt, kb


@bot.callback_query_handler(func=lambda c: c.data.startswith('bc:'))
@admin_only
def handle_broadcast_choice(c):
    act = c.data.split(':', 1)[1]
    s = bc_state()
    if act == "cancel":
        if s.get("step") == "sending":
            return bot.answer_callback_query(c.id, "Yuborilmoqda, to'xtatib bo'lmaydi.", show_alert=True)
        bc_save({})
        bot.answer_callback_query(c.id, "Bekor qilindi")
        try: bot.edit_message_text("❌ Ommaviy xabar bekor qilindi.", c.message.chat.id, c.message.message_id)
        except Exception: pass
        return
    if act == "resume":
        if s.get("step") != "paused":
            return bot.answer_callback_query(c.id, "Davom ettiradigan xabar yo'q.", show_alert=True)
    elif act in BC_GROUPS:
        if s.get("step") != "ready":
            return bot.answer_callback_query(c.id, "Bu xabar allaqachon yuborilgan yoki bekor qilingan.", show_alert=True)
        ids = bc_recipients(act)
        if not ids:
            return bot.answer_callback_query(c.id, "Bu guruhda mijoz yo'q.", show_alert=True)
        s.update({"group": act, "ids": ids, "pos": 0, "ok": 0, "fail": 0})
    else:
        return bot.answer_callback_query(c.id)
    # Telegram webhookni qayta yuborsa, xabar ikki marta ketmasligi uchun avval holatni belgilaymiz
    s.update({"step": "sending", "at": time.time()})
    bc_save(s)
    bot.answer_callback_query(c.id, "Yuborilmoqda...")
    try: bot.edit_message_text(f"⏳ Yuborilmoqda: {len(s['ids']) - s.get('pos', 0)} ta mijozga...", c.message.chat.id, c.message.message_id)
    except Exception: pass
    s = bc_send_batch(s)
    txt, kb = bc_report(s)
    bot.send_message(c.message.chat.id, txt, parse_mode="HTML", reply_markup=kb)


@bot.message_handler(content_types=['photo'])
def handle_receipt(m):
    cid = str(m.chat.id)
    if is_admin(cid):
        return
    if not ADMIN_IDS:
        return
    phone = get_user(cid).get('phone')
    order = get_payload(cid)
    if not order:   # buyurtma yo'q: rasm oddiy savol sifatida adminga boradi
        return handle_customer_question(m)
    kb = InlineKeyboardMarkup(row_width=2)
    key = order.get("id") or cid  # aniq buyurtma ID si: mijoz yangi buyurtma bersa ham tugma eskisiga tegadi
    kb.add(InlineKeyboardButton("✅ Bugun yetkazish", callback_data=f"pay:{key}:today"),
           InlineKeyboardButton("✅ Ertaga yetkazish", callback_data=f"pay:{key}:tomorrow"),
           InlineKeyboardButton("❌ To'lov tushmadi", callback_data=f"pay:{key}:fake"))
    try:
        sent = 0
        for aid in ADMIN_IDS:
            try:
                bot.send_photo(aid, m.photo[-1].file_id,
                               caption=f"📷 <b>MIJOZDAN RASM KELDI</b> #{h(order.get('id', ''))}\n{contact_line(cid, m.from_user.first_name, m.from_user.username, phone)}",
                               reply_markup=kb, parse_mode="HTML")
                sent += 1
            except Exception:
                log.exception("receipt -> %s", aid)
        if not sent:
            raise RuntimeError("hech bir adminga yetmadi")
        if order.get("status") in ("yangi", "chek"):
            set_status(order, "chek", by="mijoz")
        bot.reply_to(m, "✅ Rasm adminga yuborildi, tez orada javob beradi.")
    except Exception:
        log.exception("receipt forward")
        bot.reply_to(m, "⚠️ Rasmni yuborib bo'lmadi, birozdan keyin qayta yuboring.")


PAY_TEXTS = {
    "today": "🎉 Tasdiqlandi! BUGUN yetkaziladi.",
    "tomorrow": "🎉 Tasdiqlandi! ERTAGA yetkaziladi.",
    "cash": "🤝 Tasdiqlandi! To'lov kelishilgandek olinadi.",
    "fake": "⚠️ To'lov hali tushmadi. Iltimos, admin bilan bog'laning.",
    "cancel": "❌ Buyurtma bekor qilindi.",
}

@bot.callback_query_handler(func=lambda c: c.data.startswith('pay:'))
@admin_only
def process_pay(c):
    _, cid, act = c.data.split(':')
    if act not in PAY_TEXTS:
        return bot.answer_callback_query(c.id)
    p = get_payload(cid)
    if not p:
        return bot.answer_callback_query(c.id, "Buyurtma topilmadi (eski yoki o'chirilgan).", show_alert=True)
    if p.get("id"):
        st = {"today": "tasdiqlandi", "tomorrow": "tasdiqlandi", "cash": "tasdiqlandi",
              "cancel": "bekor", "fake": "yangi"}[act]
        set_status(p, st, note=PAY_TEXTS[act], by="admin")
    safe_send(order_cid(cid, p), f"🔔 {PAY_TEXTS[act]}")
    bot.answer_callback_query(c.id, "Xabar ketdi!")
    try: bot.edit_message_reply_markup(c.message.chat.id, c.message.message_id, reply_markup=None)
    except Exception: pass


# ===================== ADMIN PANEL =====================
def _panel_key():
    return (WEBHOOK_SECRET or BOT_TOKEN).encode()

def make_admin_token(days=30):
    exp = int(time.time()) + days * 86400
    sig = hmac.new(_panel_key(), f"admin:{exp}".encode(), hashlib.sha256).hexdigest()[:40]
    return f"{exp}.{sig}"

def check_admin_token(tok):
    try:
        exp, sig = tok.split(".", 1)
        good = hmac.new(_panel_key(), f"admin:{int(exp)}".encode(), hashlib.sha256).hexdigest()[:40]
        return int(exp) > time.time() and hmac.compare_digest(sig, good)
    except Exception:
        return False

@bot.callback_query_handler(func=lambda c: c.data == 'ask_admin')
def handle_ask_admin(c):
    bot.answer_callback_query(c.id)
    bot.send_message(c.message.chat.id, "✍️ Savolingizni shu yerga yozing (matn, rasm yoki ovozli xabar). "
                     "Admin javobi ham shu chatga keladi.")


# ===================== USTALAR: qidiruv, savat, buyurtmalar tarixi, nasiya =====================
SEARCH_LIMIT = 8
CART_MAX_ITEMS = 30          # inline tugmalar soni Telegram chegarasidan oshmasin (har qatorda 3 ta)
STATUS_ICON = {"yangi": "🆕", "chek": "📷", "tasdiqlandi": "✅", "yuborildi": "🚚", "yetkazildi": "📦", "bekor": "❌"}
DELIVERY_CODES = {"o": "Olib ketish", "t": "Taksi", "b": "BTS"}

def fmt_date(ms):
    """Toshkent vaqti (UTC+5)."""
    return time.strftime("%d.%m %H:%M", time.gmtime(int(ms or 0) / 1000 + 5 * 3600))

def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").lower()).strip()

def search_catalog(q, catalog=None):
    """Brend, model va sifat bo'yicha qidiradi: hamma so'z topilsa yoki bo'shliqsiz yozilgani mos kelsa (note8 = NOTE 8)."""
    q = _norm(q)
    qn = q.replace(" ", "")
    if len(qn) < 2:
        return []
    words = q.split()
    out = []
    for p in (catalog or get_catalog()).values():
        hay = _norm(f"{p.get('brand', '')} {p.get('name', '')} {p.get('type', '')}")
        if all(w in hay for w in words) or qn in hay.replace(" ", ""):
            out.append(p)
    out.sort(key=lambda p: (int(p.get("stock", 0) or 0) <= 0, len(str(p.get("name", ""))),
                            int(p["id"]) if str(p["id"]).isdigit() else 0))
    return out

def _plabel(p):
    return item_label({"n": p.get("name", ""), "b": p.get("brand", ""), "ty": p.get("type", "")})

def send_search(chat_id, text):
    """Topilgan modellarni narx va qoldig'i bilan yuboradi. Hech narsa topilmasa False."""
    res = search_catalog(text)
    if not res:
        return False
    shown = res[:SEARCH_LIMIT]
    lines, kb = [], InlineKeyboardMarkup(row_width=1)
    for i, p in enumerate(shown, 1):
        st = int(p.get("stock", 0) or 0)
        lines.append(f"<b>{i}.</b> {h(_plabel(p))}\n     💰 <b>{money(p.get('retail'))} so'm</b> · "
                     + (f"✅ {st} ta bor" if st > 0 else "❌ tugagan"))
        if st > 0:
            kb.add(InlineKeyboardButton(f"➕ {i}. Savatga 1 ta · {money(p.get('retail'))}", callback_data=f"ca:{p['id']}"))
        else:
            kb.add(InlineKeyboardButton(f"🔔 {i}. Kelganda xabar berish", callback_data=f"nw:{p['id']}"))
    kb.add(InlineKeyboardButton("🛒 Savatni ko'rish", callback_data="cv"))
    more = f"\n\n<i>Yana {len(res) - len(shown)} ta topildi: aniqroq yozing.</i>" if len(res) > len(shown) else ""
    bot.send_message(int(chat_id), f"🔎 <b>«{h(text[:40])}»</b> bo'yicha:\n\n" + "\n".join(lines) + more,
                     parse_mode="HTML", reply_markup=kb)
    return True


# ---- Savat (chatda buyurtma): {mahsulot ID: soni} ----
def cart_get(cid):
    c = store_get("cart", str(cid))
    out = {}
    for k, v in (c.items() if isinstance(c, dict) else []):
        try:
            if int(v) > 0:
                out[str(k)] = int(v)
        except (TypeError, ValueError):
            pass
    return out

def cart_save(cid, c):
    store_set("cart", str(cid), {k: v for k, v in c.items() if v > 0})

def cart_change(cid, pid, delta, catalog=None):
    """Savatdagi sonni o'zgartiradi (ombordagidan oshmaydi). (yangi son, ogohlantirish yoki None) qaytaradi."""
    pid = str(pid)
    p = (catalog or get_catalog()).get(pid)
    c = cart_get(cid)
    cur = c.get(pid, 0)
    if not p:
        c.pop(pid, None); cart_save(cid, c)
        return 0, "Bu model endi sotuvda yo'q"
    st = int(p.get("stock", 0) or 0)
    new = max(0, min(cur + int(delta), st, MAX_QTY_PER_ITEM))
    if delta > 0 and new <= cur:
        return cur, (f"Omborda faqat {st} ta bor" if st else "Omborda qolmagan")
    if delta > 0 and pid not in c and len(c) >= CART_MAX_ITEMS:
        return cur, f"Savatga {CART_MAX_ITEMS} xildan ko'p model sig'maydi"
    if new:
        c[pid] = new
    else:
        c.pop(pid, None)
    cart_save(cid, c)
    return new, None

def cart_items(cid, catalog=None):
    catalog = catalog or get_catalog()
    items = []
    for pid, q in cart_get(cid).items():
        p = catalog.get(pid)
        if p:
            items.append({"id": pid, "n": p["name"], "b": p.get("brand", ""), "ty": p.get("type", ""),
                          "aq": q, "p": int(p.get("retail") or 0)})
    return items

def cart_view(cid):
    items = cart_items(cid)
    if not items:
        return "🛒 <b>Savatingiz bo'sh.</b>\n\n" + SEARCH_HINT, None
    kb = InlineKeyboardMarkup()
    for i, it in enumerate(items, 1):
        kb.row(InlineKeyboardButton("➖", callback_data=f"cm:{it['id']}"),
               InlineKeyboardButton(f"{i}. {_short_model(it)[:20]} ×{it['aq']}", callback_data="noop"),
               InlineKeyboardButton("➕", callback_data=f"cp:{it['id']}"))
    kb.row(InlineKeyboardButton("🗑 Tozalash", callback_data="cc"),
           InlineKeyboardButton("✅ Buyurtma berish", callback_data="co"))
    return f"🛒 <b>SAVAT</b>\n{receipt(items, budget=3000)}\n<i>Sonini ➖ / ➕ bilan o'zgartiring.</i>", kb

def _edit(c, text, kb):
    try:
        bot.edit_message_text(text, c.message.chat.id, c.message.message_id, parse_mode="HTML", reply_markup=kb)
    except Exception:
        log.warning("edit_message_text (o'zgarmagan bo'lishi mumkin)")


@bot.callback_query_handler(func=lambda c: c.data == 'noop')
def handle_noop(c):
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith('ca:'))
def handle_cart_add(c):
    new, warn = cart_change(c.from_user.id, c.data[3:], 1)
    total = sum(cart_get(c.from_user.id).values())
    bot.answer_callback_query(c.id, warn or f"✅ Savatda: shu modeldan {new} ta, jami {total} ta", show_alert=bool(warn))

@bot.callback_query_handler(func=lambda c: c.data.startswith('nw:'))
def handle_notify_me(c):
    names = save_watch_request(str(c.from_user.id), [c.data[3:]])
    bot.answer_callback_query(c.id, "🔔 Omborga kelishi bilan xabar beramiz" if names else "Bu model hozir omborda bor, savatga qo'shing",
                              show_alert=not names)

@bot.callback_query_handler(func=lambda c: c.data == 'cv')
def handle_cart_show(c):
    bot.answer_callback_query(c.id)
    txt, kb = cart_view(c.from_user.id)
    bot.send_message(c.message.chat.id, txt, parse_mode="HTML", reply_markup=kb)

@bot.callback_query_handler(func=lambda c: c.data in ('cc', 'cb') or c.data.startswith(('cp:', 'cm:')))
def handle_cart_edit(c):
    cid = c.from_user.id
    warn = None
    if c.data == 'cc':
        cart_save(cid, {})
    elif c.data != 'cb':
        _, warn = cart_change(cid, c.data[3:], 1 if c.data.startswith('cp:') else -1)
    bot.answer_callback_query(c.id, warn or "", show_alert=bool(warn))
    _edit(c, *cart_view(cid))

@bot.callback_query_handler(func=lambda c: c.data == 'co')
def handle_checkout(c):
    cid = str(c.from_user.id)
    if not cart_get(cid):
        bot.answer_callback_query(c.id, "Savat bo'sh", show_alert=True)
        return _edit(c, *cart_view(cid))
    u = get_user(cid)
    if not u.get("phone"):
        bot.answer_callback_query(c.id)
        bot.send_message(c.message.chat.id, "📞 Buyurtma uchun avval telefon raqamingizni yuboring 👇", reply_markup=contact_kb())
        return
    bot.answer_callback_query(c.id)
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("🚶 O'zim olib ketaman", callback_data="cd:o"),
           InlineKeyboardButton("🚕 Taksi bilan", callback_data="cd:t"),
           InlineKeyboardButton("📦 BTS pochta (viloyatga)", callback_data="cd:b"),
           InlineKeyboardButton("⬅️ Savatga qaytish", callback_data="cb"))
    _edit(c, f"🚚 <b>Qanday yetkazamiz?</b>\n📍 Manzil: {h(u.get('shop') or 'kiritilmagan')}", kb)

@bot.callback_query_handler(func=lambda c: c.data.startswith('cd:'))
def handle_checkout_delivery(c):
    cid = str(c.from_user.id)
    deliv = DELIVERY_CODES.get(c.data[3:])
    cart = cart_get(cid)
    if not deliv or not cart:
        bot.answer_callback_query(c.id, "Savat bo'sh yoki buyurtma allaqachon berilgan", show_alert=True)
        return
    cart_save(cid, {})   # ikki marta bosilsa ikkita buyurtma bo'lmasin
    bot.answer_callback_query(c.id, "Qabul qilinmoqda...")
    u = get_user(cid)
    body = {"n": (u.get("shop") or u.get("name") or c.from_user.first_name or "Usta")[:30], "d": deliv,
            "a": u.get("shop") or "", "i": [[pid, q] for pid, q in cart.items()]}
    fake = types.SimpleNamespace(
        chat=types.SimpleNamespace(id=int(cid)),
        from_user=types.SimpleNamespace(id=int(cid), first_name=c.from_user.first_name,
                                        last_name=c.from_user.last_name, username=c.from_user.username),
        web_app_data=types.SimpleNamespace(data=json.dumps(body)))
    order = process_order(fake, src="chat")
    if not order:
        cart_save(cid, cart)
        return _edit(c, "⚠️ Buyurtma qabul qilinmadi. Savatingiz saqlandi, qayta urinib ko'ring.", None)
    _edit(c, f"✅ <b>Buyurtma #{h(order['id'])} qabul qilindi.</b> Chek pastda 👇", None)


# ---- Buyurtmalar tarixi va takroriy buyurtma ----
def user_orders(cid):
    out = [o for o in store_all("orders2").values() if isinstance(o, dict) and str(o.get("cid")) == str(cid) and o.get("id")]
    out.sort(key=lambda o: o.get("created", 0), reverse=True)
    return out

def show_orders(chat_id):
    orders = user_orders(chat_id)[:8]
    if not orders:
        return bot.send_message(int(chat_id), "📋 Hali buyurtma bermagansiz.\n\n" + SEARCH_HINT, parse_mode="HTML")
    lines, kb = [], InlineKeyboardMarkup(row_width=1)
    for o in orders:
        s_tot, q_tot = order_summary(o)
        st = o.get("status", "yangi")
        nas = " · 📒 nasiya" if o.get("nasiya") and not o.get("nasiya_off") else ""
        lines.append(f"{STATUS_ICON.get(st, '•')} <b>#{h(o['id'])}</b> · {fmt_date(o.get('created'))}\n"
                     f"     {q_tot} ta · {money(s_tot)} so'm · {h(STATUSES.get(st, st))}{nas}")
    for o in orders[:5]:
        kb.add(InlineKeyboardButton(f"🔁 #{o['id']} ni qayta buyurtma qilish", callback_data=f"rp:{o['id']}"))
    bot.send_message(int(chat_id), "📋 <b>OXIRGI BUYURTMALARINGIZ</b>\n\n" + "\n".join(lines),
                     parse_mode="HTML", reply_markup=kb)

@bot.callback_query_handler(func=lambda c: c.data.startswith('rp:'))
def handle_repeat(c):
    cid = str(c.from_user.id)
    o = get_order(c.data[3:])
    if not o or str(o.get("cid")) != cid:
        return bot.answer_callback_query(c.id, "Buyurtma topilmadi", show_alert=True)
    catalog = get_catalog()
    short = []
    for it in o.get("items", []):
        want = int(it.get("aq") or it.get("oq") or 0)
        if want <= 0:
            continue
        have = cart_get(cid).get(str(it["id"]), 0)
        new, _ = cart_change(cid, it["id"], want, catalog)
        if new - have < want:
            short.append(f"• {h(item_label(it, 30))}: {new - have}/{want} ta")
    bot.answer_callback_query(c.id, "Savatga qo'shildi")
    if short:
        bot.send_message(c.message.chat.id, "⚠️ <b>Omborda yetmadi:</b>\n" + "\n".join(short[:15]), parse_mode="HTML")
    txt, kb = cart_view(cid)
    bot.send_message(c.message.chat.id, txt, parse_mode="HTML", reply_markup=kb)


# ---- Nasiya: usta uchun ko'rinish, admin uchun buyruqlar ----
def show_debt(chat_id):
    d = debt_get(chat_id)
    bal, logs = int(d.get("bal", 0) or 0), d.get("log") or []
    if bal == 0 and not logs:
        return bot.send_message(int(chat_id), "💳 Qarzingiz yo'q.\n\n<i>Nasiyaga olish uchun buyurtmadan keyin admin bilan kelishing.</i>",
                                parse_mode="HTML")
    head = (f"💳 <b>NASIYA</b>\nUmumiy qarz: <b>{money(bal)} so'm</b>" if bal >= 0
            else f"💳 <b>NASIYA</b>\nQarz yo'q. Oldindan to'lov: <b>{money(-bal)} so'm</b>")
    rows = [f"{fmt_date(x.get('t'))} {'+' if int(x.get('d', 0)) > 0 else '−'}{money(abs(int(x.get('d', 0))))} {x.get('note', '')}"
            for x in reversed(logs[-10:])]
    bot.send_message(int(chat_id), head + ("\n\n<b>Oxirgi harakatlar:</b>\n<pre>" + h("\n".join(rows)) + "</pre>" if rows else ""),
                     parse_mode="HTML", reply_markup=admin_contact_kb())

def find_usta(arg):
    """Usta chat ID si: Telegram ID, buyurtma raqami (E1005) yoki telefon (oxirgi 9 raqam)."""
    arg = str(arg or "").strip()
    if re.fullmatch(r"[Ee]\d+", arg):
        o = get_order(arg.upper())
        return str(o["cid"]) if o else None
    digits = re.sub(r"\D", "", arg)
    if not digits:
        return None
    users = store_all("users")
    if digits in users:
        return digits
    if len(digits) >= 9:
        for k, u in users.items():
            if isinstance(u, dict) and re.sub(r"\D", "", str(u.get("phone") or "")).endswith(digits[-9:]):
                return str(k)
    return digits if len(digits) >= 5 and digits in store_all("debt") else None

def _usta_name(cid):
    u = get_user(cid)
    return f"{user_link(cid, u.get('name') or 'Usta')}" + (f" ({h(u.get('shop'))})" if u.get("shop") else "")

def _debt_cmd(m, sign):
    parts = (m.text or "").split(maxsplit=3)
    usage = ("Yozilishi: <code>/tolov &lt;usta&gt; &lt;summa&gt; [izoh]</code>" if sign < 0 else
             "Yozilishi: <code>/qarzga &lt;usta&gt; &lt;summa&gt; [izoh]</code>") + \
            "\nUsta: Telegram ID, telefon raqami yoki buyurtma raqami (E1005)."
    if len(parts) < 3:
        return bot.send_message(m.chat.id, usage, parse_mode="HTML")
    cid = find_usta(parts[1])
    amount = int(re.sub(r"\D", "", parts[2]) or 0)
    if not cid or amount <= 0:
        return bot.send_message(m.chat.id, "⚠️ Usta yoki summa topilmadi.\n" + usage, parse_mode="HTML")
    note = parts[3][:80] if len(parts) > 3 else ("To'lov" if sign < 0 else "Qo'lda yozildi")
    bal = debt_add(cid, sign * amount, note)
    verb = "💵 To'lov yozildi" if sign < 0 else "📒 Qarz yozildi"
    bot.send_message(m.chat.id, f"{verb}: <b>{money(amount)} so'm</b>\n👤 {_usta_name(cid)}\n💳 Qolgan qarz: <b>{money(bal)} so'm</b>",
                     parse_mode="HTML")
    msg = (f"✅ To'lovingiz qabul qilindi: <b>{money(amount)} so'm</b>" if sign < 0
           else f"📒 Nasiyaga yozildi: <b>{money(amount)} so'm</b> ({h(note)})")
    safe_send(cid, f"{msg}\n💳 Umumiy qarz: <b>{money(bal)} so'm</b>", parse_mode="HTML")

@bot.message_handler(commands=['tolov'])
def handle_payment_cmd(m):
    if is_admin(m.chat.id):
        _debt_cmd(m, -1)

@bot.message_handler(commands=['qarzga'])
def handle_add_debt_cmd(m):
    if is_admin(m.chat.id):
        _debt_cmd(m, 1)

@bot.message_handler(commands=['qarzlar'])
def handle_debtors(m):
    if not is_admin(m.chat.id):
        return
    rows = sorted(((k, int(v.get("bal", 0) or 0)) for k, v in store_all("debt").items() if isinstance(v, dict)),
                  key=lambda x: -x[1])
    rows = [r for r in rows if r[1] > 0]
    if not rows:
        return bot.send_message(m.chat.id, "📒 Hech kimda qarz yo'q.")
    lines = [f"{i}. {_usta_name(k)} — <b>{money(b)}</b> · <code>{h(k)}</code>" for i, (k, b) in enumerate(rows[:40], 1)]
    bot.send_message(m.chat.id, f"📒 <b>QARZDORLAR</b> ({len(rows)} ta)\nJami: <b>{money(sum(b for _, b in rows))} so'm</b>\n\n"
                     + "\n".join(lines) + "\n\n💵 To'lov: <code>/tolov ID summa</code>", parse_mode="HTML")

@bot.callback_query_handler(func=lambda c: c.data.startswith('nas:'))
@admin_only
def handle_nasiya(c):
    p = get_payload(c.data[4:])
    if not p or not p.get("id"):
        return bot.answer_callback_query(c.id, "Buyurtma topilmadi.", show_alert=True)
    if p.get("nasiya"):
        return bot.answer_callback_query(c.id, "Bu buyurtma allaqachon nasiyaga yozilgan.", show_alert=True)
    if p.get("status") == "bekor":
        return bot.answer_callback_query(c.id, "Buyurtma bekor qilingan.", show_alert=True)
    amt, _ = order_summary(p)
    p.update(nasiya=True, nasiya_sum=amt, nasiya_off=False)
    bal = debt_add(p["cid"], amt, f"#{p['id']} nasiya")
    set_status(p, "tasdiqlandi", note=f"Nasiyaga: {money(amt)} so'm", by="admin")
    safe_send(p["cid"], f"🧾 <b>CHEK № {h(p['id'])}</b>\n✅ Tasdiqlandi, nasiyaga yozildi: <b>{money(amt)} so'm</b>\n"
                        f"💳 Umumiy qarzingiz: <b>{money(bal)} so'm</b>", parse_mode="HTML")
    bot.answer_callback_query(c.id, f"Nasiyaga yozildi. Umumiy qarz: {money(bal)} so'm", show_alert=True)
    try: bot.edit_message_reply_markup(c.message.chat.id, c.message.message_id, reply_markup=None)
    except Exception: pass


# ---- Matnli xabarlar: ro'yxatdan o'tish, menyu tugmalari, qidiruv ----
MENU_BUTTONS = {BTN_CART, BTN_ORDERS, BTN_DEBT, BTN_ASK}

def _is_usta_text(m):
    return getattr(m.chat, "type", "private") == "private" and not (m.text or "").startswith("/")

@bot.message_handler(func=_is_usta_text, content_types=['text'])
def handle_usta_text(m):
    cid = str(m.chat.id)
    t = (m.text or "").strip()
    u = get_user(cid)
    if u.get("step") == "shop" and t not in MENU_BUTTONS:
        if len(t) < 3:
            return bot.send_message(m.chat.id, SHOP_ASK, parse_mode="HTML")
        u["shop"] = t[:80]
        u.pop("step", None)
        store_set("users", cid, u)
        bot.send_message(m.chat.id, f"✅ Saqlandi: <b>{h(u['shop'])}</b>\n\n{SEARCH_HINT}", parse_mode="HTML", reply_markup=main_kb())
        notify_admin(f"🆕 <b>Yangi usta ro'yxatdan o'tdi</b>\n"
                     f"{contact_line(cid, m.from_user.first_name, m.from_user.username, u.get('phone'))}\n🏪 {h(u['shop'])}")
        return
    if t == BTN_CART:
        txt, kb = cart_view(cid)
        return bot.send_message(m.chat.id, txt, parse_mode="HTML", reply_markup=kb)
    if t == BTN_ORDERS:
        return show_orders(cid)
    if t == BTN_DEBT:
        return show_debt(cid)
    if t == BTN_ASK:
        u["step"] = "ask"
        store_set("users", cid, u)
        return bot.send_message(m.chat.id, "✍️ Savolingizni yozing (matn, rasm yoki ovozli xabar). Admin javobi shu chatga keladi.")
    if u.get("step") == "ask":
        u.pop("step", None)
        store_set("users", cid, u)
        return handle_customer_question(m)
    if send_search(cid, t):
        return
    if is_admin(cid):
        return bot.send_message(m.chat.id, f"🔎 «{h(t[:40])}» bo'yicha model topilmadi.", parse_mode="HTML")
    bot.send_message(m.chat.id, f"🔎 «{h(t[:40])}» bo'yicha model topilmadi. Xabaringizni adminga yubordim.", parse_mode="HTML")
    handle_customer_question(m)


def _is_customer_msg(m):
    if is_admin(m.chat.id) or getattr(m.chat, "type", "private") != "private":
        return False
    return not (m.content_type == 'text' and (m.text or "").startswith("/"))

@bot.message_handler(func=_is_customer_msg, content_types=[t for t in RELAY_TYPES if t != 'photo'])
def handle_customer_question(m):
    """Mijozning botga yozgan xabari hamma adminlarga boradi; admin reply qilsa, javob mijozga qaytadi."""
    if not contact_admins():
        return
    cid = str(m.chat.id)
    u = get_user(cid)
    if u.get("step") == "ask":
        u.pop("step", None)
        store_set("users", cid, u)
    head = (f"💬 <b>USTADAN XABAR</b>\n🏪 {h(u.get('shop') or '-')}\n{contact_line(cid, m.from_user.first_name, m.from_user.username, u.get('phone'))}\n"
            f"<i>Javob berish uchun pastdagi xabarga reply qiling.</i>")
    sent = 0
    for aid in contact_admins():
        try:
            bot.send_message(aid, head, parse_mode="HTML")
            msg = bot.copy_message(aid, m.chat.id, m.message_id)
            store_set("relay", f"{aid}:{msg.message_id}", cid)
            sent += 1
        except Exception:
            log.exception("question -> %s", aid)
    bot.reply_to(m, "✅ Xabaringiz adminga yuborildi, javob shu yerga keladi." if sent
                 else "⚠️ Hozir adminga yetkazib bo'lmadi, birozdan keyin qayta yozing.")


@bot.message_handler(commands=['panel'])
def handle_panel(m):
    if not is_admin(m.chat.id):
        return
    url = f"{PUBLIC_URL}/admin?k={make_admin_token()}"
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("📊 Admin panelni ochish", web_app=WebAppInfo(url=url)))
    bot.send_message(m.chat.id,
        "📊 <b>Admin panel</b>\nTugma orqali Telegram ichida oching.\n\n"
        f"Kompyuterda ochish uchun havola (30 kun amal qiladi, hech kimga bermang):\n<code>{h(url)}</code>",
        reply_markup=kb, parse_mode="HTML")

def public_catalog():
    cat = get_catalog()
    items = sorted(cat.values(), key=lambda p: (-int(p.get("stock", 0) > 0), int(p["id"]) if str(p["id"]).isdigit() else 0))
    resp = jsonify({"products": [{k: p.get(k) for k in ("id", "brand", "type", "name", "retail", "stock", "img") if k != "img" or p.get("img")} for p in items],
                    "now": now_ms()})
    # Eski narx qolib ketmasin: CDN atigi 5 soniya saqlaydi, eskisini "stale" qilib bermaydi
    resp.headers["Cache-Control"] = "public, max-age=0, s-maxage=5, must-revalidate"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


def _int_or_none(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def admin_api():
    tok = request.headers.get("X-Admin-Token", "")
    if not check_admin_token(tok):
        return jsonify({"error": "Kirish muddati tugagan. Botga /panel yozib, yangi havola oling."}), 401
    action = request.args.get("admin")
    if action == "data" and request.method == "GET":
        orders = [o for o in store_all("orders2").values() if isinstance(o, dict) and o.get("id")]
        orders.sort(key=lambda o: o.get("created", 0), reverse=True)
        cat = None
        for o in orders:
            cat = enrich_items(o, cat)
        users = store_all("users")
        debts = store_all("debt")
        customers = [{"cid": str(k), **v, "debt": int((debts.get(str(k)) or {}).get("bal", 0) or 0)}
                     for k, v in users.items() if isinstance(v, dict)]
        return jsonify({"orders": orders, "customers": customers, "statuses": STATUSES, "now": now_ms(),
                        "persistent": bool(REDIS_URL)})
    if action == "catalog" and request.method == "GET":
        cat = get_catalog(include_hidden=True)
        return jsonify({"products": sorted(cat.values(), key=lambda p: int(p["id"]) if str(p["id"]).isdigit() else 0)})
    if action == "img_upload" and request.method == "POST":
        body = request.get_json(silent=True) or {}
        mm = re.match(r"^data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\s]+)$", str(body.get("data") or ""))
        if not mm:
            return jsonify({"error": "Rasm fayli kerak (JPG, PNG yoki WEBP)."}), 400
        try:
            raw = base64.b64decode(re.sub(r"\s", "", mm.group(2)), validate=True)
        except Exception:
            return jsonify({"error": "Rasmni o'qib bo'lmadi."}), 400
        if len(raw) > 3_500_000:
            return jsonify({"error": "Rasm juda katta: 3 MB gacha bo'lsin."}), 400
        fid = upload_photo_bytes(raw, "tovar." + ("png" if mm.group(1) == "png" else "jpg"))
        if not fid:
            return jsonify({"error": "Rasm yuklanmadi: Telegram bilan aloqa uzildi. Bir ozdan keyin qayta urinib ko'ring; takrorlansa, botga admin /start bosganini tekshiring."}), 502
        return jsonify({"ok": True, "url": img_url(fid)})
    if action == "catalog_save" and request.method == "POST":
        body = request.get_json(silent=True) or {}
        cat = get_catalog(include_hidden=True)
        changed, stock_set, errors = {}, {}, []
        for ch in (body.get("changes") or [])[:1000]:
            pid = str(ch.get("id", "")).strip()
            is_new = pid == "" or pid == "new"
            if is_new:
                nums = [int(k) for k in cat if str(k).isdigit()] + [int(k) for k in changed if str(k).isdigit()]
                pid = str(max(nums or [0]) + 1)
                base = {"brand": "", "type": "", "name": "", "retail": 0, "active": True}
            elif pid in cat:
                base = {k: cat[pid].get(k) for k in PRODUCT_FIELDS}
            else:
                errors.append(f"{pid}: topilmadi"); continue
            for k in ("brand", "type", "name"):
                if k in ch: base[k] = str(ch[k]).strip()[:200]
            if "img" in ch:
                img = str(ch["img"] or "").strip()
                if img and not IMG_RE.match(img):
                    errors.append(f"{base.get('name') or pid}: rasm havolasi https:// bilan boshlanishi kerak"); continue
                base["img"] = img
            for k in ("retail",):
                if k in ch:
                    v = _int_or_none(ch[k])
                    if v is None or v < 0: errors.append(f"{base.get('name') or pid}: narx noto'g'ri"); break
                    base[k] = v
            else:
                if "active" in ch: base["active"] = bool(ch["active"])
                if not base.get("name") or not base.get("brand"):
                    errors.append(f"{pid}: nom va brend kerak"); continue
                changed[pid] = base
                if "stock" in ch:
                    v = _int_or_none(ch["stock"])
                    if v is None or v < 0: errors.append(f"{base['name']}: qoldiq noto'g'ri"); continue
                    stock_set[pid] = v
        if errors:
            return jsonify({"error": "Saqlanmadi: " + "; ".join(errors[:5])}), 400
        restocked = [pid for pid, v in stock_set.items()
                     if v > 0 and int((cat.get(pid) or {}).get("stock", 0) or 0) <= 0
                     and changed.get(pid, {}).get("active", True) is not False]
        # yashirilgan mahsulot qayta yoqilganda ham xabar beriladi
        restocked += [pid for pid, b in changed.items()
                      if b.get("active") is not False and (cat.get(pid) or {}).get("active") is False
                      and stock_set.get(pid, int((cat.get(pid) or {}).get("stock", 0) or 0)) > 0 and pid not in restocked]
        _set_many("catalog", changed)
        _set_many("stock", stock_set)
        if restocked:
            try:
                notify_restock(restocked)
            except Exception:
                log.exception("notify_restock")
        log.info("Katalog yangilandi: %d mahsulot, %d qoldiq", len(changed), len(stock_set))
        return jsonify({"ok": True, "saved": len(changed), "products": list(get_catalog(include_hidden=True).values())})
    if action == "update" and request.method == "POST":
        body = request.get_json(silent=True) or {}
        p = get_order(str(body.get("id", "")))
        if not p:
            return jsonify({"error": "Buyurtma topilmadi"}), 404
        if "note" in body:
            p["note"] = str(body["note"])[:500]
            save_order(p["cid"], p)
        st = body.get("status")
        if st and st != p.get("status"):
            if st not in STATUSES:
                return jsonify({"error": "Noto'g'ri holat"}), 400
            set_status(p, st, by="panel")
            if body.get("notify") and st in STATUS_CUSTOMER_MSG:
                safe_send(p["cid"], STATUS_CUSTOMER_MSG[st].format(id=h(p["id"])), parse_mode="HTML")
        return jsonify({"ok": True, "order": p})
    return jsonify({"error": "Noma'lum so'rov"}), 400


# ===================== ILOVA (APK): Telegram orqali kirish, buyurtma va tarix =====================
APP_LOGIN_TTL = 600            # kirish kodi 10 daqiqa amal qiladi
APP_TOKEN_DAYS = 180
_bot_username = os.environ.get("BOT_USERNAME", "").lstrip("@").strip()

def bot_username():
    global _bot_username
    if not _bot_username:
        _bot_username = bot.get_me().username or ""
    return _bot_username

def make_app_token(cid, days=APP_TOKEN_DAYS):
    exp = int(time.time()) + days * 86400
    sig = hmac.new(_panel_key(), f"app:{cid}:{exp}".encode(), hashlib.sha256).hexdigest()[:40]
    return f"{cid}.{exp}.{sig}"

def check_app_token(tok):
    """To'g'ri bo'lsa mijozning chat ID sini, aks holda None qaytaradi."""
    try:
        cid, exp, sig = str(tok).split(".")
        good = hmac.new(_panel_key(), f"app:{int(cid)}:{int(exp)}".encode(), hashlib.sha256).hexdigest()[:40]
        return cid if int(exp) > time.time() and hmac.compare_digest(sig, good) else None
    except Exception:
        return None

def _sha(v):
    return hashlib.sha256(str(v).encode()).hexdigest()

def _login_get(code):
    rec = store_get("applogin", code) if re.fullmatch(r"[A-Za-z0-9_-]{8,32}", str(code or "")) else None
    if not isinstance(rec, dict) or now_ms() - int(rec.get("t", 0)) > APP_LOGIN_TTL * 1000:
        return None
    return rec

def _login_del(code):
    try:
        if REDIS_URL:
            _redis("HDEL", "applogin", str(code))
        else:
            data = _file_load("applogin"); data.pop(str(code), None); _file_save("applogin", data)
    except Exception:
        log.exception("applogin del")

def ask_app_login(m, code):
    """Ilovadagi «Telegram orqali kirish» tugmasidan kelgan mijoz: kirishni o'zi tasdiqlashi kerak."""
    if not _login_get(code):
        bot.send_message(m.chat.id, "⚠️ Kirish havolasi eskirgan. Ilovada «Telegram orqali kirish» tugmasini qayta bosing.")
        return
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("✅ Ha, ilovaga kiraman", callback_data=f"applogin:{code}"))
    bot.send_message(m.chat.id,
        "📱 <b>Reboss Market ilovasiga kirish</b>\n\n"
        "Ilovada kirish tugmasini <b>o'zingiz</b> bosgan bo'lsangiz, pastdagi tugma bilan tasdiqlang.\n\n"
        "⚠️ Bu havolani sizga boshqa birov yuborgan bo'lsa, <b>bosmang</b>: u sizning nomingizdan buyurtma bera oladi.",
        reply_markup=kb, parse_mode="HTML")

@bot.callback_query_handler(func=lambda c: c.data.startswith('applogin:'))
def handle_app_login(c):
    code = c.data.split(':', 1)[1]
    rec = _login_get(code)
    try: bot.edit_message_reply_markup(c.message.chat.id, c.message.message_id, reply_markup=None)
    except Exception: pass
    if not rec or rec.get("cid"):
        bot.answer_callback_query(c.id, "Havola eskirgan. Ilovada qayta urinib ko'ring.", show_alert=True)
        return
    rec["cid"] = str(c.from_user.id)
    store_set("applogin", code, rec)
    user = get_user(c.from_user.id)
    user.update({"name": c.from_user.first_name, "username": c.from_user.username})
    store_set("users", c.from_user.id, user)
    bot.answer_callback_query(c.id, "Tasdiqlandi")
    bot.send_message(c.message.chat.id, "✅ Tasdiqlandi. Endi <b>Reboss Market</b> ilovasiga qayting.", parse_mode="HTML")
    if not user.get("phone"):
        bot.send_message(c.message.chat.id, "📞 Buyurtmalaringiz bo'yicha bog'lanishimiz uchun telefon raqamingizni yuboring 👇",
                         reply_markup=contact_kb())

def _app_user(cid):
    u = get_user(cid)
    return {"name": u.get("name") or "", "phone": u.get("phone") or "", "role": u.get("role") or "",
            "shop": u.get("shop") or "", "debt": debt_balance(cid)}

TG_INIT_MAX_AGE = 7 * 86400

def check_tg_init(init_data):
    """Telegram Mini App initData imzosini tekshiradi (core.telegram.org/bots/webapps). To'g'ri bo'lsa foydalanuvchi dict."""
    from urllib.parse import parse_qsl
    try:
        pairs = dict(parse_qsl(str(init_data or ""), keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    got = pairs.pop("hash", "")
    if not got or not BOT_TOKEN:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    good = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, got):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", 0)) > TG_INIT_MAX_AGE:
            return None
        u = json.loads(pairs.get("user") or "{}")
        return u if isinstance(u, dict) and int(u.get("id", 0)) > 0 else None
    except (TypeError, ValueError):
        return None

def _app_order(o):
    enrich_items(o)
    return {"id": o.get("id"), "created": o.get("created"), "status": o.get("status"),
            "status_label": STATUSES.get(o.get("status"), o.get("status")),
            "total": sum(int(i.get("p", 0)) * int(i.get("rq", i.get("aq", 0)) or 0) for i in o.get("items", [])) or o.get("total", 0),
            "pt": o.get("pt"), "deliv": o.get("deliv"), "addr": o.get("addr"), "geo": o.get("geo"),
            "items": [{"id": i.get("id"), "n": i.get("l") or i.get("n"), "ty": i.get("ty"), "q": int(i.get("rq", i.get("aq", 0)) or 0),
                       "asked": i.get("asked"), "p": i.get("p")} for i in o.get("items", [])]}

def app_api():
    action = request.args.get("app")
    if action == "login_start" and request.method == "POST":
        try:
            name = bot_username()
        except Exception:
            log.exception("bot_username")
            name = ""
        if not name:
            return jsonify({"error": "Bot bilan aloqa yo'q. Birozdan keyin urinib ko'ring."}), 503
        pending = store_all("applogin")
        if len(pending) > 2000:   # eskirgan kodlarni tozalash
            for k, v in pending.items():
                if not isinstance(v, dict) or now_ms() - int(v.get("t", 0)) > APP_LOGIN_TTL * 1000:
                    _login_del(k)
        code, poll = secrets.token_urlsafe(9), secrets.token_urlsafe(24)
        store_set("applogin", code, {"t": now_ms(), "poll": _sha(poll), "cid": None})
        return jsonify({"code": code, "poll": poll, "url": f"https://t.me/{name}?start=app_{code}", "expires": APP_LOGIN_TTL})
    if action == "tg_login" and request.method == "POST":
        body = request.get_json(silent=True) or {}
        tu = check_tg_init(body.get("init"))
        if not tu:
            return jsonify({"error": "Telegram orqali kirib bo'lmadi. Do'konni botdan qayta oching."}), 401
        cid = str(int(tu["id"]))
        u = get_user(cid)
        if not u.get("name") or u.get("username") != tu.get("username"):
            u.update({"name": u.get("name") or tu.get("first_name") or "", "username": tu.get("username")})
            store_set("users", cid, u)
        return jsonify({"token": make_app_token(cid), "user": _app_user(cid)})
    if action == "login_check" and request.method == "POST":
        body = request.get_json(silent=True) or {}
        code = str(body.get("code", ""))
        rec = _login_get(code)
        if not rec or not hmac.compare_digest(rec.get("poll", ""), _sha(body.get("poll", ""))):
            return jsonify({"error": "Kirish muddati tugadi. Qayta urinib ko'ring."}), 410
        if not rec.get("cid"):
            return jsonify({"pending": True})
        _login_del(code)
        return jsonify({"token": make_app_token(rec["cid"]), "user": _app_user(rec["cid"])})

    cid = check_app_token(request.headers.get("X-App-Token", ""))
    if not cid:
        return jsonify({"error": "Qaytadan kiring."}), 401
    if action == "me" and request.method == "GET":
        orders = [o for o in store_all("orders2").values() if isinstance(o, dict) and str(o.get("cid")) == cid]
        orders.sort(key=lambda o: o.get("created", 0), reverse=True)
        return jsonify({"user": _app_user(cid), "orders": [_app_order(o) for o in orders[:30]]})
    if action == "order" and request.method == "POST":
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "Buyurtmani o'qib bo'lmadi."}), 400
        u = get_user(cid)
        fake = types.SimpleNamespace(
            chat=types.SimpleNamespace(id=int(cid)),
            from_user=types.SimpleNamespace(id=int(cid), first_name=u.get("name"), last_name=None, username=u.get("username")),
            web_app_data=types.SimpleNamespace(data=json.dumps(body)))
        order = process_order(fake, src="app")
        if not order:
            return jsonify({"error": "Buyurtma qabul qilinmadi: tanlangan tovarlar omborda qolmagan bo'lishi mumkin. Katalogni yangilab, qayta urinib ko'ring."}), 409
        return jsonify({"ok": True, "order": _app_order(order), "need_phone": not order.get("phone")})
    return jsonify({"error": "Noma'lum so'rov"}), 400


# ===================== WEBHOOK =====================
@app.route('/', defaults={'path': ''}, methods=['POST', 'GET'])
@app.route('/<path:path>', methods=['POST', 'GET'])
def webhook(path):
    if "img" in request.args and request.method == "GET":
        return serve_img(request.args.get("img", ""))
    if "catalog" in request.args and request.method == "GET":
        return public_catalog()
    if "admin" in request.args:
        return admin_api()
    if "app" in request.args:
        return app_api()
    if request.method == 'GET':
        if "ulash" in request.args or path.rstrip("/").endswith("ulash"):
            return do_ulash()
        return "✅ Reboss Market bot ishlayapti.", 200
    token = request.headers.get('X-Telegram-Bot-Api-Secret-Token', '')
    if not WEBHOOK_SECRET or not hmac.compare_digest(token, WEBHOOK_SECRET):
        return "Forbidden", 403
    if not (request.headers.get('content-type') or '').startswith('application/json'):
        return "Bad request", 400
    try:
        bot.process_new_updates([telebot.types.Update.de_json(request.get_data().decode('utf-8'))])
    except Exception:
        log.exception("process update")
    return jsonify({"status": "ok"}), 200
