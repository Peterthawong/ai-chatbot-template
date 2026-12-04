# DEV HANDOFF — AI Chatbot Template (LINE OA multi-tenant)

อัปเดต: 4 ธ.ค. 2026 (รอบล่าสุด §28) · สถานะ push ดู `git status -sb` (contract ข้อ 10: ห้ามจด SHA/จำนวนที่เปลี่ยนได้)
รอบล่าสุด (branch `session-4c-sheets-contract`): ส่ง `booking_uid`/`secret` + ตรวจ `SUCCESS` เข้มงวด + กันเบอร์ปลอมจากเลขข้อ — ดู §28
รอบล่าสุด (branch `session-4a-propose-booking`): โมเดลเรียก `propose_booking` แทนการพิมพ์แท็ก + โค้ดตรวจ/สรุปร่างเอง — ดู §25
รอบนี้ (§26 ต่อจาก §25 บน branch เดียวกัน): ล้างร่างเก่าเมื่อเข้าเส้นทาง propose retry + จำกัด note ไม่เกิน 200 ตัวอักษร — ดู §26
รอบนี้ (branch `session-4d-commit-validation`): ตรวจร่างซ้ำใน `_commit_booking` ก่อนแตะ DB/ชีต — ดู §27
Session 5: แก้ race condition "จองชนคิว" ใน `claim_booking` ด้วย `BEGIN IMMEDIATE` — ดู §22
รอบก่อน: `claim_booking` ล้มต้องไม่ไปต่อที่ Sheets · `cancel_booking` ใช้วันที่ไทย — ดู §23
รอบก่อนหน้า (branch `session-3-draft-safety`): ห้ามกู้ร่างจองจากข้อความ + `AI_MAX_TOKENS` (default 1200) — ดู §24
Session 4: เติม `services` ได้แล้วด้วย `set_service_duration.py` — ต้องรันบน host ที่ถือ DB (ดู §18) · `BOOKING_SINK=db` (ดู §20) · admin bookings JSON/CSV (ดู §21)
Session 3: duration-aware slot + capacity > 1 ทำแล้ว (`services` table, `DEFAULT_SERVICE_MINUTES`, `SHOP_CAPACITY`) — ดู §17
Phase 2 Sprint 1 ข้อ 1+2 ทำแล้ว + shadow เปิดบน prod (`SHADOW_COMMITS=1`) — ดู §13 · Sprint 2 ยกเลิกนัดทำแล้ว — ดู §14
FB-04/07 booking claim guard ทำแล้ว (`BOOKING_CLAIM_GUARD_MODE`=block) แต่ **ยังไม่เคย trip บน prod** — ดู §16
รอบ session 2: ผลทดสอบ prod + ข้อควรระวัง — ดู §15

## 0. ก่อนแตะ
Repo github.com/Peterthawong/ai-chatbot-template · Prod clinic-ai-bot-tl6x.onrender.com
2 ร้าน service เดียว: `nextbrain` (OA บริษัท) + `default` (คลินิกแสนดี)
รัน `git status --short` + `git log --oneline -5` ทุกครั้ง

## 1. ไฟล์ + เทสต์
main.py webhook/health/rate limit · ai_agent.py prompt+booking+memory · db.py SQLite · sheets_service.py Apps Script · config.py env ต่อร้าน
เทสต์ (รันด้วย `python xxx.py` ทีละไฟล์): test_booking · test_cancel · test_commits · test_health
· test_guard · test_capacity · test_db_slot · test_set_service · test_config · test_confirm · test_dates
· test_claim_failure · test_draft_safety · test_propose_booking · test_sheets_contract · test_retry_guard
ผลจริง/จำนวน check ดูจาก output ของแต่ละไฟล์ — ห้ามจดจำนวนไฟล์หรือ check ลงเอกสาร (contract ข้อ 10)
หมายเหตุ session 4: บน Windows sandbox นี้ `test_dates` ล้มที่ sqlite เปิดไฟล์ใน temp subdir (`mkdtemp`) —
เป็นข้อจำกัดของ sandbox ไม่ใช่โค้ดแอป (ไฟล์ที่ใช้ `mkstemp` ผ่าน)

## 2. Flow จอง
ยกเลิก: แท็ก `[CANCEL_BOOKING]` → `_cancel_booking()` → `db.cancel_booking()` (นัดใกล้วันที่สุดของ user)
→ ledger `CANCEL` → `cancel_booking_in_sheets(action="cancel")` — ชีตเป็น best effort

ask_shop_ai → `_remember_customer` → fast-path `_looks_like_confirm` + `_ensure_draft`
`_ensure_draft` = PENDING_BOOKINGS, ถ้าไม่มี → `_draft_from_text` (แท็กในคำตอบล่าสุดของโมเดลเท่านั้น) → ไม่ได้ = `_MSG_NO_DRAFT`
(`_draft_from_recap` ยังอยู่ในโค้ดแต่ไม่ถูกเรียก — ดู §24)
`_commit_booking` = date guard → `db.claim_booking` → Sheets → `mark_synced`/`mark_failed`
(ถ้า `claim_booking` โยน exception = จบที่ `_MSG_FAIL_CUSTOMER` + `_MSG_FAIL_ADMIN_DB` ทันที ไม่แตะ Sheets — §23)
reply ผ่าน `_thai_dates_in_text` → `_fix_weekday_in_text` → `_guard_risky_reply` (ข้ามเมื่อ has_booking_action)
`ask_shop_ai`: ร่างจาก tool/แท็กถูกตรวจ/ปรับรูปแบบก่อนเก็บ และข้อความสรุปสร้างจากโค้ด — §25
DB = source of truth, ชีต = ปลายทาง (ชีตล่มคิวไม่หาย)

## 3. kv_state
`chat_history` 8 ข้อความ (เก็บ raw ก่อนตัดแท็ก) prune 30 วัน
`pending_booking` draft prune 7 วัน
`customer_profile` ชื่อ/เบอร์/บริการล่าสุด ตาม `expires_at` = max(last_seen + CUSTOMER_MEMORY_DAYS, booking_date ล่าสุด) cap 365 วัน
ห้าม `DICT[k]["x"]=y` — ต้อง get → แก้ → set กลับ

## 4. Env ใหม่
Phase 2: `SHADOW_COMMITS`=1 บน prod (เปิดจริง 3 ธ.ค. 2026 · ยืนยันด้วย `/health` คืน `shadow_commits_enabled: 1`) · `COMMITS_RULES_VERSION`=2026-12-02.1
`/health/{shop_id}` เพิ่ม: `shadow_commits_enabled` · `shadow_commits_ok` · `shadow_commits_error` · `commits_total` — อ่านพลาดคืน -1
log `shadow commits enabled=0/1` ออกตอน startup (main.py:341) แล้ว ไม่ใช่ต่อการจอง
`CUSTOMER_MEMORY_DAYS`=7 · `CUSTOMER_MEMORY_MAX_DAYS`=365
`SHOP_CAPACITY`=1 · `DEFAULT_SERVICE_MINUTES`=60 — อ่านตอนเรียก ไม่ใช่ตอน import
`BOOKING_SINK`=sheets (default) | db — อ่านตอนเรียก · ค่าที่ไม่รู้จัก → sheets (fail-safe) ·
`db` = `_commit_booking`/`_cancel_booking` ไม่แตะ HTTP/ชีต ใช้ DB เป็นปลายทางเดียว — ดู §20
`PRICE_GUARD_MODE`=warn · `MEDICAL_GUARD_MODE`=block · `BOOKING_CLAIM_GUARD_MODE`=block
ทั้งสามเป็น `off|warn|block` อ่านตอนเรียก ไม่ใช่ตอน import · ค่าที่ไม่รู้จักตกไปที่ default ของ guard นั้น
(`_guard_mode` normalize แล้ว — เดิมคืนค่าดิบ ทำให้ log เป็น `mode=banana`)
`AI_MAX_TOKENS`=1200 (default) — เพดานความยาวคำตอบของทั้ง Groq/OpenAI/Gemini · อ่านตอนเรียก ไม่ใช่ตอน import ·
ค่าไม่ใช่เลขหรือน้อยกว่า 1 → 1200
`AI_BOOKING_TOOL`=1 (default) — เปิด/ปิดการส่ง tools ของ Groq/OpenAI (`0/false/off/no` = ปิด) ·
ส่งเฉพาะร้านที่ `enable_booking` · อ่านตอนเรียก ไม่ใช่ตอน import — ดู §25

