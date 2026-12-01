# DEV HANDOFF — AI Chatbot Template (LINE OA multi-tenant)

อัปเดต: 1 ธ.ค. 2026 · จองผ่าน production แล้ว (log `DB claim state=new` ยืนยัน)

## 0. ก่อนแตะ
Repo github.com/Peterthawong/ai-chatbot-template · Prod clinic-ai-bot-tl6x.onrender.com
2 ร้าน service เดียว: `nextbrain` (OA บริษัท) + `default` (คลินิกแสนดี)
รัน `git status --short` + `git log --oneline -5` ทุกครั้ง

## 1. ไฟล์ + เทสต์
main.py webhook/health/rate limit · ai_agent.py prompt+booking+memory · db.py SQLite · sheets_service.py Apps Script · config.py env ต่อร้าน
เทสต์: test_booking 65 · test_confirm 8 · test_config 3 · check_recap 16 · check_memory 13 · check_weekday 10 · test_dates 16

## 2. Flow จอง
ask_shop_ai → `_remember_customer` → fast-path `_looks_like_confirm` + `_ensure_draft`
`_ensure_draft` = PENDING_BOOKINGS, ถ้าไม่มี → `_draft_from_text` (แท็ก) → `_draft_from_recap` (recap + ทุกข้อความลูกค้า) → ไม่ได้ = `_MSG_NO_DRAFT`
`_commit_booking` = date guard → `db.claim_booking` → Sheets → `mark_synced`/`mark_failed`
reply ผ่าน `_thai_dates_in_text` → `_fix_weekday_in_text`
DB = source of truth, ชีต = ปลายทาง (ชีตล่มคิวไม่หาย)

## 3. kv_state
`chat_history` 8 ข้อความ (เก็บ raw ก่อนตัดแท็ก) prune 30 วัน
`pending_booking` draft prune 7 วัน
`customer_profile` ชื่อ/เบอร์/บริการล่าสุด ตาม `expires_at` = max(last_seen + CUSTOMER_MEMORY_DAYS, booking_date ล่าสุด) cap 365 วัน
ห้าม `DICT[k]["x"]=y` — ต้อง get → แก้ → set กลับ

## 4. Env ใหม่
`CUSTOMER_MEMORY_DAYS`=7 · `CUSTOMER_MEMORY_MAX_DAYS`=365

## 5. Root cause ที่แก้แล้ว (อย่าให้กลับมา)
กดยืนยัน→ไม่พบข้อมูล = **โมเดลไม่ส่งแท็กเลย** (ไม่ใช่ regex) → กู้จาก recap
เห็น 2026-12-01 = `_booking_summary` อ่าน ISO → `_thai_date_display`
วันผิด (พฤหัสบดี) = โมเดลเดา → `_fix_weekday_in_text` คำนวณเอง
watchdog เงียบ = regex มองไม่เห็น hyphen U+2011 → `_phone_digits`
parse "1 ธันวา พ.ศ. 2569" ไม่ได้ = มี พ.ศ. คั่น → `_recap_date` ตัดก่อน
`]` ใน JSON ตัดผิด = ใช้ brace-matching `_find_tag_span`

## 6. ห้ามเปลี่ยน format ที่เก็บ
`booking_uid = sha256(shop|user|name|phone|service|date|time)[:32]` — date/phone ต้อง ISO/ตัวเลข
เปลี่ยนเป็นไทย = uid เปลี่ยน = dedupe พัง

## 7. กฎ patch
anchor count==1 · `compile()` ก่อน `write_text()` · ไทยใช้ `\uXXXX` หรือ VS Code
ห้าม paste Python ที่ prompt PowerShell (พังทุกบรรทัด ไม่เขียนไฟล์)

## 8. ยังไม่ยืนยัน
1. ชีตยังเป็น ISO `2026-12-01` ไหม
2. กดยืนยันซ้ำ → ต้องได้ `คิวนี้ถูกบันทึกไว้แล้ว` + ไม่มีแถวที่ 2

## 9. งานต่อไป
FB-04 ห้ามเดาราคา + FB-07 ห้ามวินิจฉัย (ความเสี่ยงเงิน/กฎหมาย, keyword guard ทำได้เลย)
FB-01/02/03/10/12 = งานโครงสร้าง (queue, healthcheck, token expiry) · หน้าเดโม · PDPA
`HANDOFF_FALLBACK_MESSAGES.md` ขัดกับโค้ด: FB-01 ถ้อยคำแรงเกิน (เราบันทึก DB ก่อน sync) · FB-09 บังคับ "ใช่" แต่เรารับ 15 คำ · FB-03 ต้องมี queue · FB-02 ต้องมี background task · emoji ขัดกฎ
ตัดออก: OpenThai-SystemOne (0.8B decision model ไม่ใช่ chatbot, ต้อง GPU+torch)

## 10. บั๊กเล็กค้าง
`_MSG_NO_DRAFT` พิมพ์ผิด "รบวน"→"กรุณา" · `_MSG_BAD_DATE_CUSTOMER` ไม่มี "พ.ศ." · `_ensure_draft` log ซ้ำ 2 บรรทัด

## 11. ความเสี่ยงเปิด
recap พึ่งป้ายในข้อความ (ขาดป้าย=ถามใหม่ ไม่บันทึกมั่ว) · KNOWLEDGE_CACHE/rate limit อยู่ RAM · `--workers 1` เท่านั้น · ไม่มี PDPA consent · `/health` ไม่บอก commit SHA

## 12. หลักการ
ห้ามบอกสำเร็จถ้าเขียนไม่จริง · ดูโค้ดจริงก่อนสรุป · เสนอ 2 ทางแล้วให้เลือก · commit conventional + body อธิบาย root cause
