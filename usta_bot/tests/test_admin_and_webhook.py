import time


def auth(api):
    return {"X-Admin-Token": api.make_admin_token()}


def test_admin_token(api):
    tok = api.make_admin_token()
    assert api.check_admin_token(tok)
    exp, sig = tok.split(".")
    assert not api.check_admin_token(f"{int(exp) + 1}.{sig}")          # muddatni o'zgartirib bo'lmaydi
    assert not api.check_admin_token(f"{exp}.{'0' * 40}")
    assert not api.check_admin_token(api.make_admin_token(days=-1))    # muddati o'tgan
    assert not api.check_admin_token("") and not api.check_admin_token("abc")


def test_admin_api_requires_token(client):
    assert client.get("/api/index?admin=data").status_code == 401
    assert client.get("/api/index?admin=data", headers={"X-Admin-Token": f"{int(time.time()) + 99}.bad"}).status_code == 401
    assert client.post("/api/index?admin=catalog_save", json={"changes": []}).status_code == 401


def test_admin_can_change_price_and_stock(api, client):
    pid = api.SEED_CATALOG[0]["id"]
    r = client.post("/api/index?admin=catalog_save", headers=auth(api),
                    json={"changes": [{"id": pid, "retail": 91000, "stock": 7}]})
    assert r.status_code == 200, r.get_json()
    p = api.get_catalog()[pid]
    assert (p["retail"], p["stock"]) == (91000, 7)
    assert "wholesale" not in p


def test_admin_save_rejects_bad_values(api, client):
    pid = api.SEED_CATALOG[0]["id"]
    before = api.get_catalog()[pid]
    for change in ({"id": pid, "retail": -5},
                   {"id": pid, "stock": -1},
                   {"id": pid, "img": "javascript:alert(1)"},
                   {"id": "yoq-id", "retail": 5}):
        r = client.post("/api/index?admin=catalog_save", headers=auth(api), json={"changes": [change]})
        assert r.status_code == 400, change
    assert api.get_catalog()[pid] == before


def test_admin_adds_new_product(api, client):
    r = client.post("/api/index?admin=catalog_save", headers=auth(api),
                    json={"changes": [{"id": "new", "brand": "Samsung", "type": "OLED", "name": "S99", "retail": 500000, "stock": 2}]})
    assert r.status_code == 200
    new = [p for p in api.get_catalog().values() if p["name"] == "S99"]
    assert len(new) == 1 and new[0]["stock"] == 2
    assert int(new[0]["id"]) > max(int(p["id"]) for p in api.SEED_CATALOG)


def test_webhook_rejects_wrong_secret(client):
    assert client.post("/api/index", json={"update_id": 1}).status_code == 403
    assert client.post("/api/index", json={"update_id": 1},
                       headers={"X-Telegram-Bot-Api-Secret-Token": "notogri"}).status_code == 403


def test_webhook_setup_needs_key(client):
    assert client.get("/ulash?key=notogri").status_code in (401, 403)


def test_shop_button_points_to_vercel(api):
    assert api.WEB_APP_URL.startswith("https://reboss-market.vercel.app/market.html")


def test_contact_does_not_ask_wholesale_role(api):
    import types as t
    m = t.SimpleNamespace(chat=t.SimpleNamespace(id=55), from_user=t.SimpleNamespace(id=55, first_name="Vali", username="vali"),
                          contact=t.SimpleNamespace(user_id=55, phone_number="998901234567"))
    api.handle_contact(m)
    assert api.get_user(55)["role"] == "Usta"
    assert api.get_user(55)["step"] == "shop"   # keyin ustaxona nomi so'raladi
    sent = " ".join(str(c) for c in api.bot.send_message.call_args_list)
    assert "set_role" not in sent and "Optom" not in sent


def test_redis_keys_are_prefixed(api, monkeypatch):
    calls = []
    class R:
        def raise_for_status(self): pass
        def json(self): return {"result": 1}
    monkeypatch.setattr(api.requests, "post", lambda url, **kw: calls.append(kw["json"]) or R())
    api._redis("HGET", "users", "1")
    api._redis("DEL", "catalog", "stock")
    assert calls == [["HGET", "us:users", "1"], ["DEL", "us:catalog", "us:stock"]]


def test_several_admins_get_new_orders(api, monkeypatch):
    import json
    from conftest import make_message
    monkeypatch.setattr(api, "ADMIN_IDS", [777, 888, 999])
    assert api.is_admin(888) and api.is_admin("999") and not api.is_admin(42)
    pid = next(p["id"] for p in api.get_catalog().values() if p["stock"] > 0)
    api.handle_order(make_message(json.dumps({"i": [[pid, 1]]})))
    assert sorted(c.args[0] for c in api.bot.send_document.call_args_list) == [777, 888, 999]


