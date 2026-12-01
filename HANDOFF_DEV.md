# DEV HANDOFF — AI Chatbot Template (LINE OA multi-tenant)

อัปเดต: 2 ธ.ค. 2026 · จองผ่าน production แล้ว (log `DB claim state=new` ยืนยัน) · guard FB-04/07 + alert body commit แล้ว (23d4a4e, 1e704ae) ยังไม่ push

## 0. ก่อนแตะ
Repo github.com/Peterthawong/ai-chatbot-template · Prod clinic-ai-bot-tl6x.onrender.com
2 ร้าน service เดียว: `nextbrain` (OA บริษัท) + `default` (คลินิกแสนดี)
รัน `git status --short` + `git log --oneline -5` ทุกครั้ง

## 1. ไฟล์ + เทสต์
main.py webhook/health/rate limit · ai_agent.py prompt+booking+memory · db.py SQLite · sheets_service.py Apps Script · config.py env ต่อร้าน
เทสต์: test_booking 65 · test_confirm 8 · test_config 3 · check_recap 16 · check_memory 13 · check_weekday 10 · test_dates 16 · test_guard 26

## 2. Flow จอง
ask_shop_ai → `_remember_customer` → fast-path `_looks_like_confirm` + `_ensure_draft`
`_ensure_draft` = PENDING_BOOKINGS, ถ้าไม่มี → `_draft_from_text` (แท็ก) → `_draft_from_recap` (recap + ทุกข้อความลูกค้า) → ไม่ได้ = `_MSG_NO_DRAFT`
`_commit_booking` = date guard → `db.claim_booking` → Sheets → `mark_synced`/`mark_failed`
reply ผ่าน `_thai_dates_in_text` → `_fix_weekday_in_text` → `_guard_risky_reply` (ข้ามเมื่อ has_booking_action)
DB = source of truth, ชีต = ปลายทาง (ชีตล่มคิวไม่หาย)

## 3. kv_state
`chat_history` 8 ข้อความ (เก็บ raw ก่อนตัดแท็ก) prune 30 วัน
`pending_booking` draft prune 7 วัน
`customer_profile` ชื่อ/เบอร์/บริการล่าสุด ตาม `expires_at` = max(last_seen + CUSTOMER_MEMORY_DAYS, booking_date ล่าสุด) cap 365 วัน
ห้าม `DICT[k]["x"]=y` — ต้อง get → แก้ → set กลับ

## 4. Env ใหม่
`CUSTOMER_MEMORY_DAYS`=7 · `CUSTOMER_MEMORY_MAX_DAYS`=365
`PRICE_GUARD_MODE`=warn · `MEDICAL_GUARD_MODE`=block — `off|warn|block` อ่านตอนเรียก ไม่ใช่ตอน import

## 5. Root cause ที่แก้แล้ว (อย่าให้กลับมา)
กดยืนยัน→ไม่พบข้อมูล = **โมเดลไม่ส่งแท็กเลย** (ไม่ใช่ regex) → กู้จาก recap
เห็น 2026-12-01 = `_booking_summary` อ่าน ISO → `_thai_date_display`
วันผิด (พฤหัสบดี) = โมเดลเดา → `_fix_weekday_in_text` คำนวณเอง
watchdog เงียบ = regex มองไม่เห็น hyphen U+2011 → `_phone_digits`
parse "1 ธันวา พ.ศ. 2569" ไม่ได้ = มี พ.ศ. คั่น → `_recap_date` ตัดก่อน
`]` ใน JSON ตัดผิด = ใช้ brace-matching `_find_tag_span`
FB-04/07 ไม่มี guard ในโค้ด = มีแต่คำสั่งใน prompt → `_guard_risky_reply` ดักที่ output
main.py ทิ้ง `handover_alert` = ประกอบข้อความเอง สาเหตุหาย → ต่อท้าย alert body