## 5. Root cause ที่แก้แล้ว (อย่าให้กลับมา)
กดยืนยัน→ไม่พบข้อมูล = **โมเดลไม่ส่งแท็กเลย** (ไม่ใช่ regex) → เคยกู้จาก recap แต่ปิดแล้ว 4 ธ.ค. 2026 (§24)
⇒ ตอนนี้ไม่มีร่าง = `_MSG_NO_DRAFT` ไม่บันทึกนัด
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
ปิดแล้ว: `_MSG_NO_DRAFT` typo "รบวน" (6aa48c9) · `_ensure_draft` log ซ้ำ 2 บรรทัด (838b472)
ปิดแล้วพร้อมงาน FB-04/07 booking claim: `_guard_mode` คืนค่าดิบทำให้ log เป็น `mode=banana` ⇒ normalize เป็น off|warn|block
`_MSG_BAD_DATE_CUSTOMER` ไม่มี "พ.ศ." = อาจไม่ใช่บั๊ก เพราะ `%(today)s` มาจาก `_thai_date_text` ที่มี พ.ศ. อยู่แล้ว
ปิดแล้ว: โมเดลตอบเองว่า "บันทึกคิวเรียบร้อยแล้ว" ทั้งที่ยังไม่กดยืนยัน (เห็น 3 ครั้งบน prod 2 ธ.ค. 2026)
⇒ ดักที่ output ด้วย `GUARD_KIND_BOOKING_CLAIM` + `_MSG_NEED_CONFIRM_CUSTOMER` (ไม่แตะ prompt เพราะ prompt-only เคยล้มเหลว FB-04/07)
ยังเปิด: `push_sent` ใน `/health` ชื่อหลอก อ่านผิดง่าย (จริง = จำนวน push หาแอดมิน ไม่ใช่ครั้งที่เขียนชีต)
🔴 บั๊กพี่น้อง (เจอบน prod 2 ธ.ค. 2026 23:02 ระหว่างทดสอบ guard): โมเดลตอบ "พิมพ์คำว่ายืนยัน เพื่อยืนยันการจองคิว
ตามรายละเอียดที่ทวนให้แล้ว" **ทั้งที่ไม่มี draft ใน PENDING_BOOKINGS เลย** (draft ถูกล้างตอน `slot_taken` 12:18)
⇒ ลูกค้ากด "ยืนยัน" แล้วได้ `_MSG_NO_DRAFT` ("ไม่พบข้อมูลการจองที่รอยืนยัน") เสียเทิร์นและสับสน
ยืนยันแล้วว่าไม่มีการบันทึกผิด: `commits_total` ไม่ขยับ (3) · ไม่มีแถว ledger · ไม่มีชีตถูกยิง
**แก้ไม่ได้ด้วย token ใน `_guard_risky_reply` เพราะประโยคนี้เป็นคำตอบปกติเมื่อมี draft จริง** — `_guard_risky_reply(text)`
เป็น text-only ไม่รู้จัก `PENDING_BOOKINGS` ⇒ ถ้าจะแก้ต้องส่ง `has_draft` เข้าไป (เปลี่ยน signature + call site + เทสต์)
ตัดสินใจไว้: เก็บข้อมูลจาก prod ก่อน (ดูความถี่จริง) แล้วค่อยแก้ — ยังไม่แตะ design
- ปิดแล้ว: `_cancel_booking` เคย append ledger `CANCEL` แต่ไม่บวก `_SHADOW_COMMITS_COUNTER["ok"]` (ต่างจาก `_commit_booking`)
  ⇒ หลังยกเลิก `shadow_commits_ok` กับ `commits_total` drift กัน · แก้แล้ว session 4 (บวก ok + log `shadow cancel commit result=...`)
  `test_cancel` ปัก 4 เส้นทาง: shadow on / shadow off / append raises / ไม่มีนัด

## 11. ความเสี่ยงเปิด
guard ใหม่ `BOOKING_CLAIM_GUARD_MODE` จับได้เฉพาะ keyword ไทยล้วน ⇒ **fail-open** (ประโยคผันคำไม่ตรงรายการหลุด)
และ **false positive ได้** ถ้าโมเดลพูดถึงการบันทึกคิวในบริบทอื่น · ทุกครั้งที่ trip มี log `RAW TAIL` ที่ call site (ai_agent.py) ให้ตรวจย้อนหลัง
recap พึ่งป้ายในข้อความ (ขาดป้าย=ถามใหม่ ไม่บันทึกมั่ว) · KNOWLEDGE_CACHE/rate limit อยู่ RAM · `--workers 1` เท่านั้น · ไม่มี PDPA consent · ไม่มี route `/health` เลย (main.py:81 = `/`, main.py:268 = `/health/{shop_id}`) — root `/` ตอบ `status: ok` แต่ไม่บอก commit SHA — ดูของจริงได้จาก `commits_total` กับ `shadow_commits_*` ใน `/health/{shop_id}` เท่านั้น · guard พึ่ง keyword ล้วน · alert body ต่อท้ายแล้วแต่ยังไม่ทดสอบบน prod · **persistent disk: ยังไม่สรุป** — หลักฐานบางส่วน: `commits_total` ยังเป็น 3 หลัง deploy 2 ธ.ค. 2026 22:52
⇒ ledger ไม่หายในรอบนั้น แต่ยังแยกไม่ได้ว่าเป็น `/data` disk จริง หรือ container ไม่ถูกสร้างใหม่
(`shadow_commits_ok`/`push_sent` กลับเป็น 0 ตามดีไซน์ เพราะเป็น counter ใน RAM รีเซ็ตตาม process — ห้ามอ่านคู่กับ `commits_total` แล้วคิดว่าเป็นบั๊ก)
เกณฑ์พิสูจน์ที่เหลือ: ปล่อย service spin down นาน ๆ (free tier) หรือ redeploy ซ้ำ แล้วดูว่า `commits_total` ยังเท่าเดิมไหม
(`db.py:_resolve_db_path` ใช้ `/data/bookings.db` ถ้ามี dir ไม่งั้น `bookings.db` ใน container)
- เปิดไว้ (TASK-06, **ยังไม่แก้**): `_require_admin_key` ส่ง header ที่มี non-ASCII เข้า `secrets.compare_digest`
  ⇒ TypeError ⇒ `@app.exception_handler(Exception)` (main.py:107-156) คืน `200 {"status":"handled"}`
  ⇒ HTTP status โกหก (ไม่รั่วข้อมูล เพราะ raise ก่อนถึง query) · monitoring เห็น 200 จะไม่รู้ว่ามีคนใช้ key ผิด
  fix ที่เสนอ: เช็ค `provided.isascii()` ก่อน `compare_digest` → 401 (ทางหลัก) + `try/except TypeError` เป็น defense in depth

## 12. หลักการ
⚠️ `sheets_service.py` ถูกแตะใน Sprint 2 (`cancel_booking_in_sheets`) โดยได้รับอนุมัติจาก Human Lead
⇒ contract ข้อ 5 ถูกยกเว้นเฉพาะฟังก์ชันนี้ ไม่ใช่ทั้งไฟล์ · Apps Script ยังไม่รองรับ `action: "cancel"`

ห้ามบอกสำเร็จถ้าเขียนไม่จริง · ดูโค้ดจริงก่อนสรุป · เสนอ 2 ทางแล้วให้เลือก · commit conventional + body อธิบาย root cause

## 13. Phase 2 Sprint 1 (ข้อ 1+2 ทำแล้ว · ข้อ 3 capacity ปิดแล้ว session 3 — ดู §17)
ทำแล้ว (commit 2065182): slot check ห้องเดียว · `_MSG_SLOT_TAKEN_*` · `_MSG_BAD_TIME_CUSTOMER` ·
`SLOT_BLOCKED` flag กัน `_ensure_draft` กู้ draft ที่โดนปฏิเสธ · ledger `appointment_commits` +
trigger append-only + `append_commit()` + VIEW · `PRAGMA foreign_keys=ON`

ทำแล้ว Sprint 1 ข้อ 1+2: `db.stream_id_for(shop_id, user_id)` คืน uuid4 เก็บใน kv_state
namespace `appointment_stream` (1 ผู้ใช้ 1 stream) · `_shadow_commits_enabled()` อ่าน
`SHADOW_COMMITS` ตอนเรียก ไม่ใช่ตอน import · `_shadow_commit_row()` append ledger หลัง `claim_booking`
(new→CREATE / retry→RESCHEDULE / slot_taken→SHADOW_VALIDATION · actor_type=ai · rag_source_ids=[])
try/except = `logger.error` + `_SHADOW_COMMITS_COUNTER` · ไม่แตะ `_MSG_*` และลำดับ return เดิม
ผลเทสต์: test_commits 26 checks (18 เดิม + 8 ใหม่) · 9 ไฟล์เทสต์เขียวทั้งหมด (หลัง Sprint 2 เพิ่ม test_cancel 15 + test_health 9)

ยังไม่ทำ / ข้อจำกัดที่ยอมรับ (Sprint 1):
1. ผู้ใช้คนเดียวจอง 2 บริการต่างวัน = stream เดียว (ยอมรับได้เพราะ draft ต่อ session มีตัวเดียว)
   · kv_state `appointment_stream` ไม่มี TTL — `prune_state()` ไม่แตะ namespace นี้ stream จึงอยู่ตลอด
2. `retry` ≠ "เลื่อนนัด": `booking_uid` hash date+time ⇒ เลื่อนนัดได้ uid ใหม่ ⇒ `claim_booking` คืน
   `new` ไม่ใช่ `retry` ⇒ แถวที่ 2 append เป็น CREATE บน stream เดิม (lineage ยังต่อเพราะ stream อิง
   (shop,user) แต่ action ไม่ตรงความหมาย) · ของจริงต้องมีตาราง map booking_uid → appointment_id
3. `slot_taken` เขียน ledger แม้ `claim_booking` ยังไม่ INSERT แถว books (ตั้งใจ = เก็บร่องรอยการปฏิเสธ)
4. log `shadow commits enabled=0/1` ย้ายไปออกตอน startup (main.py:341) แล้ว — เดิมออกทุกครั้งที่จอง
   · `_SHADOW_COMMITS_COUNTER` (ok/error) อยู่ RAM restart แล้วเป็น 0 แต่อ่านได้ผ่าน `/health/{shop_id}` ตอนนี้
5. ~~capacity > 1 ยังไม่รองรับ~~ **ปิดแล้ว session 3** — `services.duration_min` + overlap check + `SHOP_CAPACITY`
   เดิมเช็คเวลาเท่ากันเป๊ะเท่านั้น จอง 10:00 (60 น.) กับ 10:30 จึงไม่บล็อก — ดู §17
