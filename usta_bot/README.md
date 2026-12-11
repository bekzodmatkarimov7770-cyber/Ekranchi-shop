# Reboss Market

Telefon **ustalari** uchun ehtiyot qism boti va Telegram Mini App do'koni. Displey_Uzz asosida qilingan, alohida bot va alohida Vercel loyiha.

Dizayn: qora + lime (Reboss Market referensi), pastki menyu: Asosiy, Katalog, Savatcha, Buyurtmalar, Profil.

## Ustalar uchun nima bor

| | |
|---|---|
| Narx | bitta **usta narxi**, 1 donadan ham (boshlang'ich narxlar Ekranchi'ning optom narxidan olingan) |
| Ro'yxatdan o'tish | telefon raqami, keyin **ustaxona nomi va manzili** (buyurtma manzili sifatida ishlatiladi) |
| Tez qidiruv | botga model yozadi (`A10`, `note 8`, `redmi note8`): narx va qoldiq darhol chiqadi |
| Savat chatda | `➕ Savatga` tugmasi, `🛒 Savat` da ➖/➕, `✅ Buyurtma berish` va yetkazish: o'zi olib ketadi / taksi / BTS |
| Kelganda xabar | tugagan model uchun `🔔 Kelganda xabar berish` |
| `📋 Buyurtmalarim` | oxirgi 8 ta buyurtma, holati, `🔁 qayta buyurtma qilish` |
| `💳 Qarzim` | nasiya balansi va oxirgi harakatlar |
| `💬 Adminga yozish` | savol adminga boradi, admin reply qilsa javob ustaga qaytadi. Topilmagan qidiruv ham adminga ketadi |
| Do'kon (Mini App) | chap pastdagi **«Do'kon»** tugmasi: usta Telegram orqali avtomatik kiradi, buyurtmalari, ustaxonasi va nasiyasi Profil/Buyurtmalar bo'limida ko'rinadi. Pastdagi `🛍 Do'konni ochish` tugmasi ham ishlaydi (u yerdan buyurtma botga `sendData` bilan ketadi) |

## Admin uchun

- Yangi buyurtmada `📒 Nasiyaga berish` tugmasi: buyurtma tasdiqlanadi va summasi ustaning qarziga yoziladi. Buyurtma bekor qilinsa qarz avtomatik kamayadi, tarkibi o'zgarsa farqi hisoblanadi.
- `/qarzlar`: qarzdor ustalar ro'yxati va jami summa
- `/tolov <usta> <summa> [izoh]`: to'lov yozish (usta: Telegram ID, telefon yoki buyurtma raqami, masalan `/tolov E1005 500000`)
- `/qarzga <usta> <summa> [izoh]`: eski qarzni qo'lda yozish
- `/stat`, `/panel`, `/hammaga` Displey_Uzz'dagidek. Panelda "Mijozlar" bo'limida ustaxona va nasiya ko'rinadi.

## Vercel'ga joylash

1. Vercel'da yangi loyiha oching, shu repozitoriyni tanlang va **Root Directory** ni `usta_bot` qiling. Framework: **Other**.
2. Manzil standart `reboss-market.vercel.app`. Boshqa bo'lsa, `PUBLIC_URL` va `WEB_APP_URL` ni qo'ying hamda `market.html` dagi `API_BASE` manzilini almashtiring.
3. @BotFather'da **yangi bot** oching.
4. Environment Variables:
   - `BOT_TOKEN`: yangi botning tokeni
   - `ADMIN_ID`: adminlarning Telegram ID raqamlari, vergul bilan
   - `WEBHOOK_SECRET`: uzun tasodifiy satr (A-Z a-z 0-9 _ -)
   - `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN`: doimiy baza (nasiya ham shu yerda saqlanadi, **albatta ulang**)
   - `REDIS_PREFIX`: (ixtiyoriy) standart `us:`, boshqa botlar bilan bitta bazada aralashmaydi
   - `CONTACT_ADMIN_ID`, `ADMIN_USERNAME`: (ixtiyoriy) Displey_Uzz'dagidek
5. Webhookni ulang: `https://<manzil>/api/index?ulash=1&key=<WEBHOOK_SECRET>`

Narx va qoldiqni keyin admin paneldan (botga `/panel`) o'zgartirasiz.

## Testlar

```bash
cd usta_bot && python -m pytest -q && node tests/check_js.mjs
```
