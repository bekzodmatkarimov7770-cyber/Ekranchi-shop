"""Ustalar uchun funksiyalar: ro'yxatdan o'tish, qidiruv, savat, buyurtmalar tarixi, nasiya."""
import types as t

USTA = 42
ADMIN = 777


def user(uid=USTA):
    return t.SimpleNamespace(id=uid, first_name="Ali", last_name=None, username="ali")


def text_msg(text, uid=USTA, mid=9):
    return t.SimpleNamespace(chat=t.SimpleNamespace(id=uid, type="private"), from_user=user(uid), text=text,
                             message_id=mid, content_type="text")


def cb(data, uid=USTA):
    return t.SimpleNamespace(id="c1", data=data, from_user=user(uid),
                             message=t.SimpleNamespace(chat=t.SimpleNamespace(id=uid), message_id=5))


def register(api, uid=USTA, shop="Mobil Servis, Urganch"):
    api.store_set("users", uid, {"phone": "+998901234567", "name": "Ali", "role": "Usta", "shop": shop})


def sent_texts(api):
    out = []
    for c in api.bot.send_message.call_args_list:
        out.append(str(c))
        kb = c.kwargs.get("reply_markup")
        if kb is not None and hasattr(kb, "to_json"):
            out.append(kb.to_json())
    return " ".join(out)


def first_in_stock(api):
    return next(p for p in api.get_catalog().values() if p["stock"] >= 10)


# ---- ro'yxatdan o'tish ----
def test_contact_then_workshop_name(api):
    m = t.SimpleNamespace(chat=t.SimpleNamespace(id=USTA), from_user=user(),
                          contact=t.SimpleNamespace(user_id=USTA, phone_number="998901234567"))
    api.handle_contact(m)
    assert api.get_user(USTA)["step"] == "shop"
    api.handle_usta_text(text_msg("Mobil Servis, Urganch"))
    u = api.get_user(USTA)
    assert u["shop"] == "Mobil Servis, Urganch" and "step" not in u and u["phone"] == "+998901234567"
    assert "Yangi usta" in sent_texts(api)   # adminga xabar


def test_contact_keeps_workshop(api):
    register(api)
    m = t.SimpleNamespace(chat=t.SimpleNamespace(id=USTA), from_user=user(),
                          contact=t.SimpleNamespace(user_id=USTA, phone_number="998907777777"))
    api.handle_contact(m)
    u = api.get_user(USTA)
    assert u["shop"] == "Mobil Servis, Urganch" and u["phone"] == "+998907777777" and "step" not in u


# ---- qidiruv ----
def test_search_finds_models_with_and_without_spaces(api):
    names = [p["name"] for p in api.search_catalog("s21 fe")]
    assert any(n.startswith("S21 FE") for n in names)
    assert any(p["name"] == "NOTE20 ULTRA" for p in api.search_catalog("note20 ultra"))
    assert any(p["name"] == "NOTE20 ULTRA" for p in api.search_catalog("samsung note20ultra"))
    assert api.search_catalog("a") == []


def test_search_puts_in_stock_first(api):
    pid = api.search_catalog("s21")[0]["id"]
    api.store_set("stock", pid, 0)
    res = api.search_catalog("s21")
    assert res[0]["id"] != pid and res[-1]["stock"] == 0 or all(p["stock"] == 0 for p in res)


def test_text_is_searched_and_unknown_goes_to_admin(api):
    register(api)
    api.handle_usta_text(text_msg("S21"))
    assert "S21" in sent_texts(api) and "ca:" in sent_texts(api)
    api.bot.copy_message.assert_not_called()
    api.handle_usta_text(text_msg("salom, akkumulyator bormi qwerty"))
    api.bot.copy_message.assert_called()   # savol adminga ketdi


def test_ask_admin_button(api):
    register(api)
    api.handle_usta_text(text_msg(api.BTN_ASK))
    assert api.get_user(USTA)["step"] == "ask"
    api.handle_usta_text(text_msg("A10"))   # qidirilmaydi, adminga boradi
    api.bot.copy_message.assert_called()
    assert "step" not in api.get_user(USTA)


# ---- savat va buyurtma ----
def test_cart_add_is_limited_by_stock(api):
    p = first_in_stock(api)
    api.store_set("stock", p["id"], 2)
    for _ in range(3):
        api.handle_cart_add(cb(f"ca:{p['id']}"))
    assert api.cart_get(USTA) == {p["id"]: 2}
    api.handle_cart_edit(cb(f"cm:{p['id']}"))
    assert api.cart_get(USTA) == {p["id"]: 1}
    api.handle_cart_edit(cb("cc"))
    assert api.cart_get(USTA) == {}


def test_checkout_without_phone_asks_contact(api):
    p = first_in_stock(api)
    api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_checkout(cb("co"))
    assert "telefon" in sent_texts(api)
    assert api.store_all("orders2") == {}