6. `commits_total` เป็นยอดรวมทั้ง 2 ร้าน — `appointment_commits` ไม่มีคอลัมน์ `shop_id`
   แยกต่อร้านไม่ได้จนกว่าจะเพิ่ม column หรือ map ผ่าน kv_state `appointment_stream` (key = shop|user)

Blocker ก่อนมี PII จริงบน prod:
- append-only trigger ห้าม DELETE ⇒ PDPA ลบข้อมูลรายคนทำไม่ได้ ต้องเลือก
  crypto-shredding หรือแยก PII ออกจาก ledger
- pytest ยังไม่อยู่ใน requirements — DoD ที่เขียนว่า pytest ยังไม่จริง
  (ใช้สคริปต์ `python xxx.py` + `raise SystemExit`)

ข้อควรระวังที่เจอตอนทำ:
- `PRAGMA foreign_keys` เป็น per-connection ไม่ติดกับไฟล์
- `strftime('%f')` ละเอียดแค่ ms ⇒ VIEW ใช้ MAX(rowid) ไม่ใช่ MAX(timestamp)

## 16. FB-04/07 booking claim guard (ทำแล้ว — session 2)
เพิ่ม kind ที่ 3 ใน `_guard_risky_reply` (ai_agent.py:785) — ไม่ต้องย้าย call site เพราะ `not has_booking_action` ครอบอยู่แล้ว

กลไก:
- `_BOOKING_CLAIM_TOKENS` = อดีตกาล/ยืนยันแล้วเท่านั้น ("บันทึกคิวเรียบร้อย", "จองเรียบร้อย", "ยืนยันนัดแล้ว", "คิวถูกบันทึก", ...)
- `_BOOKING_CLAIM_FUTURE_MARKERS` = `จะ` / `กำลัง` — ถ้าอยู่ก่อน token ภายใน 6 ตัวอักษร ให้ข้าม occurrence นั้น
  (ไม่งั้น "จะบันทึกให้นะคะ" / "กำลังบันทึกข้อมูล" / "ขอชื่อ-เบอร์เพื่อบันทึกคิว" จะโดนดักผิด)
- `BOOKING_CLAIM_GUARD_MODE` default **block** (ต่างจากราคาที่ warn) เพราะข้อความเท็จเรื่องนัดทำให้ลูกค้าไม่มา
- ข้อความแทน `_MSG_NEED_CONFIRM_CUSTOMER` — ไม่มี emoji ตามกฎ · ไม่มี `%(...)s`
- `_guard_mode` normalize เป็น off|warn|block แล้ว ค่าที่ไม่รู้จัก ⇒ default (เดิม `banana` ผ่านดิบ)

พิสูจน์ว่าไม่กระทบ flow จอง: `_commit_booking` ถูกเรียกแค่ 2 จุด (fast-path + `confirm_requested`) และทั้งคู่ `return` ก่อนถึง guard
⇒ `_MSG_OK_CUSTOMER` / `_MSG_DUPLICATE_CUSTOMER` / `_MSG_SLOT_TAKEN_CUSTOMER` ไม่เคยผ่าน `_guard_risky_reply`
เทสต์: test_guard 39 checks (26 เดิม + 13 ใหม่) · test_booking 73 · test_cancel 15 ยังเขียว
**ยังไม่พิสูจน์บน prod ว่า guard trip จริง** — deploy แล้ว 2 ธ.ค. 2026 22:52 แต่การทดสอบ 23:02 โมเดลไม่ได้พูดประโยค
"บันทึกแล้ว" เลย จึงไม่มี log `reply guard tripped kind=booking_claim` · สิ่งที่พิสูจน์ได้แค่ว่า guard ไม่พังและไม่มี false positive รอบนั้น
เกณฑ์พิสูจน์ที่เหลือ: เห็น log `reply guard tripped kind=booking_claim mode=block RAW TAIL=...` ใน Render

ข้อจำกัด (อย่าลบ):
1. keyword ไทยล้วน = fail-open ประโยคผันคำไม่ตรงรายการหลุด (เหมือน guard ราคา/การแพทย์)
2. false positive — ลูกค้าอาจได้ `_MSG_NEED_CONFIRM_CUSTOMER` ทั้งที่ไม่ได้ถามเรื่องจอง · ใช้ `RAW TAIL` ใน log ตรวจย้อนหลัง
3. ถ้าลูกค้ามี draft ครบและพิมพ์ "ยืนยัน" → ไปทาง fast-path/confirm_path ที่ `return` ก่อน ⇒ guard ไม่ทับข้อความยืนยันจริง (ไม่มีลูป)

## 14. Sprint 2 — ยกเลิกนัด (ทำแล้ว 2 ธ.ค. 2026)
commits: `bf4acc3` (db + sheets) · `1e16ef7` (ai_agent + test_cancel)

พฤติกรรมใหม่:
- `bookings.status` เพิ่มค่า `cancelled` — แถวไม่ถูกลบ (append-only ฝั่ง ledger, แถว bookings เก็บไว้กระทบยอด)
- `_slot_taken` กรอง `status != 'cancelled'` ⇒ ยกเลิกแล้วช่องว่างจริง (เดิมช่องถูกบล็อกตลอด)
- `claim_booking` เจอแถว `cancelled` → เปิดใหม่เป็น `pending_sync` หลังเช็กช่องว่างก่อน (กัน double-book)
- `_cancel_booking` ยกเลิก **นัดใกล้วันที่สุดในอนาคต** ของ user (ไม่ใช้ draft) — 1 user 1 นัดที่ active
- ชีตล้มเหลว = แจ้งแอดมิน `_MSG_CANCEL_SHEET_FAIL` ให้ลบแถวเอง แต่ลูกค้ายังได้ข้อความยกเลิกสำเร็จ

ยังไม่ทำ / ข้อจำกัด:
1. Apps Script ยังไม่รองรับ `action: "cancel"` ⇒ บน prod ชีตยังมีแถวค้างจนแอดมินลบมือ (ทุกครั้งจะได้ alert)
2. ~~ยกเลิกได้เฉพาะนัดที่ `booking_date >= วันนี้` (UTC)~~ **ปิดแล้ว** — ค่าเริ่มต้น "วันนี้" เปลี่ยนเป็นเวลาไทย
   (UTC+7) แล้ว · `today` ที่ผู้เรียกส่งมายังใช้ตามเดิม — §23
3. ไม่มีการยืนยันก่อนยกเลิก (ลูกค้าพิมพ์ "ยกเลิก" = ยกเลิกทันที) — เสี่ยงยกเลิกผิดนัด
4. `cancel_booking` เลือกจาก `user_id` เท่านั้น ⇒ ถ้าผู้ใช้มีหลายนัด จะยกเลิกนัดแรกเสมอ ระบุเจาะจงไม่ได้

## 15. บันทึกรอบ session 2 (2 ธ.ค. 2026)

ทำในรอบนี้ (commit ขึ้น origin ครบ):
`7d2e0c9` stream_id + shadow commits · `0f173b2` §13 docs · `aabbe66` แก้คำผิดเรื่อง /health · `f10f922` health metrics
+ startup log · `f70399b` test_health 9 · `e281ad8` §4/§11/§13 docs · `bf4acc3` cancel ใน db + sheets · `1e16ef7` cancel ใน ai_agent
+ test_cancel 15 · `d8e92a5` §2/§12/§14 docs

พิสูจน์บน prod `default` (ร้านเดโม ไม่มีข้อมูลลูกค้าจริง):
- `/health/default` มี field ใหม่ 4 ตัว ⇒ โค้ดถึง prod จริง (ก่อนหน้านี้ยืนยันจากภายนอกไม่ได้เลย)
- จองใหม่ 1 ครั้ง → `shadow_commits_ok:1` `commits_total:1` `push_sent:1` `pending_sync:0`
- จองซ้ำ (dedupe) → ตัวเลขไม่ขยับ ⇒ `duplicate_synced` return ก่อนถึงชีตและก่อนถึง ledger
- ช่องเต็ม (slot_taken) → `ok:3` `total:3` `push_sent:3` ⇒ ledger ได้ `SHADOW_VALIDATION` และชีตไม่ถูกยิง
- ยังไม่ทดสอบบน prod: flow ยกเลิก (ใหม่ทั้งหมด) · capacity > 1

ข้อควรระวังที่เจอตอนทดสอบ (อย่าลืม):
- `push_sent` = จำนวน push หาแอดมิน (main.py:99/190/459/480) ไม่ใช่ตัวชี้วัดการเขียนชีต — อ่านผิดรอบหนึ่งแล้ว
- `commits_total` เป็นยอดรวมทุกร้าน ไม่แยกต่อร้าน (ดู §13 ข้อ 6)
- `GET /health` คืน 404 เป็นพฤติกรรมถูก — route คือ `/` (main.py:81) และ `/health/{shop_id}` (main.py:268)
- `/refresh` กับ `/reload` = ล้าง `KNOWLEDGE_CACHE` เท่านั้น (main.py:407) ไม่แตะ booking state · ใช้ได้เฉพาะ `admin_ids`
- ไม่มีคำสั่งในแชทที่ล้าง `pending_booking`/`chat_history`/`slot_blocked` ⇒ เริ่มทดสอบใหม่ = ใช้ LINE account ใหม่
  หรือ restart service (ถ้าไม่มี persistent disk จะล้าง DB ทั้งหมดพร้อมหลักฐาน)
- ไฟล์ `patch_*.py` เคยค้าง 12–14 ไฟล์ — ลบออกหมดแล้ว 2 ธ.ค. 2026 · `b1889c1` เพิ่ม `.gitignore` ครอบ `patch_*.py` + `verify_*.py` แล้ว
  (พิสูจน์: ไฟล์ patch ใน session 3 ขึ้น `!!` ignored) · ห้าม `git add .` เด็ดขาด