def _msg(chat_id, text="Salom, A10 bormi?", mid=10, reply_to=None):
    import types as t
    return t.SimpleNamespace(chat=t.SimpleNamespace(id=chat_id, type="private"), message_id=mid, content_type="text", text=text,
                             from_user=t.SimpleNamespace(id=chat_id, first_name="Ali", username=None), reply_to_message=reply_to)


def test_customer_question_reaches_admins_and_reply_returns(api, monkeypatch):
    import types as t
    monkeypatch.setattr(api, "ADMIN_IDS", [777, 888])
    api.bot.copy_message.side_effect = lambda to, frm, mid: t.SimpleNamespace(message_id=500 + to % 10)
    assert api._is_customer_msg(_msg(42)) and not api._is_customer_msg(_msg(42, "/start")) and not api._is_customer_msg(_msg(777))
    api.handle_customer_question(_msg(42))
    assert sorted(c.args[0] for c in api.bot.copy_message.call_args_list) == [777, 888]
    # admin 888 o'sha xabarga reply qiladi -> mijozga boradi
    reply = _msg(888, "Ha, bor", mid=11, reply_to=t.SimpleNamespace(message_id=508))
    assert api._relay_target(reply) == "42"
    api.bot.copy_message.reset_mock()
    api.handle_admin_reply(reply)
    assert api.bot.copy_message.call_args.args[:2] == (42, 888)


def test_contact_button_uses_admin_username_or_relay(api, monkeypatch):
    import types as t
    monkeypatch.setattr(api, "ADMIN_IDS", [777])
    monkeypatch.setattr(api, "ADMIN_USERNAME", "")
    api._admin_un.update(v=None, t=0)
    api.bot.get_chat.return_value = t.SimpleNamespace(username="displey_admin")
    btn = api.admin_contact_kb().keyboard[0][0]
    assert btn.url == "https://t.me/displey_admin"
    api._admin_un.update(v=None, t=0)
    api.bot.get_chat.return_value = t.SimpleNamespace(username=None)
    btn = api.admin_contact_kb().keyboard[0][0]
    assert btn.url == "tg://user?id=777"          # username yo'q: profilga ID orqali
    btn = api.admin_contact_kb(relay=True).keyboard[0][0]
    assert btn.callback_data == "ask_admin" and not btn.url


def test_profile_link_rejected_falls_back_to_relay(api, monkeypatch):
    import types as t
    monkeypatch.setattr(api, "ADMIN_IDS", [777]); monkeypatch.setattr(api, "ADMIN_USERNAME", "")
    api._admin_un.update(v="", t=10**12)
    calls = []
    def send(chat_id, text, **kw):
        kb = kw.get("reply_markup"); calls.append(kb.keyboard[0][0] if kb else None)
        if kb and kb.keyboard[0][0].url:
            raise Exception("Bad Request: BUTTON_USER_PRIVACY_RESTRICTED")
        return t.SimpleNamespace(message_id=1)
    api.bot.send_message.side_effect = send
    api.send_with_admin_btn(42, "chek")
    assert calls[0].url == "tg://user?id=777" and calls[1].callback_data == "ask_admin"


def test_start_sets_shop_menu_button(api, monkeypatch):
    import types as t
    monkeypatch.setattr(api, "_menu_ok", False)
    m = t.SimpleNamespace(chat=t.SimpleNamespace(id=42), text="/start", from_user=t.SimpleNamespace(id=42, first_name="Ali"))
    api.handle_start(m)
    mb = api.bot.set_chat_menu_button.call_args.kwargs["menu_button"]
    # chapdagi "Do'kon" tugmasi do'konni ochadi: u yerdan buyurtma API orqali (Telegram initData bilan) ketadi
    assert mb.type == "web_app" and mb.web_app.url == api.WEB_APP_URL
    api.handle_start(m)
    assert api.bot.set_chat_menu_button.call_count == 1   # bir nusxada bir marta


def test_contact_goes_to_chosen_admin(api, monkeypatch):
    import types as t
    monkeypatch.setattr(api, "ADMIN_IDS", [777, 888])
    monkeypatch.setattr(api, "CONTACT_ADMIN_ID", 888)
    monkeypatch.setattr(api, "ADMIN_USERNAME", "")
    api._admin_un.update(v=None, t=0)
    api.bot.get_chat.side_effect = lambda aid: t.SimpleNamespace(username={777: "birinchi", 888: "ikkinchi"}[aid])
    assert api.admin_contact_kb().keyboard[0][0].url == "https://t.me/ikkinchi"
    api.bot.copy_message.side_effect = lambda to, frm, mid: t.SimpleNamespace(message_id=600)
    api.handle_customer_question(_msg(42))
    assert [c.args[0] for c in api.bot.copy_message.call_args_list] == [888]


