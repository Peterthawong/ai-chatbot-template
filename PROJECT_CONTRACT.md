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