## 17. Session 3 — duration-aware slot + capacity (ทำแล้ว 3 ธ.ค. 2026)
commits: `6ca4345` (duration) · `a156ccd` (capacity) · `b1889c1` (.gitignore) — push แล้ว (863e4d3)

พฤติกรรมใหม่:
- ตาราง `services(shop_id, service_name, duration_min)` — `CREATE TABLE IF NOT EXISTS` ไม่ต้อง migration
- `_slot_taken` เทียบ **half-open interval** `[start, start+duration)` กับทุกนัดที่ยัง live ของวันนั้น
  ขอบชนกันไม่นับ: 10:00+60 น. จบ 11:00 ⇒ จอง 11:00 ได้
- `_service_minutes` fallback `DEFAULT_SERVICE_MINUTES` (default 60) · `_shop_capacity` fallback `SHOP_CAPACITY` (default 1)
- เต็มเมื่อ `overlaps >= capacity` — capacity 1 ให้ผลเหมือนก่อนมีฟีเจอร์ทุกกรณี (test ยืนยัน)
- signature `_slot_taken` 4-arg form ยังใช้ได้ (default `service_name=None`) ⇒ `test_db_slot` เดิมไม่ต้องแก้
- **ผลทดสอบ prod 3 ธ.ค. 2026** (ร้าน `default`): จองจริงสำเร็จ 1 ครั้ง → `/health/default` คืน `commits_total` 3→4 · `shadow_commits_ok:1` · `pending_sync:0`

ตัดสินใจ "ไม่ทำ" (อย่าเพิ่งรื้อ):
1. **ไม่แก้ `_MSG_SLOT_TAKEN_CUSTOMER`** — "มีลูกค้าจองไว้แล้ว" จริงเสมอไม่ว่า capacity เท่าไร และลูกค้าไม่ควรรู้ว่า capacity คืออะไร
   การแก้จะมีผลกับ prod โดยไม่ได้แก้ปัญหาที่มีหลักฐาน ⇒ จดไว้ ถ้าอนาคตมีหลักฐานว่า customer สับสนค่อยแก้
2. **ไม่แตะ `_MSG_SLOT_TAKEN_ADMIN`** — "กรุณาติดต่อลูกค้าเพื่อเลื่อนนัด" ถูกทั้ง capacity 1 และ >1

ข้อจำกัด (ยังเปิด):
1. capacity เป็น **เลขเดียวต่อร้าน** — 3 ห้องแต่บางบริการใช้ 2 ห้อง ยังแยกไม่ได้ (ต้องเป็นตาราง `shop_capacity` ต่อช่วงเวลา)
2. `SHOP_CAPACITY` ยังไม่ตั้งบน Render ⇒ default 1 ⇒ prod ยังทำงานเหมือนก่อน session 3
3. `services` ยังว่างบน prod ⇒ ทุกบริการใช้ 60 นาทีจาก fallback
4. `_service_minutes` query ต่อ 1 แถวที่ทับ ⇒ O(n) query/ครั้ง ที่ ~50 นัด/วันยังรับได้ หลักพันต้องเปลี่ยนเป็น JOIN
5. แถวที่ `booking_time` ไม่ใช่ HH:MM จะถูก **ข้าม** (ไม่นับว่าทับ) — ผ่านบอทไม่มีทางเกิด เพราะ
   `_commit_booking` คืน `_MSG_BAD_TIME_CUSTOMER` (ai_agent.py:1027-1032) ก่อนถึง `claim_booking` (ai_agent.py:1039) แต่ caller ตรงอาจสร้างได้

6. ~~`services` **เติมข้อมูลไม่ได้**~~ **ปิดแล้ว session 4** — `set_service_duration.py` (CLI, ไม่แตะ `main.py`,
   ไม่เพิ่ม dependency) เป็นทางเขียนเดียวของตารางนี้ · แต่ต้องรันบน host ที่ถือ `bookings.db`
   ⇒ **`services` ยังว่างบน prod** จนกว่าจะมีทางรันบน Render (shell/one-off job) — ดู §18

ผลทดสอบ prod แล้วบางส่วน (ดู "ผลทดสอบ prod" ด้านบน) · ยังไม่ได้ทดสอบ: capacity > 1 เพราะ `SHOP_CAPACITY` ไม่ได้ตั้งบน Render ⇒ default 1

## 18. Session 4 — เติม `services` ด้วย CLI (3 ธ.ค. 2026)
เพิ่ม `set_service_duration.py` เป็นทางเขียนเดียวของตาราง `services` — ไม่แตะ `main.py` และไม่เพิ่ม dependency
(ใช้ `db.init_db()` + `db._connect()` ชุดเดียวกับแอป จึงได้ path/WAL/foreign_keys เหมือนกัน)

คำสั่ง:
- `python set_service_duration.py --list` (ใส่ `--shop default` เพื่อกรองร้าน)
- `python set_service_duration.py --shop default --service "ขูดหินปูน" --minutes 45`
- `python set_service_duration.py --shop default --service "ขูดหินปูน" --delete` — ลบแถว ⇒ กลับไปใช้ `DEFAULT_SERVICE_MINUTES`
- `--dry-run` แสดงสิ่งที่จะเปลี่ยนโดยไม่เขียน · `--create` ยอมสร้างไฟล์ DB ใหม่
  (ค่าเริ่มต้น = ปฏิเสธเมื่อไม่พบไฟล์ กันเขียนผิดเครื่อง/ผิด path)

กติกาที่บังคับในสคริปต์:
- shop เก็บตัวพิมพ์เล็ก (ตรงกับ `db._service_minutes`) · service ตัดช่องว่างหัวท้าย · minutes 1–1440
- เขียนซ้ำ = update ไม่สร้างแถวซ้ำ (`PRIMARY KEY (shop_id, service_name)`)
- exit code: 0 สำเร็จ · 1 ปัญหา DB · 2 argument ผิด (argparse)

ข้อจำกัด / ยังไม่ทำ:
- **prod ยังเติมไม่ได้จากภายนอก**: สคริปต์ต้องรันที่ host ที่ถือ `bookings.db` (Render shell หรือ one-off job
  ที่แผนนั้นรองรับ) ⇒ ทางเดียวที่จะเติมจากภายนอกคือ admin endpoint
  (ต้องแตะ `main.py` + ตั้ง `ADMIN_API_KEY`; prod ตั้งแล้ว 3 ธ.ค. 2026 — ดู `admin_auth` ใน `/health/{shop_id}`)
- ไม่มี bulk import (JSON/CSV) — เติมทีละบริการ
- `services` ยังว่างบน prod ⇒ ทุกบริการใช้ 60 นาทีจาก fallback (ดู §17 ข้อ 3)

เทสต์: `test_set_service` (parse/normalize/upsert/list/delete/fallback + exit code)

## 19. รอพิสูจน์: ยกเลิกนัดบน prod (ยังไม่ได้ทำ · session 4)
สถานะ: **ยังไม่พิสูจน์** — ต้องมีข้อความ LINE จริงจากบัญชีที่มีนัดล่วงหน้า ปลอม webhook ไม่ได้เพราะ
`main.py` ตรวจ HMAC ด้วย `DEFAULT_LINE_CHANNEL_SECRET` (`WebhookParser.parse` → `InvalidSignatureError` = 400)
และ secret อยู่บน Render เท่านั้น (ไม่มีใน repo หรือ history) · ไม่มี endpoint สำหรับเติม `services` เลย
(มีแต่ `/admin/{shop_id}/resync` ที่ sync ชีต และต้องใช้ `ADMIN_API_KEY` ซึ่งตั้งแล้ว 3 ธ.ค. 2026 — `admin_auth: enabled`)

ขั้นตอน (ทำจาก LINE ของจริง):
1. อ่าน `/health/default` ก่อนจอง: จด `commits_total` · `pending_sync` · `push_sent` · `shadow_commits_ok`
   (`curl -s https://clinic-ai-bot-tl6x.onrender.com/health/default`)
2. จองนัดล่วงหน้าผ่านแชทด้วยบัญชี LINE ที่จะใช้ทดสอบ → ยืนยันจน `pending_sync: 0`
3. อ่าน `/health/default` หลังจอง: `commits_total` ควร +1 (ledger CREATE) และ `shadow_commits_ok` +1
4. ส่ง "ขอยกเลิกนัด" จากบัญชีเดิม → บอทตอบ `ยกเลิกนัดเรียบร้อยแล้วค่ะ` + สรุปนัด
5. อ่าน `/health/default` หลังยกเลิก: `commits_total` +1 (ledger CANCEL) · `pending_sync` เท่าเดิม ·
   `shadow_commits_ok` **+1 หลัง deploy fix session 4** (ถ้าเปิด shadow; ก่อน deploy ยังไม่ขยับ — ดู §10) ·
   ตัวเลขนี้เป็น RAM รีเซ็ตทุก restart · `push_sent` +1 ถ้าแจ้งแอดมินสำเร็จ
6. ดู log Render: `CANCEL_BOOKING tag received` → `booking cancelled uid=...` →
   `sheet cancel FAILED, admin must delete the row manually`
   (คาดว่า FAIL เพราะ Apps Script ยังไม่รองรับ `action: "cancel"` — §14 ข้อ 1)
7. ยืนยันช่องว่างจริง: บัญชี LINE อีกบัญชีจองวัน/เวลาเดิม → ต้องจองได้ (`_slot_taken` กรอง `status != 'cancelled'`)

