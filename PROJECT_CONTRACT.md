# PROJECT CONTRACT — Dental Chatbot Phase 2

## บริบท
- ทีม: 2 คน (Human Lead + Deepseek V.4 Flash)
- Repo: ai-chatbot-template (flat monolith, SQLite, FastAPI)
- Phase 1 กำลังทำ: chatbot + RAG + booking + guard (test_guard.py)
- Phase 2 กำลังทำ: Medical-Grade Reliability

## หลักการที่ห้ามละเมิด (NON-NEGOTIABLE)
1. AI ห้ามเขียน DB โดยตรง — emit JSON intent เท่านั้น
2. ห้าม UPDATE/DELETE ใน appointment_commits — append-only
3. ทุก write ผ่าน BookingEngine.push() + validator เท่านั้น
4. ถ้า RAG ไม่มี source → handover to admin (ห้ามเดา)
5. ห้ามแตะ sheets_service.py จนถึง Sprint 2

## สิ่งที่ห้ามทำ (ANTI-SCOPE)
- ห้าม refactor นอก module ที่ระบุใน task
- ห้ามเพิ่ม dependency ใหม่โดยไม่ขออนุญาต
- ห้ามเขียน abstraction layer "เผื่ออนาคต"
- ห้ามลบ test เดิม (ย้ายได้เท่านั้น)
- ห้ามเปลี่ยน behavior ของ ai_agent.py ใน Sprint 1

## Definition of Done (ทุก task)
- [ ] Code รันผ่าน pytest ทั้งหมด
- [ ] มี unit test ครอบ reject reason ใหม่ (ถ้ามี)
- [ ] Commit message ตาม pattern: feat(module): / test(module): / fix(module):
- [ ] ไม่มี print() — ใช้ logging เท่านั้น
- [ ] อัปเดต HANDOFF_DEV.md ถ้าเปลี่ยน interface

## รูปแบบการตอบกลับ
- ถ้า task ไม่ชัด → ถามก่อน ห้ามเดา
- ถ้าต้องแตะไฟล์นอก scope → ขออนุญาตก่อน
- ถ้าเจอ bug นอก scope → บันทึกใน HANDOFF_DEV.md ห้ามแก้เอง

## บทเรียนจาก Phase 1 (บังคับใช้)
เกิดจากความผิดพลาดจริงใน Phase 1 ไม่ใช่ทฤษฎี

1. **Patch script ต้อง `compile()` ก่อน `write_text()` เสมอ**
   สคริปต์ที่แก้ไฟล์ .py ต้องประกอบสตริงทั้งไฟล์แล้ว `compile(out, path, "exec")` ก่อนเขียน
   ถ้าไม่ผ่านให้ raise แล้วจบ — ไฟล์จริงต้องไม่ถูกแตะด้วยสคริปต์ที่ยังไม่ผ่าน compile
   (Phase 1 กันไฟล์ ai_agent.py พังได้ 3 ครั้งด้วยวิธีนี้)
   ไฟล์ .md/.sql ไม่ใช้ `compile()` — ใช้การนับ anchor + เขียนตรง

2. **หลัง commit ทุกครั้งต้อง `git show --stat HEAD`**
   ตรวจว่าไฟล์ที่ตั้งใจแก้อยู่ใน commit จริงและจำนวนไฟล์ตรง
   (Phase 1 พบว่า db.py ถูก commit ปนไปกับอีกเรื่อง เพราะ `git add` ค้างจากรอบก่อน
   โดยสังเกตจาก "1 file changed" ที่ไม่ตรงความคาดหมาย)

3. **`git add` ต้องระบุชื่อไฟล์ ไม่ใช้ `.`**
   กันไฟล์ทดลอง (patch_*.py, *.out, *.txt) หลุดเข้า commit