def test_checkout_creates_order_once(api):
    register(api)
    p = first_in_stock(api)
    for _ in range(3):
        api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_checkout(cb("co"))
    api.handle_checkout_delivery(cb("cd:o"))
    api.handle_checkout_delivery(cb("cd:o"))   # ikkinchi bosish yangi buyurtma qilmaydi
    orders = list(api.store_all("orders2").values())
    assert len(orders) == 1
    o = orders[0]
    assert o["deliv"] == "Olib ketish" and o["addr"] == "Mobil Servis, Urganch" and o["src"] == "chat"
    assert o["qty"] == 3 and o["total"] == 3 * p["retail"]
    assert api.cart_get(USTA) == {}


def test_orders_history_and_repeat(api):
    register(api)
    p = first_in_stock(api)
    api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_checkout_delivery(cb("cd:t"))
    oid = next(iter(api.store_all("orders2")))
    api.handle_usta_text(text_msg(api.BTN_ORDERS))
    assert f"#{oid}" in sent_texts(api) and f"rp:{oid}" in sent_texts(api)
    api.handle_repeat(cb(f"rp:{oid}"))
    assert api.cart_get(USTA) == {p["id"]: 2}


def test_cannot_repeat_someone_elses_order(api):
    register(api)
    p = first_in_stock(api)
    api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_checkout_delivery(cb("cd:b"))
    oid = next(iter(api.store_all("orders2")))
    api.handle_repeat(cb(f"rp:{oid}", uid=99))
    assert api.cart_get(99) == {}


# ---- nasiya ----
def make_order(api, qty=2):
    register(api)
    p = first_in_stock(api)
    for _ in range(qty):
        api.handle_cart_add(cb(f"ca:{p['id']}"))
    api.handle_checkout_delivery(cb("cd:o"))
    return next(iter(api.store_all("orders2").values())), p


def test_nasiya_button_adds_debt_once(api):
    o, p = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    assert api.debt_balance(USTA) == 2 * p["retail"]
    o = api.get_order(o["id"])
    assert o["status"] == "tasdiqlandi" and o["nasiya"]


def test_only_admin_can_give_nasiya(api):
    o, _ = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=USTA))
    assert api.debt_balance(USTA) == 0


def test_cancel_and_restore_nasiya_order(api):
    o, p = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    api.process_pay(cb(f"pay:{o['id']}:cancel", uid=ADMIN))
    assert api.debt_balance(USTA) == 0
    api.set_status(api.get_order(o["id"]), "tasdiqlandi", by="panel")
    assert api.debt_balance(USTA) == 2 * p["retail"]


def test_payment_and_manual_debt_commands(api):
    o, p = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    api.handle_payment_cmd(text_msg(f"/tolov {o['id']} 10000", uid=ADMIN))
    api.handle_payment_cmd(text_msg("/tolov +998901234567 5000 naqd", uid=ADMIN))   # telefon bo'yicha
    assert api.debt_balance(USTA) == 2 * p["retail"] - 15000
    api.handle_add_debt_cmd(text_msg(f"/qarzga {USTA} 1000 eski qarz", uid=ADMIN))
    assert api.debt_balance(USTA) == 2 * p["retail"] - 14000
    api.handle_payment_cmd(text_msg(f"/tolov {USTA} 1000", uid=USTA))   # usta o'zi yoza olmaydi
    assert api.debt_balance(USTA) == 2 * p["retail"] - 14000
    log = api.debt_get(USTA)["log"]
    assert [x["d"] for x in log] == [2 * p["retail"], -10000, -5000, 1000]


def test_find_usta_by_phone_id_and_order(api):
    o, _ = make_order(api)
    assert api.find_usta("+998 90 123-45-67") == str(USTA)
    assert api.find_usta(str(USTA)) == str(USTA)
    assert api.find_usta(o["id"].lower()) == str(USTA)
    assert api.find_usta("E99999") is None and api.find_usta("abc") is None


def test_debt_view_and_debtors_list(api):
    o, p = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    api.bot.send_message.reset_mock()
    api.handle_usta_text(text_msg(api.BTN_DEBT))
    assert api.money(2 * p["retail"]) in sent_texts(api)
    api.handle_debtors(text_msg("/qarzlar", uid=ADMIN))
    assert "QARZDORLAR" in sent_texts(api) and "Mobil Servis" in sent_texts(api)


def test_admin_panel_shows_debt_and_workshop(api, client):
    o, p = make_order(api)
    api.handle_nasiya(cb(f"nas:{o['id']}", uid=ADMIN))
    r = client.get("/api/index?admin=data", headers={"X-Admin-Token": api.make_admin_token()})
    c = next(x for x in r.get_json()["customers"] if x["cid"] == str(USTA))
    assert c["debt"] == 2 * p["retail"] and c["shop"] == "Mobil Servis, Urganch"