ผ่านเมื่อ: ข้อ 4–7 ครบ · ถ้าข้อ 6 เป็น `sheet cancel ok` = Apps Script รองรับแล้ว ให้แก้ §14 ข้อ 1
ข้อควรระวัง: ข้อ 2 ทำให้ `commits_total` ขยับก่อนแล้ว — จดก่อน/หลังทุกครั้ง อย่าใช้ค่าสัมบูรณ์จากเอกสาร (contract ข้อ 10)

## 20. Session 4 — `BOOKING_SINK=db` (ทำแล้ว 3 ธ.ค. 2026)
`_booking_sink()` อ่าน `BOOKING_SINK` ตอนเรียก (เหมือน `_guard_mode`/`SHOP_CAPACITY`) แล้ว normalize เป็น `sheets|db`
ค่าแปลก/พิมพ์ผิด → `sheets` (fail-safe = พฤติกรรมก่อนมีสวิตช์นี้ ห้ามเปลี่ยนพฤติกรรมเงียบ ๆ)

พฤติกรรม:
- `sheets` (default): เหมือนเดิมทุกอย่าง (fast-path ต้องมี `APPS_SCRIPT_URL` เหมือนเดิม)
- `db`: `_commit_booking` ข้าม `save_booking_to_sheets` → `ok = bool(uid)` แล้ว `mark_synced(uid)` ตามปกติ
  · ถ้า `claim_booking` ล้ม (uid ว่าง) → `_MSG_FAIL_CUSTOMER` + `_MSG_FAIL_ADMIN_DB` (ข้อความแอดมินแบบ db ไม่กล่าวถึงชีต)
  · `_cancel_booking` ข้าม `cancel_booking_in_sheets` → alert ปกติ ไม่มี `_MSG_CANCEL_SHEET_FAIL`
  · fast-path ทำงานได้แม้ไม่มี `APPS_SCRIPT_URL` (gate ใช้ `apps_script_url or _booking_sink() == "db"`)
- `mark_synced` ยังอยู่ใน try ของตัวเองในบล็อก `if ok:` (เหมือนเดิม) — DB ล้มตอน claim จะตกไปที่ `_MSG_FAIL_*` ไม่ใช่คืน OK

ข้อจำกัด / ยังไม่ทำ:
- `BOOKING_SINK` ไม่ถูกบังคับที่ `config.py` — ตั้ง env เอง (main.py/db.py/sheets_service.py/config.py ไม่ถูกแก้ในรอบนี้)
- แนะนำ `ENABLE_SHEETS=0` เมื่อใช้ `db` — ถ้าไม่มี `APPS_SCRIPT_URL` อยู่แล้ว knowledge จากชีตไม่ถูกโหลด แต่ปิดไว้จะชัดกว่า
- prod ยังไม่ตั้ง `BOOKING_SINK` ⇒ ยังทำงานแบบ `sheets`
- `/admin/{shop_id}/resync` ไม่รู้จักโหมด db — ในโหมด db ไม่ควรมีแถว `pending_sync` อยู่แล้ว
- `BOOKING_SINK=db` ไม่ได้ปิดการเขียน ledger/shadow commit — ยังทำงานเหมือนเดิม

## 21. Session 4 — admin bookings view: JSON + CSV
`GET /admin/{shop_id}/bookings` (JSON) · `GET /admin/{shop_id}/bookings.csv` (CSV)
auth ด้วย `_require_admin_key` ตัวเดิม (ไม่สร้าง auth ใหม่) · เรียก `db.list_bookings` ผ่าน `asyncio.to_thread`

- query: `include_cancelled` (default false) · `limit` (default 200, clamp 1–1000, ค่าแปลก → 200)
- JSON: `{"shop_id": ..., "count": n, "bookings": [...]}` · bookings = `SELECT *` ทุกคอลัมน์ เรียง `booking_date DESC, booking_time DESC`
- CSV: 7 คอลัมน์ (booking_date, booking_time, customer_name, phone, service_name, status, note) ·
  `text/csv; charset=utf-8` · BOM (`\ufeff`) นำหน้าให้ Excel อ่านไทยถูก ·
  `Content-Disposition: attachment; filename="{shop_id}-bookings.csv"`
- ไม่มีแถว = `{"count": 0, "bookings": []}` (ไม่ throw) · ไม่มี endpoint เขียน/แก้ข้อมูล
- **พิสูจน์บน prod 3 ธ.ค. 2026** (snapshot ณ วันนั้น): `GET /admin/default/bookings` → 200 · count 4 ·
  bookings array เรียง date DESC · `GET .../bookings.csv` → 551 bytes · ขึ้นต้น `EF BB BF` · header 7 คอลัมน์ ·
  filename `default-bookings.csv` · ไม่มี key → 401

ข้อจำกัด (อย่าลบ):
- `ADMIN_API_KEY` ตั้งบน prod แล้ว (3 ธ.ค. 2026) ⇒ ไม่มี key/ผิด key = 401 · ยังไม่ตั้ง = 403
  (main.py อ่านตอน import ⇒ เปลี่ยน key ต้อง redeploy ก่อนใช้)
- **key เดียวใช้ได้ทุก shop** ⇒ ร้าน A เปิดดูคิวของร้าน B ได้ ถ้ามีหลายร้านบน service เดียวต้องแยก key ต่อร้านก่อนใช้จริง
- JSON/CSV มี PII (ชื่อ/เบอร์) ⇒ PDPA ยังไม่ทำ · ใครถือ key เห็นข้อมูลลูกค้าทั้งหมด
- JSON คืนทุกคอลัมน์ของ `bookings` — **`user_id` = LINE userId (ตัวระบุตัวตน)** · booking_uid · attempts · last_error
  ⇒ ยังไม่จำกัด field; ถ้าใช้กับข้อมูลลูกค้าจริงควรคัดเฉพาะคอลัมน์ที่จำเป็น
- ไม่มี pagination (LIMIT สูงสุด 1000) และไม่มี filter ตามวันที่/สถานะอื่น
- CSV ยังไม่ sanitize formula injection: ค่าที่ขึ้นต้นด้วย `=` `+` `-` `@` อาจถูก Excel ตีความเป็นสูตร

## 22. Session 5 — กันจองชนคิวใน `claim_booking` (4 ธ.ค. 2026)
ปัญหา: `claim_booking` เช็ก `_slot_taken` แล้วค่อย INSERT โดยไม่มี write lock ⇒ สองคำขอช่วงเวลาเดียวกัน
ผ่านการเช็กทั้งคู่ก่อนใครบันทึก แล้วจองซ้อนกัน (พิสูจน์ด้วยเทสต์ก่อนแก้: ได้ `new` สองครั้ง หรือ thread หนึ่ง
โดน `database is locked` แทนที่จะได้ `slot_taken`)

ที่แก้ (เฉพาะ `db.py`):
- `_connect(write_lock=False)` เพิ่มพารามิเตอร์; ถ้าเป็น `True` สั่ง `BEGIN IMMEDIATE` หลัง PRAGMA
  และก่อน SELECT ใด ๆ ⇒ ล็อกการเขียนตั้งแต่ต้น transaction
- `_init_schema` ตั้ง `PRAGMA journal_mode=WAL` ครั้งเดียวตอนสร้าง/ตรวจ schema ⇒ การเปลี่ยนโหมด
  delete→WAL ไม่ไปแข่งกับ claim_booking รอบแรก ๆ (เดิมเทสต์เจอ `database is locked` ที่ PRAGMA นี้
  เมื่อสอง thread เริ่มพร้อมกันหลัง `init_db`)
- `claim_booking` เรียก `_connect(write_lock=True)` ⇒ ทั้งจุดจองใหม่และจุดเปิดนัดที่ถูกยกเลิกกลับมาใหม่
  อยู่ใต้ล็อกเดียวกัน ⇒ thread ที่สองรอจน commit แล้วเห็นว่าคิวเต็มและได้ `slot_taken`
- ฟังก์ชันอื่นของ `db.py` ยังเรียก `_connect()` แบบเดิม (ไม่มี write lock) — ค่าที่คืนและรูปแบบ `(uid, state)` ไม่เปลี่ยน

เทสต์: `test_claim_race.py` (สคริปต์ `python`, ใช้ `tempfile.mkstemp`, `SHOP_CAPACITY=1`)
- บังคับสอง thread ให้ผ่าน `_slot_taken` พร้อมกันด้วยตัวห่อ + `threading.Barrier(2)` timeout สั้น
- สอง thread ธรรมดาซ้ำหลายรอบด้วยช่วงเวลาไม่ซ้ำ
- `SHOP_CAPACITY=2` กับสาม thread ต้องสำเร็จสองและ `slot_taken` หนึ่ง
ผล: ก่อนแก้เทสต์ล้มจริง · หลังแก้ผ่าน · เทสต์เดิมผ่านทั้งหมด ยกเว้น `test_dates` ที่ยังล้มด้วย
ข้อจำกัด sandbox เดิม (`mkdtemp` เปิด sqlite ไม่ได้ — §1) ไม่เกี่ยวกับการแก้ครั้งนี้

ข้อจำกัด / ยังไม่ทำ:
- `BEGIN IMMEDIATE` ล็อก writer ทั้งไฟล์ (WAL เขียนได้ทีละ writer) ⇒ การจองของทุกร้าน serialize กัน
  ยอมรับได้เพราะ transaction สั้น แต่ถ้าโตต้องแยกคิว/ลดขอบเขต
- `sqlite3.connect(timeout=10.0)` เป็นตัวรอ; ถ้าคิวเขียนค้างเกิน 10 วินาทีผู้เรียกจะได้ `OperationalError:
  database is locked` — ยังไม่มี retry/แปลงเป็น `slot_taken` (ไม่พบในการทดสอบ)
