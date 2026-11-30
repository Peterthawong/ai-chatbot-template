# DEV HANDOFF — AI Chatbot Template (multi-tenant LINE OA)

อัปเดต: 29 พ.ย. 2026 · งานวันนี้จบที่ persist state ลง SQLite

---

## 0. อ่านก่อน 30 วินาที

- Repo: github.com/Peterthawong/ai-chatbot-template (public)
- Production: https://clinic-ai-bot-tl6x.onrender.com (Render Starter 7 USD + Disk /data 1GB)
- มี 2 ร้านบน service เดียว: nextbrain (OA บริษัท) และ default (คลินิกแสนดี)
- ก่อนแตะอะไร รัน git status --short และ git log --oneline -5

---

## 1. File map

| ไฟล์ | หน้าที่ |
|---|---|
| main.py | FastAPI app: webhook, /health, /admin resync, rate limit, exception handler, startup log |
| ai_agent.py | prompt, provider chain (groq->gemini), tag parsing, booking commit, date guard |
| db.py | SQLite: bookings + kv_state + SqliteDict + prune_state |
| sheets_service.py | เรียก Apps Script (อ่าน knowledge / เขียน booking) |
| config.py | get_shop_config, discover_shop_ids, inspect_shop_env |
| logging_config.py | console + rotating file logs/app.log |
| test_booking.py | 65 checks - booking/draft/DB contract |
| test_confirm.py | 8 checks - Thai confirm detection |
| test_config.py | 3 checks - env parsing |

---

## 2. Flow ของการจอง (สำคัญที่สุด)

LINE webhook /bot/shop/webhook
  -> verify signature -> get_shop_config
  -> /myid, /refresh (admin commands อยู่ก่อน rate limit เสมอ)
  -> rate limit: user 15/min, shop 150/min
  -> ask_shop_ai()
       fast-path: _looks_like_confirm + มี draft -> _commit_booking ทันที
       guard: พิมพ์ ยืนยัน แต่ไม่มี draft -> ตอบ ไม่พบข้อมูล (ห้ามให้ AI แต่งเอง)
       AI (groq->gemini) ตอบ + แท็ก [BOOKING_DRAFT: {...}] / [BOOKING_CONFIRM]
       _commit_booking: db.claim_booking -> save_booking_to_sheets -> mark_synced/mark_failed
  -> push แอดมิน (คิวใหม่ / คิวค้างแบบ throttle 1 ชม.)

DB เป็น source of truth, ชีตเป็นปลายทาง - ชีตล่มคิวไม่หาย, /health โชว์ pending_sync

---

## 3. Data model (/data/bookings.db)

bookings - booking_uid PK = sha256(shop|user|name|phone|service|date|time)[:32]
กดยืนยันซ้ำได้แถวเดียว · status = pending_sync | synced

kv_state - namespace/key/value/updated_at
- chat_history (เก็บ 8 ข้อความ, prune 30 วัน)
- pending_booking (draft รอยืนยัน, prune 7 วัน)

SqliteDict เป็น dict-like ทำให้ ai_agent ใช้ API เดิม ไม่ต้องแก้ call site
ห้ามเขียนแบบ DICT[key]["x"] = y - ต้อง get -> แก้ -> set กลับ (เขียนลง copy)

---

## 4. Env vars