4. **อย่ากล่าวว่าสิ่งใดสำเร็จก่อนเห็น output จริง**
   ข้อความ template ที่เรียกมาตรง ๆ ไม่ใช่ผลทดสอบ end-to-end
   การอ่านชื่อฟังก์ชันไม่ใช่การรู้พฤติกรรม — ต้องรันหรืออ่าน source เต็มก่อนสรุป

## บทเรียนจาก Session 2-3 (บังคับใช้)
เกิดจากความผิดพลาดจริงของ AI ใน session 2-3 (3 ธ.ค. 2026) ไม่ใช่ทฤษฎี

5. **ห้ามเขียน anchor แบบ "ต่อท้าย" จากความจำว่าอะไรคือท้ายไฟล์**
   ต้องอ่านท้ายไฟล์จริงก่อน (`Get-Content <file> | Select-Object -Last 5`)
   ผิดจริง 3 ครั้ง: guard "ท้ายไฟล์คือ commit_count" (แต่ patch ก่อนหน้าได้ต่อ `stream_id_for` ไว้แล้ว) ·
   anchor `- strftime` ที่คิดว่าเป็นท้าย §13 (จริง ๆ มี §14–16 ต่อท้าย) ⇒ §17 ไปคั่นกลางเอกสาร

6. **ห้ามตั้งเกณฑ์นับจาก regex ที่ยังไม่ทดสอบกับ output จริง**
   `Select-String "^(PASS|FAIL)"` นับบรรทัดสรุป `FAILED: 0` เป็น check ที่ 28
   ⇒ ถ้าจะนับ ให้ทดสอบ regex กับ output ตัวอย่างก่อน หรือใช้ตัวเลขที่โปรแกรมพิมพ์เอง

7. **patch script ต้องรายงาน anchor ที่ผิดจริง**
   `raise SystemExit("... %d" % i)` ที่ `i` leak จาก loop ก่อนหน้า จะรายงาน anchor ผิดตัวตลอด
   ⇒ ทุก loop ที่อ้าง `i` ต้อง `for i, (old, new) in enumerate(PAIRS, 1)`

8. **เบี่ยงจากสเปกต้องแจ้งก่อน commit ไม่ใช่แก้เงียบ**
   session 3: เปลี่ยนชื่อ `_parse_slot_minutes`→`_hhmm_to_minutes` · เปลี่ยน `return overlaps >= capacity`
   เป็น early exit — ผลลัพธ์เท่ากัน แต่ต้องแจ้งพร้อมเหตุผล ผู้ตรวจจะได้ตัดสินได้

9. **แยกให้ชัดระหว่าง "ไม่พัง" กับ "ทำงาน"**
   guard booking claim: deploy แล้ว ไม่มี false positive ⇒ นั่นคือ "ไม่พัง" ไม่ใช่ "ทำงาน"
   เพราะยังไม่เคยเห็น `reply guard tripped` ใน log เลย — รายงานต้องระบุว่า "ยังไม่พิสูจน์"

10. **ห้ามเขียนค่าที่เปลี่ยนได้ (SHA / จำนวน commit / จำนวนไฟล์หรือ check) ลงเอกสาร**
    ค่าเหล่านี้เปลี่ยนทุกครั้งที่ commit หรือเพิ่มเทสต์ ⇒ เอกสารจะผิดเงียบ ๆ และคนอ่านเอาไปใช้ต่อ
    (หัว HANDOFF เคยปัก SHA ของ origin/main ไว้ แล้วล้าสมัยหลัง push · จำนวนไฟล์/check ที่เคยจดก็ไม่ตรงของจริง)
    ให้เขียน**คำสั่งที่ใช้ดูค่า**แทน: `git log --oneline -1` · `git status -sb` · `Get-ChildItem test_*.py`
    ถ้าจำเป็นต้องเก็บ snapshot ให้ระบุวันที่และคำว่า "ณ ตอนนั้น" — ห้ามให้ผู้อ่านเข้าใจว่าเป็นค่าปัจจุบัน