- ไม่ได้ทดสอบบน prod และไม่ได้วัด throughput ภายใต้ภาระจริง

## 23. Claim failure ต้องไม่จองทางอ้อม + cancel ใช้วันที่ไทย (4 ธ.ค. 2026)
ข้อ A — `ai_agent._commit_booking`:
- ปัญหา: `except` ของ `db.claim_booking` แค่ log แล้วไปต่อที่ `save_booking_to_sheets`
  ⇒ ทั้งที่ไม่ได้เช็กคิวว่างและ `uid` ว่าง ระบบยังเขียนชีตและบอกลูกค้าว่า "บันทึกการจองคิวเรียบร้อย"
- แก้: ใน `except` ให้ log, ล้าง `PENDING_BOOKINGS` แล้ว `return _MSG_FAIL_CUSTOMER, (_MSG_FAIL_ADMIN_DB % {...})`
  ทันที ⇒ ไม่เรียก `save_booking_to_sheets`, ไม่มี `mark_synced`/`mark_failed` (ไม่มี uid) และไม่แตะข้อความไทย
- ผลกับ sink: `BOOKING_SINK=sheets` คือเส้นทางที่เปลี่ยน (เดิมไปต่อที่ชีต) · `BOOKING_SINK=db` เดิมคืน `_MSG_FAIL_*` อยู่แล้ว

ข้อ B — `db.cancel_booking`:
- ปัญหา: ค่าเริ่มต้น "วันนี้" เป็น UTC ⇒ ช่วงเที่ยงคืนถึง 07:00 เวลาไทย วันที่เพี้ยนไปหนึ่งวัน
- แก้: ใช้ `_THAI_TZ` = UTC+7 กับ `datetime.now(...)` · พารามิเตอร์ `today` ที่ผู้เรียกส่งมาไม่เปลี่ยน

เทสต์ใหม่ `test_claim_failure.py` (สคริปต์ `python`, `tempfile.mkstemp`, ไม่ใช้ pytest):
- claim exception: ชีตไม่ถูกเรียก · ลูกค้าได้ `_MSG_FAIL_CUSTOMER` และไม่มีประโยคสำเร็จ · แอดมินได้ `_MSG_FAIL_ADMIN_DB` · draft ถูกล้าง
- cancel default: จำลองเวลา 01:00 น. เวลาไทย (ซึ่งยังเป็นเมื่อวานตาม UTC) แล้วต้องยกเลิกนัดของ "วันไทย"
  และไม่ยกเลิกนัดของวัน UTC ที่เป็นอดีตแล้ว
- cancel ที่ส่ง `today` เอง: ค่าที่ส่งยังชนะเวลาไทย
- ผล: ก่อนแก้เทสต์ใหม่ล้มจริง (ข้อย่อยทั้ง A และ B) · หลังแก้ผ่าน · เทสต์เดิมผ่านทั้งหมด
  ยกเว้น `test_dates` ที่ล้มด้วยข้อจำกัด sandbox เดิม (`mkdtemp` — §1) ไม่เกี่ยวกับการแก้ครั้งนี้

สังเกตแต่ไม่ได้แก้:
- log เดิมของ claim exception พูดว่า "falling back to sheet-only" ซึ่งไม่จริงแล้ว ⇒ เปลี่ยนเฉพาะข้อความ log
  (ไม่ใช่ข้อความถึงลูกค้า/แอดมิน) เป็น "refusing sheet-only fallback"
- `HANDOFF_DEV.md §1` ยังไม่ระบุ `test_admin_bookings`/`test_claim_race` ที่มีอยู่จริง — รอบนี้เพิ่มเฉพาะไฟล์ใหม่ของงานนี้

## 24. Draft safety — ห้ามกู้ร่างจองจากข้อความ + `AI_MAX_TOKENS` (4 ธ.ค. 2026)
สาเหตุจาก prod: คำตอบถูกตัดกลางคำ (`max_tokens=450`) จึงไม่มีแท็ก `[BOOKING_DRAFT:...]` ปิดท้าย ·
`_ensure_draft` จึงกู้จาก recap (`_draft_from_recap`) ทำให้ `service_name` ได้ชื่อลูกค้า (บรรทัด "ชื่อผู้รับบริการ"
มีคำว่า "บริการ") และ `customer_name` มาจากข้อความเก่าในประวัติ ⇒ บันทึกนัดผิดและแจ้งลูกค้า/แอดมินว่าสำเร็จ

ที่แก้ (เฉพาะ `ai_agent.py`):
- `_ensure_draft` กู้ได้จาก `_draft_from_text` (แท็กในคำตอบล่าสุดของโมเดล) เท่านั้น · `_draft_from_recap` ยังอยู่ในโค้ดแต่ไม่ถูกเรียก
  · กู้ไม่ได้ = คืน `False` ⇒ ไปทาง `_MSG_NO_DRAFT`/คำตอบปกติตามเดิม (ไม่แตะข้อความไทยหรือ prompt)
- `_ai_max_tokens()` อ่าน `AI_MAX_TOKENS` ทุกครั้งที่เรียก (ไม่ใช่ตอน import) · default 1200 · ค่าไม่ใช่เลขหรือ < 1 → 1200
  · ใช้กับ Groq (`max_tokens`), OpenAI (`max_tokens`), Gemini (`max_output_tokens`) แทนเลข 450 เดิม
- Groq/OpenAI: ถ้า `finish_reason == "length"` ให้ `logger.warning` ว่าคำตอบถูกตัด (ไม่เปลี่ยนพฤติกรรมอื่น)

เทสต์ใหม่ `test_draft_safety.py` (สคริปต์ `python`, `tempfile.mkstemp`, ไม่ใช้ pytest):
- จำลองเหตุการณ์ prod: ประวัติมีข้อความเก่าที่มีคำว่า "ชื่อ" + คำตอบล่าสุดเป็นสรุปการจองแต่ไม่มีแท็ก
  ⇒ `db.claim_booking`/`save_booking_to_sheets` ต้องไม่ถูกเรียก · ลูกค้าได้ `_MSG_NO_DRAFT`
- แท็ก `[BOOKING_DRAFT:...]` ที่ถูกต้อง ⇒ จองสำเร็จด้วยข้อมูลตามแท็กทุกฟิลด์ (ชื่อ/เบอร์/บริการ/วัน/เวลา)
- `AI_MAX_TOKENS`: 900→900 · "abc"→1200 · ไม่ตั้ง→1200 · "0"→1200 · อ่านซ้ำได้ค่าล่าสุด
ผล: ก่อนแก้เทสต์ใหม่ล้มจริง (เทสต์ 1 เห็น claim/sheet ถูกเรียกด้วยข้อมูลสลับ; เทสต์ 3 ไม่มี helper) · หลังแก้ผ่าน

ข้อจำกัด / ยังไม่ทำ:
- `AI_MAX_TOKENS` ยังไม่ตั้งบน prod ⇒ ใช้ 1200 · ยังไม่ทดสอบบน prod ว่าคำตอบยาวพอที่จะมีแท็กครบทุกครั้ง
- การตัดที่เกิดจาก provider ไม่ได้บังคับ retry/แก้ข้อความ — แค่ log ไว้ให้ตามได้ (`finish_reason=length`)
- `test_dates`/`check_recap` รันไม่ได้ใน sandbox นี้เพราะ `mkdtemp` เปิด sqlite ไม่ได้ (ข้อจำกัดเดิม §1)
  · `check_recap` แก้ check `ensure_draft` ให้ตรงพฤติกรรมใหม่แล้ว (ยืนยันด้วยสำเนาที่ใช้ `mkstemp`)
- `_recent_user_text()` ไม่ถูกเรียกแล้ว (เดิมใช้เฉพาะ recap recovery) — เก็บไว้ ไม่ลบ

## 25. Session 4a — `propose_booking` tool แทนการพิมพ์แท็ก (4 ธ.ค. 2026)
สาเหตุจาก prod: โมเดลพิมพ์สรุป + บอกให้พิมพ์ "ยืนยัน" แต่ไม่ได้แนบแท็ก `[BOOKING_DRAFT:...]`
⇒ พิมพ์ "ยืนยัน" แล้วได้ `_MSG_NO_DRAFT` · ข้อความสรุปที่ลูกค้าเห็นมาจากโมเดล ไม่ใช่ข้อมูลที่จะถูกบันทึก

ที่แก้ (เฉพาะ `ai_agent.py`):
- `_propose_booking_tool()` = function schema แบบ OpenAI-compatible: `customer_name`, `phone`,
  `service_name`, `booking_date` (YYYY-MM-DD ค.ศ.), `booking_time` (HH:MM) เป็น string และบังคับ 5 ตัว ·
  `note` เป็น string ไม่บังคับ
- `_call_groq`/`_call_openai` ส่ง `tools` + `"tool_choice": "auto"` (ไม่ใช้ `"required"` เพราะ Groq/gpt-oss ไม่บังคับ)
  เฉพาะเมื่อ `enable_booking` (พารามิเตอร์ใหม่ `enable_booking_tool`, default `False` เพื่อไม่ทำลาย caller เดิม)
  และ `AI_BOOKING_TOOL` ไม่ใช่ `0/false/off/no` — อ่านค่าตอนเรียกทุกครั้ง · Gemini ไม่ส่ง tools
- tool_calls ชื่อ `propose_booking` → แปลง arguments เป็น `[BOOKING_DRAFT:{json}]` ต่อท้ายข้อความโมเดล
  (content ว่าง/None = ใช้แท็กอย่างเดียว) แล้วใช้ทางแกะแท็กเดิมต่อ · arguments เสีย/ชื่อฟังก์ชันอื่น = `logger.warning` + ข้าม
  ไม่ raise · เรียกหลายครั้ง = ครั้งสุดท้ายที่ใช้ได้ชนะ · ถ้าโมเดลแนบแท็กเดิมมาด้วย โค้ดตัดแท็กเดิมก่อนต่อแท็กจาก tool (args ชนะ)