| ชื่อ | ค่า |
|---|---|
| SHOP_LINE_CHANNEL_ACCESS_TOKEN / _SECRET | ต่อร้าน |
| SHOP_APPS_SCRIPT_URL | ต่อร้าน |
| SHOP_ADMIN_IDS | LINE userId ของ OA นั้น (หาได้จากพิมพ์ /myid ใน OA นั้น) |
| AI_PROVIDER_ORDER | default groq,gemini (ไม่มี openai - key 403) |
| RATE_USER_PER_MIN / RATE_SHOP_PER_MIN | 15 / 150 |
| PROVIDER_COOLDOWN_AUTH / _RATE | 900 / 60 วิ |
| ADMIN_API_KEY | ถ้าไม่ตั้ง /admin/* = 403 (fail closed) |
| BOOKING_DB_PATH | ถ้าไม่ตั้ง auto: /data/bookings.db หรือ ./bookings.db |

DEFAULT / GLOBAL เป็น reserved prefix - ไม่โผล่ใน discover_shop_ids แต่เรียก /bot/default/webhook ได้

---

## 5. Endpoints

| Path | หมายเหตุ |
|---|---|
| POST /bot/shop/webhook | LINE |
| GET /health/shop | fields/pending_sync/push_sent/admin_auth/configured |
| POST /admin/shop/resync?limit=20 | ต้องมี header X-Admin-Key |
| POST /refresh (ใน LINE) | ล้าง knowledge cache |

---

## 6. รันเทสต์

python test_booking.py 2>&1 | Select-Object -Last 2
python test_confirm.py 2>&1 | Select-Object -Last 2
python test_config.py
python -c "import db, ai_agent, main; print('IMPORT OK')"

test_booking.py ตั้ง BOOKING_DB_PATH เป็น temp เองแล้ว - ไม่แตะ DB จริง
ผลที่ต้องเห็น: 65 / 8 / 3 checks ผ่านหมด

---

## 7. กฎเหล็กเรื่อง patch (สำคัญมาก - เคยพังมาแล้ว)

1. ตรวจ anchor ว่า count == 1 ก่อน replace ทุกครั้ง ไม่งั้น raise SystemExit
2. compile() ก่อน write_bytes() - patch ที่ syntax พังต้องไม่เขียนลงไฟล์
3. patch ที่มีภาษาไทย ให้เขียนเป็น \uXXXX escape ทั้งหมด (ASCII only) แล้วรันด้วย Set-Content -Encoding ascii
4. หลัง patch ข้ามไฟล์ ต้อง import ทันที (compile ไม่ตรวจ import)
5. git diff --stat ต้องเห็นเฉพาะไฟล์ที่ตั้งใจ

PowerShell 5.1 ข้อจำกัดที่ต้องจำ:
- ไม่มี && ให้ใช้ ; แทน
- ไม่มี head / find / gh
- heredoc @' ต้องขึ้นต้นบรรทัดชิดซ้าย และปิดด้วย '@ ชิดซ้าย
- ถ้า prompt ค้างเป็น >> แปลว่า heredoc ยังไม่ปิด ให้กด Ctrl+C ก่อน
- -Encoding ascii กับข้อความไทย จะกลายเป็น ?

---

## 8. บั๊กที่แก้ไปแล้ววันนี้ (อย่าให้กลับมา)

| บั๊ก | อาการ | สาเหตุ |
|---|---|---|
| draft tag ไม่ถูก parse | ลูกค้าเห็น บันทึกแล้ว แต่ไม่มีข้อมูล | regex parse ต้องการ { ทันที แต่ AI ส่ง [BOOKING_DRAFT: {...}] มี space ขณะที่ regex ลบแท็กยืดหยุ่นกว่า จึงลบแท็กทิ้งแต่ draft ไม่เกิด |
| AI แต่งเองว่าจองสำเร็จ | ไม่มี draft ก็ตอบว่าบันทึกแล้ว | ไม่มี guard จึงเพิ่ม _explicit_confirm_without_draft จับเฉพาะคำว่า ยืนยัน ไม่จับ โอเค |
| ทุกข้อความยิง 5 API | latency ถึง 34 วินาที | groq model ตาย 404 + openai 403 + gemini 429 จึงเพิ่ม circuit breaker และตัด model ตายออก |
| state หายตอน restart | ลูกค้ากรอกค้างแล้วหาย | RAM ย้ายลง kv_state |
| prune_state ไม่ลง main.py | แถวเก่าโตไม่มีที่สิ้นสุด | anchor logger.info มี 2 ที่ ทำให้ count=2 แล้ว abort เงียบ |

---

## 9. ความเสี่ยงที่ยังเปิดอยู่

1. KNOWLEDGE_CACHE, PUSH_COUNTER และ rate limit buckets ยังอยู่ใน RAM - หายแล้วรีเซ็ต ไม่กระทบลูกค้า
2. --workers 1 เท่านั้น - หลาย worker ไม่ได้ เพราะ SQLite + in-memory counter
3. Onboard ร้านใหม่ = แก้ env + restart ยังไม่มี self-service
4. ไม่มี PDPA / consent - ข้อความถูกส่งไป Groq / Gemini ต่างประเทศ
5. /health ยังบอกไม่ได้ว่า pending_sync 0 หมายถึง sync สำเร็จ หรือไม่มีแถวเลย

---

## 10. งานต่อไป (เรียงตามลำดับที่ตกลง)

ข้อ 1 ตรวจ deploy ล่าสุด (5 นาที - ทำก่อน)

หลัง deploy ต้องเห็นใน log:

state pruned: 0 stale rows

ถ้าไม่มี ให้ดู state prune failed ใน log แปลว่า patch ไม่ลง หรือ exception ถูกกลืน

ข้อ 2 หน้าเดโมเว็บ
ให้ลูกค้าลองคุยได้โดยไม่ต้องแอด OA ช่วยการขายมาก
แนวทาง: FastAPI serve หน้า chat เดียว + POST /demo/shop/chat ไม่ผ่าน LINE + rate limit แยก + ถ้าเป็น booking ให้เขียน DB เหมือนกันแต่ flag ว่า demo

ข้อ 3 PDPA / consent
อย่างน้อย: ข้อความ consent ก่อนเริ่มแชท + เก็บ timestamp ที่ยอมรับ + เอกสารนโยบาย

---

## 11. คำสั่งตรวจ production ที่ใช้บ่อย

$base = "https://clinic-ai-bot-tl6x.onrender.com"
Invoke-RestMethod "$base/health/nextbrain" | Select-Object configured, pending_sync, push_sent, admin_auth
Invoke-RestMethod "$base/health/default"   | Select-Object configured, pending_sync, push_sent, admin_auth

ตรวจ DB ผ่าน Render Shell:

python -c "import sqlite3;c=sqlite3.connect('/data/bookings.db');print(c.execute('select count(*) from bookings').fetchone());print(c.execute('select namespace,count(*) from kv_state group by namespace').fetchall())"

ทดสอบ state รอด restart: LINE กรอกค้าง -> Manual Deploy -> กลับมากดยืนยัน -> ต้องได้เครื่องหมายถูก + log DB claim state=new

---

## 12. หลักการทำงานที่ตกลงกันไว้

- demo ต้องไม่พังต่อหน้าลูกค้า ถ้าพังต้องรู้สาเหตุ
- ห้ามบอกลูกค้าว่าสำเร็จถ้าเขียนไม่จริง
- ถ้าเจอบั๊ก บอกว่ากระทบอะไรจริง ไม่ใช่แค่ ไม่สวย
- เสนอ 2 ทางสั้น ๆ แล้วให้เลือก
- commit message แบบ conventional commits และ body อธิบาย root cause