## 6. ห้ามเปลี่ยน format ที่เก็บ
`booking_uid = sha256(shop|user|name|phone|service|date|time)[:32]` — date/phone ต้อง ISO/ตัวเลข
เปลี่ยนเป็นไทย = uid เปลี่ยน = dedupe พัง

## 7. กฎ patch
anchor count==1 · `compile()` ก่อน `write_text()` · ไทยใช้ `\uXXXX` หรือ VS Code
ห้าม paste Python ที่ prompt PowerShell (พังทุกบรรทัด ไม่เขียนไฟล์)
สคริปต์ patch ต้องมี guard กันรันซ้ำ (`if marker in src: SystemExit`) — `patch_guard.py` ยังไม่มี
paste ยาวเกิน ~4KB มักโดนตัดเงียบ ๆ → ตรวจขนาดไฟล์ทุกครั้ง หรือส่งเป็น base64

## 8. ยืนยันแล้ว 2 / เปิด 1
1. ชีตเป็น ISO `2026-12-01` = ถูกตามดีไซน์ (`_commit_booking` แปลง isoformat ก่อนส่งชีต, แปลงไทยเฉพาะข้อความลูกค้า)
2. ยืนยันซ้ำ = `claim_booking` คืน `duplicate_synced` → return `_MSG_DUPLICATE_CUSTOMER` ก่อนยิงชีต (test_booking มีเทสต์)
3. ยังเปิด: state `retry` (pending_sync) ไม่ถูกดัก → ชีตสำเร็จแต่ `mark_synced` ล่ม = รอบถัดไปยิงซ้ำได้ · payload ไม่มี `booking_uid` ให้ Apps Script dedupe

## 9. งานต่อไป
FB-04/07 เสร็จ = `_guard_risky_reply` ที่ output (ไม่แตะ prompt) ราคา=warn การแพทย์=block · ข้อจำกัด: keyword ไทยล้วนจึง fail-open, ตัวเลขล้วนไม่มีคำว่า บาท ไม่จับ
FB-01/02/03/10/12 = งานโครงสร้าง (queue, healthcheck, token expiry) · หน้าเดโม · PDPA
`HANDOFF_FALLBACK_MESSAGES.md` ขัดกับโค้ด: FB-01 ถ้อยคำแรงเกิน (เราบันทึก DB ก่อน sync) · FB-09 บังคับ "ใช่" แต่เรารับ 15 คำ · FB-03 ต้องมี queue · FB-02 ต้องมี background task · emoji ขัดกฎ
ตัดออก: OpenThai-SystemOne (0.8B decision model ไม่ใช่ chatbot, ต้อง GPU+torch)

## 10. บั๊กเล็กค้าง
`_MSG_NO_DRAFT` พิมพ์ผิด "รบวน"→"กรุณา" · `_ensure_draft` log ซ้ำ 2 บรรทัด (494 + 505) · `_guard_mode` คืนค่าดิบ ทำให้ log เป็น `mode=banana` (cosmetic)
`_MSG_BAD_DATE_CUSTOMER` ไม่มี "พ.ศ." = อาจไม่ใช่บั๊ก เพราะ `%(today)s` มาจาก `_thai_date_text` ที่มี พ.ศ. อยู่แล้ว

## 11. ความเสี่ยงเปิด
recap พึ่งป้ายในข้อความ (ขาดป้าย=ถามใหม่ ไม่บันทึกมั่ว) · KNOWLEDGE_CACHE/rate limit อยู่ RAM · `--workers 1` เท่านั้น · ไม่มี PDPA consent · `/health` ไม่บอก commit SHA · guard พึ่ง keyword ล้วน · alert body ต่อท้ายแล้วแต่ยังไม่ทดสอบบน prod

## 12. หลักการ
ห้ามบอกสำเร็จถ้าเขียนไม่จริง · ดูโค้ดจริงก่อนสรุป · เสนอ 2 ทางแล้วให้เลือก · commit conventional + body อธิบาย root cause