- `ask_shop_ai`: `_validate_propose_draft()` ตรวจ/ปรับร่างทั้งจาก tool และจากแท็ก (เส้นทางสำรองของ Gemini):
  ชื่อ 2–60 ตัวอักษร · เบอร์เหลือตัวเลข ขึ้นต้น 0 ยาว 9–10 · บริการไม่ว่างไม่เกิน 80 ·
  วันที่ผ่าน `_parse_booking_date` + เทียบวันนี้เวลาไทย/`BOOKING_MAX_DAYS_AHEAD` ตาม `BOOKING_DATE_GUARD` ·
  เวลาผ่าน `_parse_booking_time` · เก็บวันที่ ISO เวลา HH:MM เบอร์ตัวเลขล้วน
  - ผ่าน = เก็บ `PENDING_BOOKINGS` + ตอบ `_MSG_PROPOSE_INTRO` + `_booking_summary(draft)` + `_MSG_PROPOSE_ASK_CONFIRM`
    (ข้อความจากโค้ดทั้งหมด ไม่ใช้ข้อความโมเดล) · ถือเป็น booking action จึงไม่ผ่าน date fix/`_guard_risky_reply`
  - ไม่ผ่าน = ไม่เก็บร่าง + ล้างร่างเก่าของ session + ตอบ `_MSG_PROPOSE_BAD_FIELD` ระบุช่องแรก (ชื่อ/เบอร์โทร/บริการ/วันที่/เวลา)
- กันทางตัน: `enable_booking` + ไม่มี tool call/แท็ก + คำตอบมีเบอร์ (`_phone_digits`) + "ยืนยัน" + ("เวลา" หรือ "วันที่")
  ⇒ แทนข้อความด้วย `_MSG_PROPOSE_RETRY` + `logger.warning` (ไม่เก็บร่าง)
- prompt: เพิ่มกฎใน `booking_rule` (เฉพาะ `enable_booking`) ให้เรียก `propose_booking` ทันทีเมื่อข้อมูลครบ 5 อย่าง,
  เรียกซ้ำทั้งชุดเมื่อลูกค้าขอแก้, และถ้าไม่มีฟังก์ชันให้ใช้แท็กเดิม · ไม่แตะ prompt ส่วนอื่น
- ข้อความไทยใหม่ 4 ข้อความ: `_MSG_PROPOSE_INTRO`, `_MSG_PROPOSE_ASK_CONFIRM`, `_MSG_PROPOSE_BAD_FIELD`, `_MSG_PROPOSE_RETRY`

Env: `AI_BOOKING_TOOL` default 1 (unset/blank = เปิด) · `0/false/off/no` = ไม่ส่ง tools (กลับไปใช้แท็กเดิม)

เทสต์ใหม่ `test_propose_booking.py` (สคริปต์ `python`, `tempfile.mkstemp`, mock `httpx.AsyncClient`, ไม่ยิง API จริง):
tool call ปกติ · ข้อความโมเดลสลับชื่อ/บริการแต่ args ถูก · วันที่ผ่านมาแล้ว · เบอร์ผิด · เบอร์มี U+2011 ·
arguments JSON เสีย · สรุปจอง+ยืนยันแต่ไม่มีร่าง · เบอร์คลินิกปกติ · ร่างจากแท็ก (fallback) · สลับ `AI_BOOKING_TOOL` ·
end-to-end tool call → "ยืนยัน" → `db.claim_booking` ได้ค่าตรง args
ผล: ก่อนแก้ล้มตามคาด (T1/T2/T3/T4/T5/T7/T9/T10/T11) · หลังแก้ผ่าน · เทสต์เดิมผ่านทั้งหมด

ข้อจำกัด / ยังไม่ทำ:
- ยังไม่ทดสอบกับ Groq/OpenAI จริง (ห้ามยิง API) ⇒ ยังไม่รู้ว่า `openai/gpt-oss-120b` เรียก tool ตาม prompt จริงบน prod
- `enable_booking` เป็นค่าจาก config ร้าน · ถ้าร้านปิด booking จะไม่ส่ง tools และไม่เข้าวิธีใหม่
- `_ensure_draft` (ห้ามแก้ในงานนี้) ยังกู้ `[BOOKING_DRAFT]` จากข้อความโมเดลล่าสุดได้ ⇒ ร่างที่ไม่ผ่าน validation
  อาจถูกกู้ในเทิร์นที่ลูกค้าพิมพ์ "ยืนยัน" ถ้า PENDING ว่าง (แล้ว `_commit_booking` ตรวจแค่วันที่/เวลา ไม่ตรวจชื่อ/เบอร์)
- ประวัติแชท (`chat_history`) ยังเก็บ raw model text (รวมแท็ก) ไม่ใช่ข้อความสรุปที่ลูกค้าเห็นจริง — เหมือนก่อนงานนี้
- ปุ่มยืนยันยังเป็นงาน session ถัดไป (งานนี้ใช้การพิมพ์ "ยืนยัน" แบบเดิม)
- `test_dates`/`check_recap` ยังรันไม่ได้ใน sandbox (`mkdtemp` — §1) ไม่เกี่ยวกับงานนี้

## 26. Session 4a (ต่อ) — ล้างร่างเก่าตอน retry + จำกัดความยาว note (4 ธ.ค. 2026)
ที่แก้ (เฉพาะ `ai_agent.py`):
- `ask_shop_ai`: เมื่อตั้ง `propose_retry_required` (enable_booking + ไม่มี tool call/แท็ก + มีเบอร์ + "ยืนยัน" + "เวลา"/"วันที่")
  ล้างร่างของ session ด้วย `PENDING_BOOKINGS.pop(session_key, None)` ก่อนคืน `_MSG_PROPOSE_RETRY`
  ครอบ try/except + log เพื่อไม่ให้ exception ทำให้ข้อความไม่ถึงลูกค้า
  ⇒ ลูกค้าพิมพ์ "ยืนยัน" ต่อ = `_MSG_NO_DRAFT` ไม่ใช่จองข้อมูลเก่า (เช่น 16:00 ที่ค้างอยู่)
- `_validate_propose_draft`: `note` ถูกตัดเหลือไม่เกิน 200 ตัวอักษร (ตัดส่วนเกิน ไม่ถือว่าผิดช่อง)
  · ไม่เปลี่ยนข้อความไทย/`_ensure_draft`/`_commit_booking`/`_looks_like_confirm`/guard/prompt

เทสต์ใหม่ `test_propose_fix.py` (สคริปต์ `python`, `tempfile.mkstemp`, mock `httpx.AsyncClient`, ไม่ยิง API จริง):
- F1: ร่างเก่า 16:00 ค้าง + โมเดลตอบสรุปมีเบอร์/"ยืนยัน"/"เวลา 17:00" ไม่มี tool call/แท็ก ⇒ ได้ `_MSG_PROPOSE_RETRY`
  และ `PENDING_BOOKINGS` ว่าง · พิมพ์ "ยืนยัน" ต่อ ⇒ `db.claim_booking`/`save_booking_to_sheets` ไม่ถูกเรียก + ได้ `_MSG_NO_DRAFT`
- F2: tool call ที่ note 500 ตัวอักษร ⇒ ร่างที่เก็บ note ยาวไม่เกิน 200 และฟิลด์อื่นถูกต้อง
ผล: ก่อนแก้ล้มจริง (F1 จองข้อมูลเก่า 16:00 · F2 note ยัง 500) · หลังแก้ผ่าน · เทสต์เดิมผ่านทั้งหมด
ยกเว้น `test_dates`/`check_recap` ที่ล้มด้วยข้อจำกัด sandbox เดิม (`mkdtemp` — §1) ไม่เกี่ยวกับงานนี้

ข้อจำกัด / ยังไม่ทำ:
- ยังไม่ทดสอบกับผู้ให้บริการจริง (ห้ามยิง API) — เหตุการณ์ prod คือโมเดลตอบสรุปโดยไม่เรียก tool
- การล้างร่างเกิดเฉพาะเส้นทาง `propose_retry_required` ไม่ครอบเส้นทางอื่น (เช่น โมเดลตอบสรุปที่ไม่มีเบอร์)
- `note` ที่ถูกตัดไม่แจ้งลูกค้า/แอดมินว่าถูกตัด (ตามสเปก: ไม่ถือว่าผิดช่อง)

## 27. Session 4d — ตรวจร่างซ้ำใน `_commit_booking` (4 ธ.ค. 2026)
สาเหตุจาก prod: ลูกค้าส่งเบอร์ "12345" ระบบปฏิเสธร่างด้วย `_validate_propose_draft`
แต่แท็ก `[BOOKING_DRAFT:...]` ยังอยู่ในข้อความโมเดลล่าสุด ⇒ พิมพ์ "ยืนยัน" แล้ว `_ensure_draft` กู้ร่างเดิม
`_commit_booking` ตรวจแค่วันที่/เวลา จึงจองด้วยเบอร์ 12345 ส่งชีต และแจ้งว่าสำเร็จ