# ---- tovar rasmi: admin paneldan yuklash ----
PNG_1PX = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def test_admin_uploads_photo_and_adds_product(api, client):
    from unittest.mock import MagicMock
    fid = "AgACAgIAAxkBAAIBQ2bXtovar_rasmi_123"
    sent = MagicMock(); sent.photo = [MagicMock(file_id="kichik"), MagicMock(file_id=fid)]; sent.message_id = 5
    api.bot.send_photo.return_value = sent
    r = client.post("/api/index?admin=img_upload", headers=auth(api), json={"data": PNG_1PX})
    assert r.status_code == 200, r.get_json()
    url = r.get_json()["url"]
    assert url.startswith("https://") and url.endswith(f"?img={fid}")
    api.bot.delete_message.assert_called_once()          # admin chatida rasm qolmaydi
    r = client.post("/api/index?admin=catalog_save", headers=auth(api), json={"changes": [
        {"id": "new", "brand": "Samsung", "type": "Original Change Glass", "name": "S26 Ultra", "retail": 2100000,
         "stock": 4, "img": url}]})
    assert r.status_code == 200, r.get_json()
    new = [p for p in api.get_catalog().values() if p["name"] == "S26 Ultra"][0]
    assert new["img"] == url and new["stock"] == 4 and new["retail"] == 2100000
    pub = client.get("/api/index?catalog=1").get_json()["products"]
    assert any(p.get("img") == url for p in pub)


def test_photo_upload_rejects_bad_input(api, client):
    assert client.post("/api/index?admin=img_upload", json={"data": PNG_1PX}).status_code == 401
    for bad in ("", "data:text/html;base64,PGI+", "data:image/png;base64,@@@", "https://x.uz/a.png"):
        assert client.post("/api/index?admin=img_upload", headers=auth(api), json={"data": bad}).status_code == 400
    big = "data:image/jpeg;base64," + "A" * 4_800_000
    assert client.post("/api/index?admin=img_upload", headers=auth(api), json={"data": big}).status_code == 400
    api.bot.send_photo.assert_not_called()


def test_product_image_is_served_from_telegram(api, client):
    from unittest.mock import MagicMock
    api.bot.get_file.return_value = MagicMock(file_path="photos/file_1.jpg")
    api.bot.download_file.return_value = b"\xff\xd8rasm"
    r = client.get("/api/index?img=AgACAgIAAxkBAAIBQ2bXtovar_rasmi_123")
    assert r.status_code == 200 and r.data == b"\xff\xd8rasm" and r.mimetype == "image/jpeg"
    assert "immutable" in r.headers["Cache-Control"]
    assert client.get("/api/index?img=../../etc").status_code == 400


def test_product_image_retries_when_telegram_connection_drops(api, client, monkeypatch):
    """Vercel -> api.telegram.org ulanishi ba'zan uziladi: rasm qayta urinib olinadi."""
    import requests
    from unittest.mock import MagicMock
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    api.bot.get_file.side_effect = [requests.exceptions.ConnectTimeout("timed out"),
                                    MagicMock(file_path="photos/file_2.png")]
    api.bot.download_file.side_effect = [requests.exceptions.ConnectionError("reset"), b"\x89PNGrasm"]
    r = client.get("/api/index?img=AgACAgIAAxkBAAIBQ2bXtovar_rasmi_456")
    assert r.status_code == 200 and r.data == b"\x89PNGrasm" and r.mimetype == "image/png"
    assert api.bot.get_file.call_count == 2 and api.bot.download_file.call_count == 2


def test_product_image_failure_is_temporary_and_not_cached(api, client, monkeypatch):
    import requests
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    api.bot.get_file.side_effect = requests.exceptions.ConnectTimeout("timed out")
    r = client.get("/api/index?img=AgACAgIAAxkBAAIBQ2bXtovar_rasmi_789&r=1")
    assert r.status_code == 503 and r.headers["Cache-Control"] == "no-store"
    assert api.bot.get_file.call_count == api.TG_TRIES


def test_bot_token_is_hidden_in_error_logs(api, caplog):
    import logging
    with caplog.at_level(logging.ERROR, logger="reboss_market"):
        try:
            raise RuntimeError(f"https://api.telegram.org/bot{api.BOT_TOKEN}/getFile")
        except RuntimeError:
            api.log.exception("rasm olinmadi")
    assert api.BOT_TOKEN not in caplog.text and "<BOT_TOKEN>" in caplog.text


def test_photo_upload_retries_on_connection_reset(api, client, monkeypatch):
    import requests
    from unittest.mock import MagicMock
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    fid = "AgACAgIAAxkBAAIBQ2bXtovar_rasmi_321"
    sent = MagicMock(); sent.photo = [MagicMock(file_id=fid)]; sent.message_id = 9
    api.bot.send_photo.side_effect = [requests.exceptions.ConnectionError("reset"), sent]
    r = client.post("/api/index?admin=img_upload", headers=auth(api), json={"data": PNG_1PX})
    assert r.status_code == 200 and r.get_json()["url"].endswith(f"?img={fid}")
    assert api.bot.send_photo.call_count == 2