ที่แก้ (เฉพาะ `ai_agent.py`):
- `_commit_booking`: ทันทีหลังอ่านร่างจาก `PENDING_BOOKINGS` และก่อนเรียก DB/ชีต เรียก `_validate_propose_draft` ตัวเดิม
  (ไม่เขียนกฎซ้ำ) · ถ้าช่องแรกที่ไม่ผ่านเป็น ชื่อ/เบอร์โทร/บริการ → `PENDING_BOOKINGS.pop(session_key, None)`
  ครอบ try/except + `logger.warning` (ไม่ใส่ข้อมูลลูกค้าลง log) แล้วคืน `_MSG_PROPOSE_BAD_FIELD` ของช่องนั้น
- ตัดแท็ก `[BOOKING_DRAFT]` ออกจากข้อความโมเดลล่าสุดใน `chat_history` ด้วย `_strip_draft_tag` เฉพาะเส้นทางปฏิเสธนี้
  เพื่อไม่ให้ `_ensure_draft` กู้ร่างเดิมกลับมา (ส่วนขยายที่ตกลงกับเจ้าของงาน) ⇒ "ยืนยัน" ครั้งถัดไปได้ `_MSG_NO_DRAFT`
- ช่อง วันที่/เวลา หรือผ่านทุกช่อง = ใช้ตรรกะเดิมของ `_commit_booking` ต่อ ไม่เปลี่ยนข้อความวันที่/เวลา
- ไม่ normalize ค่าที่บันทึก (เบอร์/ชื่อคงตามร่างเดิม) · ไม่แตะ `_ensure_draft`/`_looks_like_confirm`/guard/prompt/`_validate_propose_draft`

เทสต์ใหม่ `test_commit_validation.py` (สคริปต์ `python`, `tempfile.mkstemp`, mock `db.claim_booking`/`save_booking_to_sheets`, ไม่ยิง API):
- V1 เหตุการณ์ prod: แท็กในข้อความโมเดลล่าสุด + PENDING ว่าง + "ยืนยัน" → ไม่จอง/ไม่ยิงชีต/ไม่มีแถว/ได้ bad field เบอร์โทร/ร่างถูกล้าง
  · "ยืนยัน" ซ้ำ → `_MSG_NO_DRAFT`
- V2 ร่างเบอร์ผิดใน PENDING ตรง ๆ · V3 ชื่อ 1 ตัวอักษร/บริการว่าง · V4 ร่างถูกต้องจองสำเร็จและค่าที่ส่ง claim/ชีตตรงร่างเดิมทุกฟิลด์
- V5 เบอร์ถูก+วันที่ผ่านมา → ข้อความวันที่เดิม · V6 เบอร์ผิด+วันที่ผ่านมา → เบอร์โทรมาก่อน
ผล: ก่อนแก้ล้มจริง (V1/V2/V3/V6 — V1 จองด้วยเบอร์ 12345) · หลังแก้ผ่าน · เทสต์เดิมผ่านทั้งหมด
ยกเว้น `test_dates`/`check_recap` ที่ล้มด้วยข้อจำกัด sandbox เดิม (`mkdtemp` — §1) ไม่เกี่ยวกับงานนี้

ข้อจำกัด / ยังไม่ทำ:
- การตัดแท็กใน history เปลี่ยนสิ่งที่ `_ensure_draft` อ่าน (ไม่ได้แก้ฟังก์ชันนั้น) — ถ้ามีเส้นทางกู้ร่างอื่นในอนาคต ต้องทบทวน
- ยังไม่ทดสอบกับผู้ให้บริการจริง (ห้ามยิง API)

## 28. Session 4c — สัญญา Apps Script: `booking_uid` / `secret` / `SUCCESS` (4 ธ.ค. 2026)
บริบท: Apps Script เวอร์ชันใหม่ติดตั้งบน prod แล้ว สัญญาที่ใช้ร่วมกัน:
- POST JSON: ฟิลด์เดิม `customer_name`, `phone`, `service_name`, `booking_date`, `booking_time`, `note`,
  `user_id`, `shop_id`, `shop_name` + ฟิลด์ทางเลือก `action` (`create` = ค่าเริ่มต้นเมื่อไม่ส่ง, `cancel`),
  `booking_uid`, `secret`
- ตอบกลับเป็นข้อความล้วน: `SUCCESS` | `NOT_FOUND` (ยกเลิกแต่หาแถวไม่เจอ) | `UNAUTHORIZED` (`secret` ผิด) | `ERROR`
- Apps Script ตอบ 302 แล้ว redirect — โค้ดยังใช้ `follow_redirects=True` เหมือนเดิม (ห้ามถอด)
- ปัญหาเดิม: สคริปต์เก่าตอบ `SUCCESS` ทุกคำขอและบันทึกยกเลิกเป็นแถวใหม่; สคริปต์ใหม่ทำเครื่องหมายแถวเป็น "ยกเลิกแล้ว"

ที่แก้:
- `sheets_service.save_booking_to_sheets`: เพิ่ม `booking_uid` (ใส่ payload เมื่อไม่ว่าง) ·
  **ไม่ส่ง `"action": "book"` แล้ว** เพราะสัญญาใหม่ใช้ `create` เป็นค่าเริ่มต้นและ action ที่รู้จักมีแค่ `create`/`cancel` ·
  `secret` อ่านจาก `APPS_SCRIPT_SECRET` ทุกครั้งที่เรียก ใส่เมื่อไม่ว่างเท่านั้น (ไม่ตั้ง/ว่าง = ไม่มีฟิลด์)
- `sheets_service.cancel_booking_in_sheets`: เดิมส่ง `"action": "cancel"` อยู่แล้ว (ตรวจโค้ดยืนยัน) → คงไว้ ·
  เพิ่ม `booking_uid` และ `secret` แบบเดียวกับ save
- ตัดสินความสำเร็จ: HTTP 200/201 และ `resp.text.strip() == "SUCCESS"` เท่านั้น ·
  `NOT_FOUND`/`UNAUTHORIZED`/`ERROR`/ค่าว่าง/HTML/`success` ตัวพิมพ์เล็ก = False พร้อม `logger.warning`
  ที่แนบข้อความตอบตัดไม่เกิน 40 ตัวอักษร · โค้ดเดิมไม่มี log payload จึงไม่มีอะไรต้องปิดบังเพิ่ม และไม่ได้เพิ่ม log payload/secret
- `ai_agent._commit_booking` / `_cancel_booking`: ส่ง `booking_uid=uid` ที่มีอยู่แล้ว (uid จาก `claim_booking` / แถวที่ยกเลิก)
- `main.resync_pending`: ส่ง `booking_uid=row["booking_uid"]` เฉพาะบรรทัดเรียกนี้
- `ai_agent.ask_shop_ai`: เงื่อนไข propose retry เปลี่ยนจาก `_phone_digits(raw_text)` เป็น `_PHONE_IN_TEXT.search(raw_text)`
  regex ใหม่ไม่ต่อตัวเลขข้ามคำ (ขึ้นต้น 0 + ตัวเลข 8–9 หลัก คั่นด้วยช่องว่าง/ขีดได้ไม่เกิน 2 ตัวต่อตำแหน่ง)
  ⇒ เลขข้อ 1–5, ตัวอย่างวันที่ และ 14:30 ไม่ปลอมเป็นเบอร์ · `_phone_digits` ไม่ถูกแก้ (ยังใช้ที่อื่น/เทสต์เดิม) ·
  บรรทัด `logger.warning` เดิมยังทำงานใต้เงื่อนไขใหม่
- `ai_agent._booking_draft_tag_from_tool_calls`: เมื่อได้แท็กจาก `propose_booking` สำเร็จ
  log `[{shop_id}] propose_booking tool call received` หนึ่งบรรทัด (ไม่มีข้อมูลลูกค้า)

เทสต์ใหม่ (สคริปต์ `python`, `tempfile.mkstemp`, mock `httpx.Client` / `httpx.AsyncClient`, ไม่ยิง API/Apps Script จริง):
- `test_sheets_contract.py` S1–S6: uid/action ของ save+cancel · secret อ่านทุกครั้ง/ไม่ตั้ง/ว่าง · strict `SUCCESS` ·
  log ไม่มีค่า secret · caller ส่ง uid ตรงกับ `claim_booking`/แถวที่ยกเลิก
- `test_retry_guard.py` R1–R4: เลขข้อ/วันที่/เวลาไม่ปลอมเป็นเบอร์ · เบอร์จริง (รวมขีด U+2011) ยัง retry ·
  เบอร์คลินิกไม่ถูกแทน · log tool call ไม่มีชื่อ/เบอร์/ข้อมูลลูกค้า
- ผลก่อนแก้: S1–S4/S6 และ R1/R4 ล้มจริง (บันทึกไว้ระหว่าง session) · หลังแก้ผ่านทุก check
- `test_dates` / `check_recap` ยังล้มด้วยข้อจำกัด sandbox เดิม (`mkdtemp` → sqlite unable to open database file — §1) ไม่เกี่ยวกับงานนี้

ข้อจำกัด / ยังไม่ทำ:
- ไม่ได้ทดสอบกับ Apps Script จริงบน prod (ห้ามยิง) ⇒ ยังไม่ยืนยันว่าสคริปต์ใหม่ตอบ `SUCCESS`/302 ตามสัญญาทุกเส้นทาง
- การถอด `"action": "book"` อาศัยสัญญาว่า `create` คือค่าเริ่มต้น; ถ้ามีสคริปต์เก่าที่รอ `book` ที่ไหน ต้องเพิ่ม action กลับเฉพาะที่นั่น
- `NOT_FOUND` ถูกนับเป็น False ⇒ `_commit_booking` จะ `mark_failed` และ resync ซ้ำได้ (พฤติกรรมเดิมเมื่อชีตตอบไม่สำเร็จ)
  ยังไม่แยกให้แอดมินรู้ว่า "ไม่พบแถว" ต่างจาก "สคริปต์ล่ม"
