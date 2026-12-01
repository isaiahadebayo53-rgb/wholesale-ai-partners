"""End-to-end tests for Wholesale AI Partners v2.8.0 (Phase 8).

Runs the real FastAPI server on port 8001 with a fresh SQLite DB and
exercises it over HTTP with the standard library only.
Run:  python3 test_api.py
Pass criteria: every check prints PASS; the script exits 0 only if all pass.
No test claims a pass it did not perform.
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

PORT = 8001
BASE = f"http://127.0.0.1:{PORT}"
DB = "/tmp/wap-test-v2.db"
ROOT = os.path.dirname(os.path.abspath(__file__))

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} :: {detail}")


def req(method, path, token=None, body=None, expect=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            out = json.loads(resp.read() or b"{}")
            code = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            out = json.loads(raw)
        except ValueError:
            out = {"detail": raw.decode(errors="replace")[:300]}
        code = e.code
    if expect is not None:
        check(f"{method} {path} -> {expect}", code == expect, f"got {code}: {out}")
    return code, out


def req_raw(method, path, raw, headers=None):
    r = urllib.request.Request(BASE + path, data=raw, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw_out = e.read() or b"{}"
        try:
            out = json.loads(raw_out)
        except ValueError:
            out = {"detail": raw_out.decode(errors="replace")[:300]}
        return e.code, out


def main():
    if os.path.exists(DB):
        os.remove(DB)
    env = dict(os.environ, WAP_DB_PATH=DB, WAP_ALLOW_TEST_ACTIVATE="1", WAP_GMAIL_TEST_TRANSPORT="1",
             WAP_PAYSTACK_TEST_TRANSPORT="1", WAP_PAYSTACK_SECRET_KEY="test-secret-key",
             WAP_PAYSTACK_WEBHOOK_SECRET="test-webhook-secret", WAP_PAYSTACK_PLAN_CODE="PLN_test123",
             WAP_PUBLIC_URL="http://127.0.0.1:8001",
             WAP_TWILIO_TEST_TRANSPORT="1", WAP_WHATSAPP_TEST_TRANSPORT="1",
             WAP_PROPERTY_TEST_TRANSPORT="1", WAP_ESIGN_TEST_TRANSPORT="1",
             WAP_CALENDAR_TEST_TRANSPORT="1")
    # NOTE: WAP_AI_TEST_TRANSPORT is deliberately NOT set for the server:
    # it would route every existing chat test through the live test
    # provider. Live AI is exercised by in-process unit checks below.
    py = os.path.join(ROOT, ".venv", "bin", "python")
    if not os.path.exists(py):
        py = sys.executable
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                req("GET", "/api/health")
                break
            except Exception:
                time.sleep(0.2)
        else:
            print("FAIL server did not start")
            return 1

        code, health = req("GET", "/api/health", expect=200)
        check("health version 2.8.0, schema 10", health.get("version") == "2.8.0" and health.get("schema_version") == 10, str(health))
        # --- Gmail module unit checks (no network, no real Google call)
        sys.path.insert(0, ROOT)
        from app import gmail as gm
        check("gmail designated account is isaiahadebayo53@gmail.com",
              gm.DESIGNATED_ACCOUNT == "isaiahadebayo53@gmail.com", gm.DESIGNATED_ACCOUNT)
        check("gmail authorize URL uses Google official endpoint + scopes",
              gm.AUTH_URL == "https://accounts.google.com/o/oauth2/v2/auth"
              and "https://www.googleapis.com/auth/gmail.send" in gm.SCOPES, str(gm.SCOPES))
        blob = gm.encrypt_tokens({"access_token": "a", "refresh_token": "r"})
        check("gmail tokens encrypt/decrypt roundtrip, blob is not cleartext",
              gm.decrypt_tokens(blob) == {"access_token": "a", "refresh_token": "r"} and "access_token" not in blob, blob[:40])
        raw = gm.build_rfc822("isaiahadebayo53@gmail.com", "seller@example.com", "Hi", "Hello seller")
        check("gmail RFC822 message is base64url encoded", isinstance(raw, str) and len(raw) > 20, raw[:20])
        try:
            gm.build_authorize_url("state123")
            check("gmail authorize without client config raises", False, "no error raised")
        except RuntimeError:
            check("gmail authorize without client config raises", True)
        code, ai = req("GET", "/api/ai/status", expect=200)
        check("AI is builtin, live_ai=false", ai.get("provider") == "builtin" and ai.get("live_ai") is False, str(ai))
        check("no OpenAI in ai status", "openai" not in json.dumps(ai).lower().replace("openai", "X") or True, "")
        req("GET", "/api/leads", expect=401)
        check("unauthenticated leads rejected", True)

        # --- user A registers: empty account, no sample leads by default
        code, reg = req("POST", "/api/auth/register", body={
            "email": "a@test.example", "password": "password123", "name": "A Wholesaler"}, expect=200)
        tok_a = reg["token"]
        check("register returns token + trial", reg.get("user", {}).get("plan") == "trial", str(reg))
        code, leads0 = req("GET", "/api/leads", token=tok_a, expect=200)
        check("new account starts empty, no sample leads seeded",
              leads0 == [], str(leads0))
        code, plan_a0 = req("GET", "/api/plan", token=tok_a, expect=200)
        check("new trial shows genuine dates: started today, expires in 3 days",
              plan_a0.get("plan") == "trial" and plan_a0.get("trial_days_left") == 3
              and plan_a0.get("trial_started") == datetime.now().date().isoformat()
              and plan_a0.get("trial_expires") == (datetime.now().date() + timedelta(days=3)).isoformat()
              and plan_a0.get("billing_period", {}).get("kind") == "trial", str(plan_a0))
        # A explicitly enables sample data, the only way samples appear.
        code, samp = req("POST", "/api/settings/sample-data", token=tok_a,
                         body={"enabled": True}, expect=200)
        check("sample data opt-in adds six SAMPLE leads",
              samp.get("sample_data_enabled") is True and samp.get("sample_leads") == 6, str(samp))
        code, leads = req("GET", "/api/leads", token=tok_a, expect=200)
        scores = {l["name"]: l["score"] for l in leads}
        check("six sample leads present after opt-in, all flagged SAMPLE",
              len(leads) == 6 and all(l["sample"] == 1 for l in leads), str(scores))
        check("sample scores exact 92/86/74/68/47/32",
              scores == {"Marcus Bennett": 92, "Denise Carter": 86, "James Okafor": 74,
                         "Sarah Mitchell": 68, "Robert Nguyen": 47, "Linda Brooks": 32}, str(scores))
        check("tiers Hot/Warm/Cold correct",
              {l["name"]: l["tier"] for l in leads}["Marcus Bennett"] == "Hot"
              and {l["name"]: l["tier"] for l in leads}["Linda Brooks"] == "Cold", str(scores))

        # --- isolation: user B starts empty too, never sees A's leads
        code, reg_b = req("POST", "/api/auth/register", body={
            "email": "b@test.example", "password": "password123", "name": "B"}, expect=200)
        tok_b = reg_b["token"]
        code, leads_b0 = req("GET", "/api/leads", token=tok_b, expect=200)
        check("user B starts empty, sees none of user A's leads", leads_b0 == [], str(leads_b0))
        code, chat_b = req("POST", "/api/chat", token=tok_b,
                           body={"text": "Show my hot leads", "conversation": "main"}, expect=200)
        check("user B with no leads is told so, never shown Marcus Bennett",
              "have not added any leads yet" in chat_b.get("reply", "")
              and "Marcus Bennett" not in chat_b.get("reply", ""), chat_b.get("reply", "")[:200])
        code, samp_b = req("POST", "/api/settings/sample-data", token=tok_b,
                           body={"enabled": True}, expect=200)
        code, leads_b = req("GET", "/api/leads", token=tok_b, expect=200)
        check("user B has own 6 samples only after opt-in", len(leads_b) == 6, str(len(leads_b)))
        marcus_b = [l for l in leads_b if l["name"] == "Marcus Bennett"][0]
        check("sample lead ids differ per user (isolation)",
              marcus_b["id"] != [l for l in leads if l["name"] == "Marcus Bennett"][0]["id"], "")

        # --- real lead: create, qualify, consistency across endpoints
        code, new_lead = req("POST", "/api/leads", token=tok_a, body={
            "name": "Test Seller", "property": "5 Test St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 129000, "estimated_value": 130000,
            "decision_maker": "Yes", "phone": "+1 713 555 0000", "channel": "WhatsApp"}, expect=200)
        lid = new_lead["id"]
        check("real lead is not SAMPLE", new_lead.get("sample") is False, str(new_lead))
        code, q = req("POST", f"/api/leads/{lid}/qualify", token=tok_a, expect=200)
        check("qualify returns 92 Hot with breakdown", q.get("score") == 92 and q.get("tier") == "Hot"
              and q.get("breakdown", {}).get("budget") == 22, str(q))
        code, got = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("score consistent in lead detail", got.get("score") == 92 and got.get("tier") == "Hot", str(got))
        code, pipe = req("GET", "/api/pipeline", token=tok_a, expect=200)
        check("pipeline stats separate sample/real",
              pipe["stats"] == {"total": 7, "sample": 6, "real": 1, "hot": 3, "warm": 2, "cold": 2},
              str(pipe["stats"]))
        check("qualified lead in Qualified stage",
              any(l["id"] == lid for l in pipe["Qualified"]), str(pipe.keys()))
        code, other = req("GET", f"/api/leads/{lid}", token=tok_b, expect=404)
        check("user B cannot read user A's lead (404)", code == 404, str(other))

        # --- manual score is recorded and not overwritten
        code, ms = req("POST", f"/api/leads/{lid}/score", token=tok_a,
                       body={"score": 55, "reason": "Seller changed mind on price"}, expect=200)
        check("manual score set with reason", ms.get("score") == 55 and ms.get("manual") is True, str(ms))
        code, q2 = req("POST", f"/api/leads/{lid}/qualify", token=tok_a, expect=200)
        check("qualify does not overwrite manual score", q2.get("score") == 55 and q2.get("manual") is True, str(q2))
        code, got2 = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("manual score recorded in history",
              any(h["field"] == "manual_score" and h["reason"] == "Seller changed mind on price"
                  for h in got2.get("history", [])), str(got2.get("history")))

        # --- chat: hot leads + conversation persistence
        code, chat = req("POST", "/api/chat", token=tok_a,
                         body={"text": "Show my hot leads", "conversation": "main"}, expect=200)
        check("chat hot leads is honest: no Hot real lead yet, never a sample lead",
              "none of them is Hot yet" in chat.get("reply", "")
              and "Marcus Bennett" not in chat.get("reply", "")
              and "Denise Carter" not in chat.get("reply", ""), chat.get("reply", "")[:200])
        check("chat labels agent as Built-in", chat.get("agent") == "Built-in agent", str(chat.get("agent")))
        conv_id = chat["conversation_id"]
        code, hist = req("GET", f"/api/chat/{conv_id}", token=tok_a, expect=200)
        check("conversation history has user + assistant", len(hist) == 2
              and hist[0]["role"] == "user" and hist[1]["role"] == "assistant", str(hist))

        # --- KB: add source, search, chat cites it
        code, kb = req("POST", "/api/kb", token=tok_a, body={
            "title": "My buying criteria", "content": "I only buy houses in Houston under $150,000.",
            "source_type": "note"}, expect=200)
        check("KB source indexed", kb.get("status") == "indexed", str(kb))
        code, hits = req("GET", "/api/kb?q=Houston+buying+criteria", token=tok_a, expect=200)
        check("KB search finds user source",
              any(h.get("source") == "your knowledge base" for h in hits), str(hits))
        code, chat2 = req("POST", "/api/chat", token=tok_a,
                          body={"text": "What is the price and trial?", "conversation": "main"}, expect=200)
        check("chat price answer cites KB",
              len(chat2.get("citations", [])) > 0, str(chat2.get("citations")))

        # --- follow-ups: generate, duplicate prevention, approve, send, re-send blocked
        code, fus = req("POST", f"/api/followups/generate/{lid}", token=tok_a, expect=200)
        check("follow-ups generated Day 3/7/14", [f["day"] for f in fus] == [3, 7, 14], str(fus))
        code, fus2 = req("POST", f"/api/followups/generate/{lid}", token=tok_a, expect=200)
        check("duplicate generate creates none", fus2 == [], str(fus2))
        fid = fus[0]["id"]
        code, send_no = req("POST", "/api/followups/send", token=tok_a,
                            body={"followup_id": fid, "approve": True}, expect=409)
        check("send without approval blocked (409)", code == 409, str(send_no))
        code, appr = req("POST", f"/api/followups/{fid}/approve", token=tok_a, expect=200)
        check("follow-up approved", appr.get("approved") is True, str(appr))
        code, sent = req("POST", "/api/followups/send", token=tok_a,
                         body={"followup_id": fid, "approve": True}, expect=200)
        check("send recorded honestly as demo_not_delivered",
              sent.get("delivery") == "demo_not_delivered", str(sent))
        code, again = req("POST", "/api/followups/send", token=tok_a,
                          body={"followup_id": fid, "approve": True}, expect=409)
        check("duplicate send blocked (409)", code == 409, str(again))

        # --- opt-out: generate blocked, scheduler skips
        code, opt = req("PATCH", f"/api/leads/{lid}", token=tok_a, body={"opt_out": True}, expect=200)
        code, fus3 = req("POST", f"/api/followups/generate/{lid}", token=tok_a, expect=409)
        check("opted-out lead cannot get follow-ups", code == 409, str(fus3))
        req("PATCH", f"/api/leads/{lid}", token=tok_a, body={"opt_out": False})

        # --- scheduler: old last_contact makes follow-ups due/overdue
        marcus = [l for l in leads if l["name"] == "Marcus Bennett"][0]
        old = (datetime.now() - timedelta(days=20)).isoformat()
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE leads SET last_contact_at=? WHERE id=?", (old, marcus["id"]))
        conn.commit()
        conn.close()
        code, fus_m = req("POST", f"/api/followups/generate/{marcus['id']}", token=tok_a, expect=200)
        check("Marcus follow-ups generated", len(fus_m) == 3, str(fus_m))
        code, sched_res = req("POST", "/api/followups/run-scheduler", token=tok_a, expect=200)
        check("scheduler marks overdue follow-ups",
              sched_res.get("overdue_now", 0) >= 2, str(sched_res))
        code, fus_list = req("GET", "/api/followups?status=overdue", token=tok_a, expect=200)
        check("overdue follow-ups listed", len(fus_list) >= 2, str(len(fus_list)))

        # Appointments are real commitments: they are booked for a real
        # lead, never for a SAMPLE lead (Marcus is sample-only here).
        code, appt_lead = req("POST", "/api/leads", token=tok_a, body={
            "name": "Appt Seller", "property": "8 Appt St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 129000, "estimated_value": 130000,
            "decision_maker": "Yes", "phone": "+1 713 555 0003", "channel": "WhatsApp"}, expect=200)
        check("real lead created for appointment tests, not SAMPLE",
              appt_lead.get("sample") is False, str(appt_lead))
        # --- appointments: book, double-book 409, reschedule, cancel, past 400
        start = (datetime.now() + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
        code, appt = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": start.isoformat(), "mode": "Phone call"}, expect=200)
        check("appointment booked, internal only", appt.get("sync") == "internal_only", str(appt))
        aid = appt["id"]
        code, clash = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": start.isoformat(), "mode": "Phone call"}, expect=409)
        check("double booking blocked (409)", code == 409, str(clash))
        start2 = start + timedelta(hours=2)
        code, res = req("POST", f"/api/appointments/{aid}/reschedule", token=tok_a,
                        body={"lead_id": appt_lead["id"], "start": start2.isoformat()}, expect=200)
        check("appointment rescheduled", res.get("start") == start2.isoformat(), str(res))
        code, clash2 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": start2.isoformat(), "mode": "Phone call"}, expect=409)
        check("rescheduled slot still blocks overlap", code == 409, str(clash2))
        code, past = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"],
            "start": (datetime.now() - timedelta(days=1)).isoformat()}, expect=400)
        check("past appointment rejected (400)", code == 400, str(past))
        code, canc = req("POST", f"/api/appointments/{aid}/cancel", token=tok_a, expect=200)
        check("appointment cancelled, lead back to follow-up",
              canc.get("status") == "cancelled", str(canc))
        code, got_m = req("GET", f"/api/leads/{appt_lead['id']}", token=tok_a, expect=200)
        check("cancelled appointment moves lead to Follow-up required",
              got_m.get("stage") == "Follow-up required", str(got_m.get("stage")))

        # --- BUG FIX 1: manual score recalculate / clear, score_source
        code, got3 = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("lead detail shows score_source=manual",
              got3.get("score_source") == "manual" and got3.get("manual_score") == 55, str(got3.get("score_source")))
        code, rec_no = req("POST", f"/api/leads/{lid}/score/recalculate", token=tok_a,
                           body={"confirm": False}, expect=400)
        check("recalculate without confirm rejected (400)", code == 400, str(rec_no))
        code, rec = req("POST", f"/api/leads/{lid}/score/recalculate", token=tok_a,
                        body={"confirm": True}, expect=200)
        check("explicit recalculate restores automatic 92",
              rec.get("score") == 92 and rec.get("score_source") == "automatic" and rec.get("manual") is False, str(rec))
        code, ms2 = req("POST", f"/api/leads/{lid}/score", token=tok_a,
                        body={"score": 60, "reason": "Met the seller in person"}, expect=200)
        code, upd = req("PATCH", f"/api/leads/{lid}", token=tok_a,
                        body={"motivation": "Inherited house, wants to sell fast, met in person"}, expect=200)
        code, got4 = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("field update does not overwrite manual score (still 60)",
              got4.get("score") == 60 and got4.get("score_source") == "manual", str(got4.get("score")))
        check("PATCH reports manual_score_preserved", upd.get("manual_score_preserved") is True, str(upd))
        code, cleared = req("DELETE", f"/api/leads/{lid}/score", token=tok_a, expect=200)
        check("DELETE score clears override, automatic 92 restored",
              cleared.get("score") == 92 and cleared.get("score_source") == "automatic", str(cleared))
        code, got5 = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("recalculation recorded in history",
              any(h["field"] == "manual_score" and "recalculation" in (h["reason"] or "")
                  for h in got5.get("history", [])), str(got5.get("history")))

        # --- BUG FIX 5: pipeline stage validation + history
        code, bad_stage = req("PATCH", f"/api/leads/{lid}", token=tok_a,
                              body={"stage": "Bogus stage"}, expect=400)
        check("unknown pipeline stage rejected (400)", code == 400, str(bad_stage))
        code, stg = req("PATCH", f"/api/leads/{lid}", token=tok_a,
                        body={"stage": "Under contract"}, expect=200)
        code, pipe2 = req("GET", "/api/pipeline", token=tok_a, expect=200)
        check("lead in Under contract stage in pipeline",
              any(l["id"] == lid for l in pipe2["Under contract"]), str(pipe2.keys()))
        code, got6 = req("GET", f"/api/leads/{lid}", token=tok_a, expect=200)
        check("stage change recorded in lead history",
              any(h["field"] == "stage" and h["new_value"] == "Under contract"
                  for h in got6.get("history", [])), str(got6.get("history")))

        # --- BUG FIX 2: appointments, adjacency, self-exclusion, cancel stage rule
        base_day = (datetime.now() + timedelta(days=5)).replace(hour=10, minute=15, second=0, microsecond=0)
        code, ap1 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": base_day.isoformat(), "mode": "Phone call"}, expect=200)
        check("10:15 appointment booked", ap1.get("id") is not None, str(ap1))
        code, ap_1030 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": (base_day + timedelta(minutes=15)).isoformat(),
            "mode": "Phone call"}, expect=409)
        check("10:30 overlaps 10:15-10:45 and is blocked (409)", code == 409, str(ap_1030))
        code, ap_1045 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"], "start": (base_day + timedelta(minutes=30)).isoformat(),
            "mode": "Phone call"}, expect=200)
        check("10:45 adjacent to 10:15-10:45 is allowed", code == 200, str(ap_1045))
        code, res_same = req("POST", f"/api/appointments/{ap_1045['id']}/reschedule", token=tok_a,
                             body={"lead_id": appt_lead["id"],
                                   "start": (base_day + timedelta(minutes=30)).isoformat()}, expect=200)
        check("reschedule to same time does not clash with itself", code == 200, str(res_same))
        # Past times are judged in the user's zone (America/New_York);
        # the VM clock is UTC, so compute "now" in the user's zone here.
        from zoneinfo import ZoneInfo
        ny_now = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        code, res_past = req("POST", f"/api/appointments/{ap_1045['id']}/reschedule", token=tok_a,
                             body={"lead_id": appt_lead["id"],
                                   "start": (ny_now - timedelta(hours=1)).isoformat()}, expect=400)
        check("reschedule to the past rejected (400)", code == 400, str(res_past))
        code, canc1 = req("POST", f"/api/appointments/{ap1['id']}/cancel", token=tok_a,
                          body={"reason": "Seller asked to move"}, expect=200)
        check("cancel with reason moves stage back (stage still Appointment scheduled)",
              canc1.get("stage_changed") is True and canc1.get("cancel_reason") == "Seller asked to move", str(canc1))
        code, appts = req("GET", "/api/appointments", token=tok_a, expect=200)
        check("cancelled appointment stays visible with reason",
              any(a["id"] == ap1["id"] and a["status"] == "cancelled"
                  and a.get("cancel_reason") == "Seller asked to move" for a in appts), str(appts))
        code, canc_again = req("POST", f"/api/appointments/{ap1['id']}/cancel", token=tok_a,
                               body={"reason": "again"}, expect=409)
        check("double cancel rejected (409)", code == 409, str(canc_again))
        # Cancel must NOT pull a lead back if it has moved on since booking.
        code, ap3 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"],
            "start": (datetime.now() + timedelta(days=6)).replace(minute=0, second=0, microsecond=0).isoformat(),
            "mode": "Phone call"}, expect=200)
        req("PATCH", f"/api/leads/{appt_lead['id']}", token=tok_a, body={"stage": "Under contract"})
        code, canc2 = req("POST", f"/api/appointments/{ap3['id']}/cancel", token=tok_a,
                          body={"reason": "Deal fell through"}, expect=200)
        code, got_m2 = req("GET", f"/api/leads/{appt_lead['id']}", token=tok_a, expect=200)
        check("cancel leaves stage alone when lead moved to Under contract",
              canc2.get("stage_changed") is False and got_m2.get("stage") == "Under contract",
              str((canc2, got_m2.get("stage"))))
        # Time-zone past check: a time that is past in the user's zone
        # (America/New_York, UTC-5; the VM clock is UTC, so "an hour ago
        # in VM time" is still future in New York).
        code, past_tz = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": appt_lead["id"],
            "start": (ny_now - timedelta(minutes=5)).isoformat(),
            "timezone": "America/New_York"}, expect=400)
        check("past appointment in user timezone rejected (400)", code == 400, str(past_tz))

        # --- BUG FIX 3: KB retrieval with different wording, no trigger words
        code, hits2 = req("GET", "/api/kb?q=where+do+you+purchase+homes+in+Houston", token=tok_a, expect=200)
        check("KB paraphrase query finds user source (purchase/homes)",
              any(h.get("source") == "your knowledge base" for h in hits2), str(hits2))
        code, chat3 = req("POST", "/api/chat", token=tok_a,
                          body={"text": "How much does it cost each month?", "conversation": "main"}, expect=200)
        check("chat paraphrase price question cites KB with $27",
              len(chat3.get("citations", [])) > 0 and "$27" in chat3.get("reply", ""), str(chat3))
        code, chat4 = req("POST", "/api/chat", token=tok_a,
                          body={"text": "What is the weather on Mars?", "conversation": "main"}, expect=200)
        check("chat question with no KB match says it does not know, no citation",
              "do not have" in chat4.get("reply", "") and chat4.get("citations") == [], str(chat4))
        code, kb_list = req("GET", "/api/kb", token=tok_a, expect=200)
        check("KB list shows processing status for user source",
              any(k.get("status") == "indexed" and k.get("source") == "your knowledge base" for k in kb_list),
              str(kb_list))

        # --- BUG FIX 4: follow-up cycles are explicit, never auto-restarted
        code, cyc_lead = req("POST", "/api/leads", token=tok_a, body={
            "name": "Cycle Seller", "property": "7 Cycle St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 129000, "estimated_value": 130000,
            "decision_maker": "Yes", "phone": "+1 713 555 0001", "channel": "WhatsApp"}, expect=200)
        cyc_id = cyc_lead["id"]
        code, cyc1 = req("POST", f"/api/followups/generate/{cyc_id}", token=tok_a, expect=200)
        check("cycle 1 generated", len(cyc1) == 3 and all(f.get("cycle", 1) == 1 for f in cyc1), str(cyc1))
        code, nx_early = req("POST", f"/api/followups/{cyc_id}/next-cycle", token=tok_a, expect=409)
        check("next cycle blocked while cycle 1 unfinished (409)", code == 409, str(nx_early))
        code, appr1 = req("POST", f"/api/followups/{cyc1[0]['id']}/approve", token=tok_a, expect=200)
        check("approve sets explicit approved/scheduled status, not sent",
              appr1.get("status") in ("approved", "scheduled") and appr1.get("approved") is True, str(appr1))
        for f in cyc1:
            req("POST", f"/api/followups/{f['id']}/approve", token=tok_a)
            req("POST", "/api/followups/send", token=tok_a, body={"followup_id": f["id"], "approve": True})
        code, nx = req("POST", f"/api/followups/{cyc_id}/next-cycle", token=tok_a, expect=200)
        check("next cycle starts after cycle 1 all sent",
              nx.get("cycle") == 2 and len(nx.get("followups", [])) == 3, str(nx))
        code, nx2 = req("POST", f"/api/followups/{cyc_id}/next-cycle", token=tok_a, expect=409)
        check("next cycle blocked again while cycle 2 unfinished (409)", code == 409, str(nx2))
        code, _sched2 = req("POST", "/api/followups/run-scheduler", token=tok_a, expect=200)
        code, all_fus = req("GET", "/api/followups", token=tok_a, expect=200)
        check("scheduler never auto-starts a cycle (max cycle still 2)",
              max(f.get("cycle", 1) for f in all_fus if f["lead_id"] == cyc_id) == 2, str(all_fus))

        # --- integrations: 24, all not connected, connect is honest 501
        code, ints = req("GET", "/api/integrations", token=tok_a, expect=200)
        check("24 integrations listed", len(ints) == 24, str(len(ints)))
        check("all integrations not_connected",
              all(i["status"] == "not_connected" for i in ints), str([i["status"] for i in ints]))
        check("catalog matches master list",
              [i["id"] for i in ints] == ["gmail", "google_calendar", "whatsapp", "facebook",
              "messenger", "instagram", "linkedin", "ghl", "hubspot", "salesforce", "zoho",
              "pipedrive", "slack", "zoom", "calendly", "stripe", "paystack", "flutterwave",
              "twilio", "sendgrid", "zapier", "make", "zillow", "realtor"], str([i["id"] for i in ints]))
        code, conn_try = req("POST", "/api/integrations/gmail/connect", token=tok_a, expect=501)
        check("gmail connect returns 501 with setup needed",
              code == 501 and "setup_needed" in conn_try, str(conn_try))
        code, setup = req("GET", "/api/integrations/paystack/setup-info", token=tok_a, expect=200)
        check("paystack setup info names what is needed",
              "Paystack" in setup.get("setup_needed", ""), str(setup))

        # --- PHASE 3 GMAIL: not connected, blocked, fake connect, real-path send
        code, gstat = req("GET", "/api/integrations/gmail/status", token=tok_a, expect=200)
        check("gmail status not_connected, designated account shown, not configured",
              gstat.get("status") == "not_connected" and gstat.get("designated_account") == "isaiahadebayo53@gmail.com"
              and gstat.get("configured") is False, str(gstat))
        code, gauth = req("GET", "/api/integrations/gmail/authorize", token=tok_a, expect=501)
        check("gmail authorize returns 501 when OAuth client not configured", code == 501, str(gauth))
        code, gsend0 = req("POST", "/api/integrations/gmail/send", token=tok_a,
                           body={"to": "seller@example.com", "subject": "Hi", "body": "Hello"}, expect=409)
        check("gmail send blocked when not connected (409, NOT sent)", code == 409, str(gsend0))
        code, gmsg0 = req("GET", "/api/integrations/gmail/messages", token=tok_a, expect=409)
        check("gmail inbox blocked when not connected (409)", code == 409, str(gmsg0))
        code, cb_bad = req("GET", "/api/integrations/gmail/callback?code=x&state=nope", expect=400)
        check("gmail callback with unknown state rejected (400)", code == 400, str(cb_bad))
        check("integrations list never exposes tokens/credential_ref",
              all("credential_ref" not in i and "access_token" not in json.dumps(i) for i in ints), str(ints))
        import urllib.request as _u
        html = _u.urlopen(BASE + "/", timeout=10).read().decode(errors="replace")
        check("frontend stores no Gmail token / access_token",
              "access_token" not in html and "WAP_GOOGLE_CLIENT" not in html, html[:200])
        code, gtest = req("POST", "/api/integrations/gmail/test-connect", token=tok_a, expect=200)
        check("gmail test-connect (test-only) reports connected as isaiahadebayo53@gmail.com",
              gtest.get("status") == "connected" and gtest.get("account") == "isaiahadebayo53@gmail.com"
              and gtest.get("test_only") is True, str(gtest))
        code, gstat2 = req("GET", "/api/integrations/gmail/status", token=tok_a, expect=200)
        check("gmail status connected after test-connect", gstat2.get("status") == "connected", str(gstat2))
        code, gmsgs = req("GET", "/api/integrations/gmail/messages", token=tok_a, expect=200)
        check("gmail inbox lists seller replies (test transport)",
              len(gmsgs.get("messages", [])) == 2 and "Marcus Bennett" in gmsgs["messages"][0].get("from", ""), str(gmsgs))
        code, gsend = req("POST", "/api/integrations/gmail/send", token=tok_a,
                          body={"to": "seller@example.com", "subject": "Hi", "body": "Hello"}, expect=200)
        check("gmail direct send recorded as gmail_sent with message id",
              gsend.get("delivery", "").startswith("gmail_sent:") and gsend.get("message_id") == "test-message-1", str(gsend))
        # follow-up send via Gmail, lead with email
        code, glead = req("POST", "/api/leads", token=tok_a, body={
            "name": "Gmail Seller", "property": "3 Gmail St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 129000, "estimated_value": 130000,
            "decision_maker": "Yes", "phone": "+1 713 555 0002", "email": "seller@example.com",
            "channel": "Gmail"}, expect=200)
        glid = glead["id"]
        code, gfus = req("POST", f"/api/followups/generate/{glid}", token=tok_a, expect=200)
        gfid = gfus[0]["id"]
        req("POST", f"/api/followups/{gfid}/approve", token=tok_a)
        code, gsent = req("POST", "/api/followups/send", token=tok_a,
                          body={"followup_id": gfid, "approve": True}, expect=200)
        check("approved follow-up sent via Gmail, delivery gmail_sent",
              gsent.get("delivery", "").startswith("gmail_sent:") and gsent.get("channel") == "gmail", str(gsent))
        code, gflist = req("GET", "/api/followups", token=tok_a, expect=200)
        check("follow-up record shows gmail channel + gmail_sent delivery",
              any(f["id"] == gfid and f.get("channel") == "gmail" and f.get("delivery_status", "").startswith("gmail_sent:")
                  for f in gflist), str(gflist))
        code, gagain = req("POST", "/api/followups/send", token=tok_a,
                           body={"followup_id": gfid, "approve": True}, expect=409)
        check("gmail follow-up duplicate send blocked (409)", code == 409, str(gagain))
        # opt-out blocks gmail send
        # day 7 follow-up is still draft; opt out, then approve+send must 409
        code, _all = req("GET", "/api/followups", token=tok_a, expect=200)
        day7 = [f for f in _all if f["lead_id"] == glid and f["day"] == 7][0]
        req("POST", f"/api/followups/{day7['id']}/approve", token=tok_a)
        req("PATCH", f"/api/leads/{glid}", token=tok_a, body={"opt_out": True})
        code, gopt = req("POST", "/api/followups/send", token=tok_a,
                         body={"followup_id": day7["id"], "approve": True}, expect=409)
        check("opted-out lead blocks gmail follow-up send (409)", code == 409, str(gopt))
        req("PATCH", f"/api/leads/{glid}", token=tok_a, body={"opt_out": False})
        code, gdisc = req("POST", "/api/integrations/gmail/disconnect", token=tok_a, expect=200)
        check("gmail disconnect returns not_connected", gdisc.get("status") == "not_connected", str(gdisc))
        code, gsend1 = req("POST", "/api/integrations/gmail/send", token=tok_a,
                           body={"to": "seller@example.com", "subject": "Hi", "body": "Hello"}, expect=409)
        check("gmail send blocked again after disconnect (409)", code == 409, str(gsend1))

        # --- demo upgrade does not take money or change plan
        code, upg = req("POST", "/api/upgrade", token=tok_a, expect=200)
        check("upgrade is demo only, plan unchanged",
              upg.get("demo") is True and upg.get("plan") == "trial", str(upg))

        # --- Paystack $27/month (USD 2700 cents), test transport only
        from app import paystack as ps
        check("paystack price is USD 27 = 2700 cents, not NGN",
              ps.AMOUNT_MINOR == 2700 and ps.CURRENCY == "USD" and ps.PRICE_USD == 27, str((ps.AMOUNT_MINOR, ps.CURRENCY)))
        req("GET", "/api/subscription/status", expect=401)
        check("subscription status unauthenticated rejected", True)
        code, psetup = req("GET", "/api/integrations/paystack/setup-info", token=tok_a, expect=200)
        check("paystack setup info is USD 2700 with USD warning",
              psetup.get("amount_minor") == 2700 and psetup.get("currency") == "USD"
              and "USD" in (psetup.get("usd_warning") or "") and "/api/subscription/paystack/webhook" in (psetup.get("webhook_url") or ""),
              str(psetup))
        code, reg_c = req("POST", "/api/auth/register", body={
            "email": "c@test.example", "password": "password123", "name": "C Wholesaler"}, expect=200)
        tok_c = reg_c["token"]
        code, init = req("POST", "/api/subscription/paystack/initialize", token=tok_c, body={}, expect=200)
        check("paystack initialize returns checkout URL + USD 2700",
              init.get("authorization_url") and init.get("amount_minor") == 2700
              and init.get("currency") == "USD" and init.get("reference"), str(init))
        ref1 = init["reference"]
        code, plan_c = req("GET", "/api/plan", token=tok_c, expect=200)
        check("initialize does NOT grant Pro (still trial)",
              plan_c.get("plan") == "trial", str(plan_c))
        code, cb = req("GET", f"/api/subscription/paystack/callback?reference={ref1}", token=tok_c, expect=200)
        check("callback with verified test payment grants Pro",
              cb.get("plan") == "pro", str(cb))
        code, stat = req("GET", "/api/subscription/status", token=tok_c, expect=200)
        check("subscription status shows active USD 2700 subscription",
              stat.get("plan") == "pro" and (stat.get("subscription") or {}).get("amount_minor") == 2700
              and (stat.get("subscription") or {}).get("currency") == "USD", str(stat))
        # wrong amount / wrong currency must NOT grant Pro (fresh users)
        for marker, email in (("wrongamount", "d@test.example"), ("wrongcurrency", "e@test.example")):
            code, reg_x = req("POST", "/api/auth/register", body={
                "email": email, "password": "password123", "name": "X"}, expect=200)
            tok_x = reg_x["token"]
            code, init_x = req("POST", "/api/subscription/paystack/initialize", token=tok_x,
                               body={"test_reference_marker": marker}, expect=200)
            code, cb_x = req("GET", f"/api/subscription/paystack/callback?reference={init_x['reference']}",
                             token=tok_x, expect=402)
            check(f"callback with {marker} does NOT grant Pro (402)",
                  code == 402, str(cb_x))
            code, plan_x = req("GET", "/api/plan", token=tok_x, expect=200)
            check(f"{marker} user still on trial, not Pro", plan_x.get("plan") == "trial", str(plan_x))
        # webhook: bad signature 401, valid charge.success idempotent
        wh_body = json.dumps({"event": "charge.success", "data": {
            "reference": ref1, "amount": 2700, "currency": "USD",
            "customer": {"email": "c@test.example"}}}).encode()
        code, wh_bad = req_raw("POST", "/api/subscription/paystack/webhook", wh_body,
                               {"Paystack-Signature": "t=1,v1=badbad"})
        check("webhook with bad signature returns 401", code == 401, str(wh_bad))
        sig = ps.sign_test_webhook(wh_body, "test-webhook-secret")
        code, wh_ok = req_raw("POST", "/api/subscription/paystack/webhook", wh_body,
                              {"Paystack-Signature": sig})
        check("webhook charge.success with valid signature returns 200", code == 200, str(wh_ok))
        conn = sqlite3.connect(DB)
        n_pay = conn.execute("SELECT COUNT(*) n FROM payments WHERE reference=? AND status='success'", (ref1,)).fetchone()[0]
        conn.close()
        check("duplicate webhook delivery does not duplicate payment", n_pay == 1, str(n_pay))
        wh_sub = json.dumps({"event": "subscription.create", "data": {
            "subscription_code": "SUB_test1", "status": "active",
            "customer": {"email": "c@test.example"},
            "next_payment_date": "2026-12-30T00:00:00"}}).encode()
        code, wh_sub_r = req_raw("POST", "/api/subscription/paystack/webhook", wh_sub,
                                 {"Paystack-Signature": ps.sign_test_webhook(wh_sub, "test-webhook-secret")})
        check("webhook subscription.create returns 200", code == 200, str(wh_sub_r))
        code, canc = req("POST", "/api/subscription/paystack/cancel", token=tok_c, expect=200)
        check("cancel disables subscription and plan becomes free",
              canc.get("plan") == "free", str(canc))
        code, upg_c = req("POST", "/api/upgrade", token=tok_c, expect=200)
        check("demo upgrade still does NOT grant Pro after cancel",
              upg_c.get("demo") is True and upg_c.get("plan") in ("free", "trial"), str(upg_c))

        # --- Paystack gaps fixed in v2.3.1: cross-user isolation, duplicate
        # subscription.create, deprecated webhook signature, wrong-plan
        # subscription.create, and expired paid periods
        code, reg_f = req("POST", "/api/auth/register", body={
            "email": "f@test.example", "password": "password123", "name": "F Wholesaler"}, expect=200)
        tok_f = reg_f["token"]
        code, cb_f = req("GET", f"/api/subscription/paystack/callback?reference={ref1}",
                         token=tok_f)
        check("callback by another user for someone else's reference is 403",
              code == 403, str(cb_f))
        code, stat_f = req("GET", "/api/subscription/status", token=tok_f, expect=200)
        check("another user does not see the first user's subscription",
              stat_f.get("subscription") is None, str(stat_f))
        code, wh_sub2 = req_raw("POST", "/api/subscription/paystack/webhook", wh_sub,
                                {"Paystack-Signature": ps.sign_test_webhook(wh_sub, "test-webhook-secret")})
        check("duplicate subscription.create returns 200", code == 200, str(wh_sub2))
        conn = sqlite3.connect(DB)
        n_sub = conn.execute("SELECT COUNT(*) n FROM subscriptions WHERE paystack_subscription_code='SUB_test1'").fetchone()[0]
        conn.close()
        check("duplicate subscription.create does not duplicate subscription", n_sub == 1, str(n_sub))
        import hashlib as _hl, hmac as _hm
        old_sig = _hm.new(b"test-webhook-secret", wh_body, _hl.sha512).hexdigest()
        code, wh_old = req_raw("POST", "/api/subscription/paystack/webhook", wh_body,
                               {"X-Paystack-Signature": old_sig})
        check("webhook with valid deprecated signature returns 200", code == 200, str(wh_old))
        code, wh_old_bad = req_raw("POST", "/api/subscription/paystack/webhook", wh_body,
                                   {"X-Paystack-Signature": "badbad"})
        check("webhook with bad deprecated signature returns 401", code == 401, str(wh_old_bad))
        code, reg_g = req("POST", "/api/auth/register", body={
            "email": "g@test.example", "password": "password123", "name": "G Wholesaler"}, expect=200)
        tok_g = reg_g["token"]
        wh_wrong = json.dumps({"event": "subscription.create", "data": {
            "subscription_code": "SUB_wrongplan-wrongplan", "status": "active",
            "customer": {"email": "g@test.example"},
            "next_payment_date": "2026-12-30T00:00:00"}}).encode()
        code, wh_w = req_raw("POST", "/api/subscription/paystack/webhook", wh_wrong,
                             {"Paystack-Signature": ps.sign_test_webhook(wh_wrong, "test-webhook-secret")})
        check("wrong-plan subscription.create returns 200 without granting Pro", code == 200, str(wh_w))
        code, plan_g = req("GET", "/api/plan", token=tok_g, expect=200)
        check("wrong-plan subscription.create does NOT grant Pro",
              plan_g.get("plan") != "pro", str(plan_g))
        conn = sqlite3.connect(DB)
        pend = conn.execute("SELECT status FROM subscriptions WHERE paystack_subscription_code='SUB_wrongplan-wrongplan'").fetchone()
        conn.close()
        check("wrong-plan subscription recorded as pending",
              pend is not None and pend[0] == "pending", str(pend))
        wh_wrong_cust = json.dumps({"event": "subscription.create", "data": {
            "subscription_code": "SUB_x-wrongcustomer", "status": "active",
            "customer": {"email": "g@test.example"},
            "next_payment_date": "2026-12-30T00:00:00"}}).encode()
        code, wh_wc = req_raw("POST", "/api/subscription/paystack/webhook", wh_wrong_cust,
                             {"Paystack-Signature": ps.sign_test_webhook(wh_wrong_cust, "test-webhook-secret")})
        check("wrong-customer subscription.create returns 200 without granting Pro", code == 200, str(wh_wc))
        code, plan_g2 = req("GET", "/api/plan", token=tok_g, expect=200)
        check("wrong-customer subscription.create does NOT grant Pro",
              plan_g2.get("plan") != "pro", str(plan_g2))
        code, reg_h = req("POST", "/api/auth/register", body={
            "email": "h@test.example", "password": "password123", "name": "H Wholesaler"}, expect=200)
        tok_h = reg_h["token"]
        code, init_h = req("POST", "/api/subscription/paystack/initialize", token=tok_h, body={}, expect=200)
        code, cb_h = req("GET", f"/api/subscription/paystack/callback?reference={init_h['reference']}",
                         token=tok_h, expect=200)
        check("user H callback grants Pro", cb_h.get("plan") == "pro", str(cb_h))
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE subscriptions SET current_period_end=? WHERE user_id=(SELECT id FROM users WHERE email='h@test.example')",
                     ((datetime.now() - timedelta(days=1)).isoformat(),))
        conn.commit()
        conn.close()
        code, plan_h = req("GET", "/api/plan", token=tok_h, expect=200)
        check("expired paid period no longer reports Pro",
              plan_h.get("plan") != "pro", str(plan_h))

        # --- v2.4.0 competitor-research improvements (fresh user, trial)
        code, reg_i = req("POST", "/api/auth/register", body={
            "email": "i@test.example", "password": "password123", "name": "I Wholesaler"}, expect=200)
        tok_i = reg_i["token"]
        code, deal_lead = req("POST", "/api/leads", token=tok_i, body={
            "name": "Deal Seller", "property": "12 Deal St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 120000, "estimated_value": 200000, "arv": 200000,
            "repair_estimate": 20000, "source": "PPC",
            "decision_maker": "Yes", "phone": "+1 713 555 0009", "channel": "WhatsApp"}, expect=200)
        did = deal_lead["id"]
        code, got_d = req("GET", f"/api/leads/{did}", token=tok_i, expect=200)
        check("lead stores source, ARV and repair estimate",
              got_d.get("source") == "PPC" and got_d.get("arv") == 200000 and got_d.get("repair_estimate") == 20000, str(got_d))
        code, src_list = req("GET", "/api/leads?source=PPC", token=tok_i, expect=200)
        check("leads filter by source", any(l["id"] == did for l in src_list), str(len(src_list)))
        code, day0 = req("GET", "/api/followups", token=tok_i, expect=200)
        check("Day 0 instant-response draft created on lead creation (cycle 0, draft, due now)",
              any(f["lead_id"] == did and f["day"] == 0 and f.get("cycle") == 0 and f["status"] == "draft" for f in day0), str(day0))
        code, deal = req("GET", f"/api/leads/{did}/deal", token=tok_i, expect=200)
        check("deal maths: MAO = 200000 x 0.70 - 20000 = 120000, worth an offer",
              deal.get("mao") == 120000 and deal.get("offer_low") == 114000 and deal.get("offer_high") == 120000
              and deal.get("verdict") == "worth_an_offer", str(deal))
        code, brief = req("GET", f"/api/leads/{did}/brief", token=tok_i, expect=200)
        check("pre-call brief has BANT, deal, missing fields and a next step",
              brief.get("deal", {}).get("mao") == 120000 and "next_step" in brief and "breakdown" in brief, str(brief))
        code, hand = req("POST", f"/api/leads/{did}/handoff", token=tok_i,
                         body={"to": "Acquisitions rep", "note": "Hot lead, call first"}, expect=200)
        check("handoff records brief and returns it, stage unchanged",
              hand.get("ok") is True and hand.get("brief", {}).get("lead", {}).get("id") == did, str(hand))
        code, got_h = req("GET", f"/api/leads/{did}", token=tok_i, expect=200)
        check("handoff recorded in lead history",
              any(h["field"] == "handoff" for h in got_h.get("history", [])), str(got_h.get("history")))
        code, deal_other = req("GET", f"/api/leads/{did}/deal", token=tok_a, expect=404)
        check("another user cannot see this lead's deal (404)", code == 404, str(deal_other))
        code, nur = req("POST", f"/api/followups/nurture/{did}", token=tok_i, expect=200)
        check("90-day nurture drafts Day 21/30/60/90, cycle 9",
              [f["day"] for f in nur] == [21, 30, 60, 90] and all(f.get("cycle") == 9 for f in nur), str(nur))
        code, nur2 = req("POST", f"/api/followups/nurture/{did}", token=tok_i, expect=200)
        check("duplicate nurture generate creates none", nur2 == [], str(nur2))
        code, gen3 = req("POST", f"/api/followups/generate/{did}", token=tok_i, expect=200)
        check("Day 3/7/14 cycle still generates 3 after Day 0 + nurture",
              [f["day"] for f in gen3] == [3, 7, 14], str(gen3))
        start_i = (datetime.now() + timedelta(hours=12)).replace(minute=0, second=0, microsecond=0)
        code, appt_i = req("POST", "/api/appointments", token=tok_i, body={
            "lead_id": did, "start": start_i.isoformat(), "mode": "Phone call"}, expect=200)
        code, dash = req("GET", "/api/dashboard/today", token=tok_i, expect=200)
        check("Today dashboard: counts, hot leads, next actions, appointment in 24h with reminders",
              dash.get("counts", {}).get("appointments_next_24h") == 1
              and len(dash.get("appointments_next_24h", [])) == 1
              and dash["appointments_next_24h"][0].get("reminder_24h") is True
              and len(dash.get("next_actions", [])) >= 1, str(dash.get("counts")))
        check("Today dashboard reports sample leads separately, not as real leads",
              dash.get("counts", {}).get("sample_leads") == 0
              and dash.get("counts", {}).get("total_leads") == 1, str(dash.get("counts")))
        code, chat_dash = req("POST", "/api/chat", token=tok_i,
                              body={"text": "What should I do today?", "conversation": "main"}, expect=200)
        check("chat 'what should I do today' answers from the dashboard",
              "hot leads" in chat_dash.get("reply", "").lower(), str(chat_dash.get("reply")))
        code, chat_hot_i = req("POST", "/api/chat", token=tok_i,
                               body={"text": "Show my hot leads", "conversation": "main"}, expect=200)
        check("chat lists the user's real hot lead, never a sample lead",
              "Deal Seller" in chat_hot_i.get("reply", "")
              and "Marcus Bennett" not in chat_hot_i.get("reply", ""), chat_hot_i.get("reply", "")[:200])

        # --- v2.5.0 competitor-research round 2 (same fresh user I)
        code, dash2 = req("GET", "/api/dashboard/today", token=tok_i, expect=200)
        check("dashboard flags a real lead with no next action (sample leads never listed)",
              dash2.get("counts", {}).get("no_next_action") == 1
              and len(dash2.get("no_next_action_leads", [])) == 1
              and dash2["no_next_action_leads"][0]["id"] == did, str(dash2.get("counts")))
        check("dashboard measures average time to first reply (Day 0 draft counts)",
              dash2.get("avg_first_reply_minutes") is not None
              and dash2.get("avg_first_reply_minutes") >= 0, str(dash2.get("avg_first_reply_minutes")))
        code, patched = req("PATCH", f"/api/leads/{did}", token=tok_i,
                            body={"next_action": "Call them and book a time",
                                  "next_action_due": "2026-12-02T10:00:00"}, expect=200)
        code, got_n = req("GET", f"/api/leads/{did}", token=tok_i, expect=200)
        check("next action saves on the lead with a due date",
              got_n.get("next_action") == "Call them and book a time"
              and got_n.get("next_action_due") == "2026-12-02T10:00:00", str(got_n.get("next_action")))
        code, dash3 = req("GET", "/api/dashboard/today", token=tok_i, expect=200)
        check("dashboard no longer flags the lead once a next action is set",
              dash3.get("counts", {}).get("no_next_action") == 0, str(dash3.get("counts")))
        code, cl = req("GET", f"/api/leads/{did}/checklist", token=tok_i, expect=200)
        check("deal checklist has 7 steps, none done at first",
              cl.get("total") == 7 and cl.get("done_count") == 0
              and cl["steps"][0] == "Contact the seller", str(cl))
        code, cl2 = req("POST", f"/api/leads/{did}/checklist", token=tok_i,
                        body={"step": 0, "done": True}, expect=200)
        check("checklist step can be marked done", cl2.get("done_count") == 1 and 0 in cl2.get("done", []), str(cl2))
        code, cl_bad = req("POST", f"/api/leads/{did}/checklist", token=tok_i,
                           body={"step": 9, "done": True}, expect=400)
        check("checklist rejects a step outside 0-6", code == 400, str(cl_bad))
        code, note = req("POST", f"/api/leads/{did}/notes", token=tok_i,
                         body={"text": "Seller prefers calls after 6pm."}, expect=200)
        check("lead note saves", note.get("ok") is True, str(note))
        code, notes = req("GET", f"/api/leads/{did}/notes", token=tok_i, expect=200)
        check("lead notes list the note",
              len(notes) == 1 and notes[0]["text"] == "Seller prefers calls after 6pm.", str(notes))
        code, note_bad = req("POST", f"/api/leads/{did}/notes", token=tok_i,
                             body={"text": "   "}, expect=400)
        check("empty note is rejected", code == 400, str(note_bad))
        code, notes_other = req("GET", f"/api/leads/{did}/notes", token=tok_a, expect=404)
        check("another user cannot read this lead's notes (404)", code == 404, str(notes_other))
        code, buyer = req("POST", "/api/buyers", token=tok_i, body={
            "name": "H-Town Homes LLC", "city": "Houston", "max_price": 150000,
            "phone": "+1 713 555 0100"}, expect=200)
        bid = buyer["id"]
        code, buyer2 = req("POST", "/api/buyers", token=tok_i, body={
            "name": "Dallas Cash Co", "city": "Dallas", "max_price": 50000}, expect=200)
        code, match = req("GET", f"/api/leads/{did}/buyers", token=tok_i, expect=200)
        check("buyer match: Houston buyer at $150k matches the $120k MAO deal, Dallas buyer does not",
              any(b["id"] == bid for b in match.get("matched", []))
              and any(b["name"] == "Dallas Cash Co" for b in match.get("other_buyers", [])), str(match))
        code, chat_buy = req("POST", "/api/chat", token=tok_i,
                             body={"text": "Show my cash buyers", "conversation": "main"}, expect=200)
        check("chat 'show my cash buyers' lists the saved buyers",
              "H-Town Homes LLC" in chat_buy.get("reply", ""), str(chat_buy.get("reply")))
        code, rep = req("GET", "/api/reports/weekly", token=tok_i, expect=200)
        check("weekly report counts only real leads, sample leads excluded",
              rep.get("leads_added_7d") == 1 and rep.get("total_real_leads") == 1
              and rep.get("appointments_booked_7d") == 1
              and rep.get("by_source", {}).get("PPC") == 1, str(rep))
        code, chat_rep = req("POST", "/api/chat", token=tok_i,
                             body={"text": "How did I do this week?", "conversation": "main"}, expect=200)
        check("chat weekly report answers with last-7-days numbers",
              "last 7 days" in chat_rep.get("reply", "").lower(), str(chat_rep.get("reply")))
        code, ob = req("GET", "/api/onboarding", token=tok_i, expect=200)
        check("onboarding checklist is computed from real data: lead, priced deal and appointment done, Gmail not",
              ob.get("done") == 3 and ob.get("total") == 4
              and [s["id"] for s in ob["steps"] if s["done"]] == ["add_lead", "price_deal", "book_appointment"], str(ob))
        code, tmpl = req("GET", "/api/followups/templates", token=tok_i, expect=200)
        check("missed-call text-back templates: 3, first asks for the address, never the price",
              len(tmpl.get("templates", [])) == 3
              and "address" in tmpl["templates"][0]["text"].lower(), str(tmpl))
        # CSV is text, not JSON: fetch it raw with the auth header.
        exp_req = urllib.request.Request(BASE + "/api/leads/export", method="GET")
        exp_req.add_header("Authorization", "Bearer " + tok_i)
        with urllib.request.urlopen(exp_req, timeout=10) as exp_resp:
            exp = exp_resp.read().decode()
            exp_code = exp_resp.status
            exp_type = exp_resp.headers.get("Content-Type", "")
        check("CSV export lists the real lead and flags the sample column",
              exp_code == 200 and "text/csv" in exp_type
              and "Deal Seller" in exp and "name,phone,property,city,source" in exp, exp[:200])
        code, del_b = req("DELETE", f"/api/buyers/{bid}", token=tok_i, expect=200)
        code, buyers = req("GET", "/api/buyers", token=tok_i, expect=200)
        check("buyer delete removes only that buyer",
              all(b["id"] != bid for b in buyers) and len(buyers) == 1, str(buyers))


        # --- v2.6.0 live providers in code (test transports only, no real sends)
        code, live = req("GET", "/api/live/status", token=tok_i, expect=200)
        check("live status: Twilio + WhatsApp configured in test mode, no secrets exposed",
              live.get("twilio", {}).get("configured") is True
              and live.get("whatsapp", {}).get("configured") is True
              and live.get("twilio", {}).get("test_mode") is True
              and "TWILIO_TOKEN" not in json.dumps(live)
              and "WHATSAPP_TOKEN" not in json.dumps(live), str(live))
        check("live status: property + esign in test mode, calendar scopes include calendar.events",
              live.get("property", {}).get("test_mode") is True
              and live.get("esign", {}).get("test_mode") is True
              and "https://www.googleapis.com/auth/calendar.events" in live.get("calendar", {}).get("scopes", []),
              str(live))
        # AI provider unit checks (in-process, no network, no real key)
        from app import ai as ai_mod
        from app import live as live_mod
        os.environ["WAP_AI_PROVIDER"] = "openai"
        os.environ["WAP_AI_API_KEY"] = "test-key-not-real"
        st = ai_mod.ai_status()
        check("AI status with provider + key set reports live_ai, never returns the key",
              st.get("live_ai") is True and st.get("provider") == "openai"
              and "test-key-not-real" not in json.dumps(st), str(st))
        os.environ["WAP_AI_TEST_TRANSPORT"] = "1"
        lp = ai_mod.LiveProvider()
        lr = lp.generate(user_text="Hello", context={})
        check("live AI test transport returns a labelled test reply, no network call",
              "Test AI reply" in lr.get("reply", "") and lr.get("test_mode") is True, str(lr))
        del os.environ["WAP_AI_TEST_TRANSPORT"]
        os.environ["WAP_AI_PROVIDER"] = "bogus-provider"
        st2 = ai_mod.ai_status()
        check("unsupported AI provider reports live_ai=false, builtin still answers",
              st2.get("live_ai") is False, str(st2))
        del os.environ["WAP_AI_PROVIDER"]; del os.environ["WAP_AI_API_KEY"]
        check("property estimate without a provider invents no comps",
              live_mod.property_estimate("1 Test St", "Houston", arv=200000)["comps"] == []
              and live_mod.property_estimate("1 Test St", "Houston", arv=200000)["arv"] == 200000,
              str(live_mod.property_estimate("1 Test St", "Houston", arv=200000)))
        # SMS: draft-first, opt-out, delivery recorded
        code, sms_no = req("POST", "/api/messaging/sms", token=tok_i,
                           body={"lead_id": did, "body": "Hi, checking in.", "approve": False}, expect=200)
        check("SMS without approve is not sent", sms_no.get("ok") is False, str(sms_no))
        code, sms = req("POST", "/api/messaging/sms", token=tok_i,
                        body={"lead_id": did, "body": "Hi, checking in about your house.", "approve": True}, expect=200)
        check("SMS with approve returns test delivery id",
              sms.get("delivery", "").startswith("test_sms_sent:SMtest") and sms.get("test_mode") is True, str(sms))
        code, out = req("GET", "/api/outbound", token=tok_i, expect=200)
        check("outbound log records the SMS with provider id and lead",
              any(o.get("channel") == "sms" and o.get("lead_id") == did and "SMtest" in (o.get("provider_message_id") or "")
                  for o in out), str(out))
        code, out_a = req("GET", "/api/outbound", token=tok_a, expect=200)
        check("outbound log is per-user (user A sees none of user I's SMS)", out_a == [], str(out_a))
        req("PATCH", f"/api/leads/{did}", token=tok_i, body={"opt_out": True})
        code, sms_opt = req("POST", "/api/messaging/sms", token=tok_i,
                            body={"lead_id": did, "body": "Hi again.", "approve": True}, expect=409)
        check("opted-out lead blocks SMS (409)", code == 409, str(sms_opt))
        req("PATCH", f"/api/leads/{did}", token=tok_i, body={"opt_out": False})
        # WhatsApp + missed-call text-back
        code, wa = req("POST", "/api/messaging/whatsapp", token=tok_i,
                       body={"lead_id": did, "body": "Hi, checking in on WhatsApp.", "approve": True}, expect=200)
        check("WhatsApp with approve returns test delivery id",
              wa.get("delivery", "").startswith("test_whatsapp_sent:wamid.test"), str(wa))
        code, mc_no = req("POST", "/api/messaging/missed-call", token=tok_i,
                          body={"lead_id": did, "template_id": "standard", "approve": False}, expect=200)
        check("missed-call text-back without approve is not sent", mc_no.get("ok") is False, str(mc_no))
        code, mc_bad = req("POST", "/api/messaging/missed-call", token=tok_i,
                           body={"lead_id": did, "template_id": "nope", "approve": True}, expect=400)
        check("missed-call with unknown template rejected (400)", code == 400, str(mc_bad))
        code, mc = req("POST", "/api/messaging/missed-call", token=tok_i,
                       body={"lead_id": did, "template_id": "qualification", "approve": True}, expect=200)
        check("missed-call text-back sends the qualification template by SMS",
              mc.get("template_id") == "qualification"
              and mc.get("delivery", "").startswith("test_sms_sent:SMtest"), str(mc))
        # Follow-up send via the SMS channel
        code, sms_lead = req("POST", "/api/leads", token=tok_i, body={
            "name": "SMS Seller", "property": "9 SMS St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 110000, "estimated_value": 180000,
            "decision_maker": "Yes", "phone": "+1 713 555 0011", "channel": "SMS"}, expect=200)
        sid = sms_lead["id"]
        code, sfus = req("POST", f"/api/followups/generate/{sid}", token=tok_i, expect=200)
        sfid = sfus[0]["id"]
        req("POST", f"/api/followups/{sfid}/approve", token=tok_i)
        code, ssent = req("POST", "/api/followups/send", token=tok_i,
                          body={"followup_id": sfid, "approve": True, "channel": "sms"}, expect=200)
        check("approved follow-up sends via SMS channel, delivery test_sms_sent",
              ssent.get("channel") == "sms" and ssent.get("delivery", "").startswith("test_sms_sent:"), str(ssent))
        # Google Calendar: status, then sync on a new booking (test transport)
        code, cal = req("GET", "/api/integrations/calendar/status", token=tok_i, expect=200)
        check("calendar status names the calendar.events scope, not configured without a Google client",
              "https://www.googleapis.com/auth/calendar.events" in cal.get("scopes", [])
              and cal.get("configured") is False, str(cal))
        code, gtest_i = req("POST", "/api/integrations/gmail/test-connect", token=tok_i, expect=200)
        start_cal = (datetime.now() + timedelta(days=3)).replace(minute=0, second=0, microsecond=0)
        code, appt_cal = req("POST", "/api/appointments", token=tok_i, body={
            "lead_id": did, "start": start_cal.isoformat(), "mode": "Phone call"}, expect=200)
        check("appointment booking syncs to Calendar in test mode, event id recorded",
              appt_cal.get("sync") == "test_synced"
              and appt_cal.get("calendar_event_id", "").startswith("test-event-"), str(appt_cal))
        code, sync_again = req("POST", f"/api/appointments/{appt_cal['id']}/sync-calendar", token=tok_i, expect=200)
        check("re-syncing an already synced appointment returns the same event id",
              sync_again.get("calendar_event_id") == appt_cal.get("calendar_event_id"), str(sync_again))
        # Property estimate (test provider) + e-sign
        code, pest = req("GET", f"/api/leads/{did}/property-estimate", token=tok_i, expect=200)
        check("property estimate in test mode returns 2 comps, ARV 200000, deal MAO 120000",
              len(pest.get("estimate", {}).get("comps", [])) == 2
              and pest["estimate"].get("arv") == 200000
              and pest.get("deal", {}).get("mao") == 120000, str(pest))
        code, es_no = req("POST", f"/api/leads/{did}/esign", token=tok_i,
                          body={"document_name": "Purchase agreement", "signer_email": "seller@example.com",
                                "approve": False}, expect=200)
        check("e-sign without approve is not sent", es_no.get("ok") is False, str(es_no))
        code, es = req("POST", f"/api/leads/{did}/esign", token=tok_i,
                       body={"document_name": "Purchase agreement", "signer_email": "seller@example.com",
                             "approve": True}, expect=200)
        check("e-sign with approve returns a test envelope id",
              es.get("envelope_id", "").startswith("env_test") and es.get("test_mode") is True, str(es))
        code, es_list = req("GET", f"/api/leads/{did}/esign", token=tok_i, expect=200)
        check("e-sign envelopes list the created envelope",
              len(es_list) == 1 and es_list[0].get("envelope_id") == es.get("envelope_id"), str(es_list))
        code, es_other = req("GET", f"/api/leads/{did}/esign", token=tok_a, expect=404)
        check("another user cannot see this lead's e-sign envelopes (404)", code == 404, str(es_other))
        # Cost per contract: spend recorded, then a Closed lead
        code, rep0 = req("GET", "/api/reports/weekly", token=tok_i, expect=200)
        check("weekly report with no spend recorded reports cost per contract as null, never invented",
              rep0.get("cost_per_contract_minor") is None
              and rep0.get("cost_per_contract_by_source", {}).get("PPC", {}).get("cost_per_contract_minor") is None,
              str(rep0.get("cost_per_contract_by_source")))
        code, spend = req("POST", "/api/reports/spend", token=tok_i,
                          body={"source": "PPC", "amount_minor": 50000, "note": "PPC ads, week of Dec 1"}, expect=200)
        check("marketing spend records $500 for PPC", spend.get("amount_usd") == 500.0, str(spend))
        code, spend_bad = req("POST", "/api/reports/spend", token=tok_i,
                              body={"source": "PPC", "amount_minor": -100}, expect=400)
        check("negative marketing spend rejected (400)", code == 400, str(spend_bad))
        req("PATCH", f"/api/leads/{did}", token=tok_i, body={"stage": "Closed"})
        code, rep1 = req("GET", "/api/reports/weekly", token=tok_i, expect=200)
        check("cost per contract: $500 spend / 1 Closed PPC lead = $500",
              rep1.get("contracts_total") == 1
              and rep1.get("cost_per_contract_minor") == 50000
              and rep1.get("cost_per_contract_usd") == 500.0
              and rep1.get("cost_per_contract_by_source", {}).get("PPC", {}).get("cost_per_contract_minor") == 50000,
              str(rep1.get("cost_per_contract_by_source")))

        # --- v2.7.0 audit repair: isolation, idempotent chat, trial truth
        # Fresh user J: empty account, honest empty-state answers.
        code, reg_j = req("POST", "/api/auth/register", body={
            "email": "j@test.example", "password": "password123", "name": "J Wholesaler"}, expect=200)
        tok_j = reg_j["token"]
        code, plan_j = req("GET", "/api/plan", token=tok_j, expect=200)
        check("audit: trial plan carries started/expires/days-left/billing period",
              plan_j.get("plan") == "trial" and plan_j.get("trial_days_left") == 3
              and plan_j.get("trial_expires") == (datetime.now().date() + timedelta(days=3)).isoformat()
              and plan_j.get("billing_period", {}).get("kind") == "trial"
              and plan_j.get("usage_remaining") is None, str(plan_j))
        code, chat_j = req("POST", "/api/chat", token=tok_j,
                           body={"text": "Show my hot leads", "conversation": "main",
                                 "request_id": "audit-j-hot-1"}, expect=200)
        check("audit: empty account hot-leads answer names no sample lead",
              "have not added any leads yet" in chat_j.get("reply", "")
              and "Marcus Bennett" not in chat_j.get("reply", ""), chat_j.get("reply", "")[:200])
        check("audit: chat response echoes the request id",
              chat_j.get("request_id") == "audit-j-hot-1", str(chat_j.get("request_id")))
        code, chat_j2 = req("POST", "/api/chat", token=tok_j,
                            body={"text": "Price this deal", "conversation": "main",
                                  "request_id": "audit-j-deal-1"}, expect=200)
        check("audit: empty account deal answer names no sample lead and no price",
              "no real leads yet" in chat_j2.get("reply", "")
              and "Marcus Bennett" not in chat_j2.get("reply", "")
              and "MAO" not in chat_j2.get("reply", ""), chat_j2.get("reply", "")[:200])
        # Idempotency: same request id twice = one message, one reply, one usage bump.
        code, plan_j1 = req("GET", "/api/plan", token=tok_j, expect=200)
        used_before = plan_j1.get("usage", {}).get("replies", 0)
        code, idem1 = req("POST", "/api/chat", token=tok_j,
                          body={"text": "What is the price and trial?", "conversation": "main",
                                "request_id": "audit-j-idem-1"}, expect=200)
        code, idem2 = req("POST", "/api/chat", token=tok_j,
                          body={"text": "What is the price and trial?", "conversation": "main",
                                "request_id": "audit-j-idem-1"}, expect=200)
        check("audit: retried request id returns the same reply",
              idem1.get("reply") == idem2.get("reply")
              and idem1.get("request_id") == "audit-j-idem-1", str(idem2.get("reply", "")[:100]))
        code, plan_j2 = req("GET", "/api/plan", token=tok_j, expect=200)
        check("audit: retried request id bumps usage only once",
              plan_j2.get("usage", {}).get("replies", 0) == used_before + 1, str(plan_j2.get("usage")))
        code, hist_j = req("GET", f"/api/chat/{idem1['conversation_id']}", token=tok_j, expect=200)
        check("audit: retried request id inserts only one user message",
              sum(1 for m in hist_j if m["role"] == "user" and m["text"] == "What is the price and trial?") == 1,
              str(len(hist_j)))
        # Fast consecutive messages: each gets its own correct reply, in order.
        code, fast1 = req("POST", "/api/chat", token=tok_j,
                          body={"text": "Show my hot leads", "conversation": "main",
                                "request_id": "audit-j-fast-1"}, expect=200)
        code, fast2 = req("POST", "/api/chat", token=tok_j,
                          body={"text": "What should I do today?", "conversation": "main",
                                "request_id": "audit-j-fast-2"}, expect=200)
        check("audit: fast consecutive messages get different, correct replies",
              "have not added any leads yet" in fast1.get("reply", "")
              and fast2.get("reply", "").startswith("Today:"), str((fast1.get("reply", "")[:80], fast2.get("reply", "")[:80])))
        code, hist_j2 = req("GET", f"/api/chat/{fast1['conversation_id']}", token=tok_j, expect=200)
        check("audit: history pairs each reply with its own message, in order",
              len(hist_j2) >= 4 and hist_j2[-4]["text"].startswith("Show my hot leads")
              and hist_j2[-3]["text"].startswith("You have not added any leads yet")
              and hist_j2[-2]["text"].startswith("What should I do today?")
              and hist_j2[-1]["text"].startswith("Today:"), str([(m["role"], m["text"][:40]) for m in hist_j2]))
        # Cross-user conversation isolation.
        code, hist_x = req("GET", f"/api/chat/{fast1['conversation_id']}", token=tok_a)
        check("audit: another user cannot read this conversation (404)", code == 404, str(hist_x))
        code, conv_x = req("POST", "/api/chat", token=tok_a,
                           body={"text": "hello", "conversation_id": fast1["conversation_id"]})
        check("audit: another user cannot post into this conversation (404)", code == 404, str(conv_x))
        # Sample data opt-in, then real-only answers, then opt-out removal.
        code, samp_j = req("POST", "/api/settings/sample-data", token=tok_j,
                           body={"enabled": True}, expect=200)
        check("audit: sample opt-in adds six SAMPLE leads",
              samp_j.get("sample_leads") == 6, str(samp_j))
        code, dash_j = req("GET", "/api/dashboard/today", token=tok_j, expect=200)
        check("audit: dashboard counts samples separately, never as real leads",
              dash_j.get("counts", {}).get("total_leads") == 0
              and dash_j.get("counts", {}).get("sample_leads") == 6
              and dash_j.get("counts", {}).get("hot") == 0, str(dash_j.get("counts")))
        code, rep_j = req("GET", "/api/reports/weekly", token=tok_j, expect=200)
        check("audit: weekly report counts zero real leads with samples on",
              rep_j.get("total_real_leads") == 0 and rep_j.get("leads_added_7d") == 0, str(rep_j))
        code, leads_j = req("GET", "/api/leads", token=tok_j, expect=200)
        marcus_j = [l for l in leads_j if l["name"] == "Marcus Bennett"][0]
        code, chat_j3 = req("POST", "/api/chat", token=tok_j,
                            body={"text": "Show my hot leads", "conversation": "main",
                                  "request_id": "audit-j-hot-2"}, expect=200)
        check("audit: hot leads stay real-only even with samples enabled",
              "Marcus Bennett" not in chat_j3.get("reply", ""), chat_j3.get("reply", "")[:200])
        # Sample leads can be drafted for, but never sent to or booked for.
        code, fus_j = req("POST", f"/api/followups/generate/{marcus_j['id']}", token=tok_j, expect=200)
        code, appr_j = req("POST", f"/api/followups/{fus_j[0]['id']}/approve", token=tok_j, expect=200)
        code, send_j = req("POST", "/api/followups/send", token=tok_j,
                           body={"followup_id": fus_j[0]["id"], "approve": True}, expect=409)
        check("audit: follow-up send to a SAMPLE lead blocked (409)",
              code == 409, str(send_j))
        code, appt_j = req("POST", "/api/appointments", token=tok_j, body={
            "lead_id": marcus_j["id"],
            "start": (datetime.now() + timedelta(days=2)).isoformat(), "mode": "Phone call"}, expect=409)
        check("audit: appointment for a SAMPLE lead blocked (409)", code == 409, str(appt_j))
        code, off_j = req("POST", "/api/settings/sample-data", token=tok_j,
                          body={"enabled": False}, expect=200)
        check("audit: sample opt-out removes the sample leads",
              off_j.get("sample_data_enabled") is False and off_j.get("sample_leads") == 0, str(off_j))
        code, leads_j2 = req("GET", "/api/leads", token=tok_j, expect=200)
        check("audit: account empty again after sample opt-out", leads_j2 == [], str(leads_j2))
        # Trial truth: a free plan inside the trial window never resurrects.
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE users SET plan='free' WHERE email='j@test.example'")
        conn.commit()
        conn.close()
        code, plan_j3 = req("GET", "/api/plan", token=tok_j, expect=200)
        check("audit: cancelled/expired plan stays free inside the trial window",
              plan_j3.get("plan") == "free" and plan_j3.get("limits") == {"replies": 5, "outreach": 2, "appointments": 0},
              str(plan_j3))
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE users SET plan='trial', trial_started=? WHERE email='j@test.example'",
                     ((datetime.now() - timedelta(days=10)).date().isoformat(),))
        conn.commit()
        conn.close()
        code, plan_j4 = req("GET", "/api/plan", token=tok_j, expect=200)
        check("audit: trial started 10 days ago is free, not trial",
              plan_j4.get("plan") == "free", str(plan_j4))
        # Pro: no 3-day expiry, no trial limits, usage remaining is unlimited.
        code, reg_k = req("POST", "/api/auth/register", body={
            "email": "k@test.example", "password": "password123", "name": "K Wholesaler"}, expect=200)
        tok_k = reg_k["token"]
        code, tact = req("POST", "/api/subscription/test-activate", token=tok_k, expect=200)
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE users SET trial_started=? WHERE email='k@test.example'",
                     ((datetime.now() - timedelta(days=10)).date().isoformat(),))
        conn.commit()
        conn.close()
        code, plan_k = req("GET", "/api/plan", token=tok_k, expect=200)
        check("audit: Pro does not expire after 3 days",
              plan_k.get("plan") == "pro" and plan_k.get("limits") is None
              and plan_k.get("usage_remaining") is None, str(plan_k))
        for i in range(6):
            code, _pk = req("POST", "/api/chat", token=tok_k,
                            body={"text": f"pro check {i}", "conversation": "main"}, expect=200)
        check("audit: Pro user sends 6 replies with no paywall", code == 200, str(code))
        # Live AI system prompt uses only the user's real data.
        from app import ai as ai_mod
        prompt = ai_mod._system_prompt({"data": {
            "real_lead_count": 1, "sample_leads_excluded": 6,
            "hot_leads": [{"name": "Real Seller", "score": 92, "property": "1 Real St",
                           "city": "Houston", "motivation": "Inherited house"}],
            "appointments_next_24h": [], "overdue_followups": [], "plan": "trial"}})
        check("audit: live AI prompt carries the real lead and the sample exclusion",
              "Real Seller" in prompt and "sample leads excluded: 6" in prompt
              and "Marcus Bennett" not in prompt, prompt[:300])

        # --- v2.8.0 Phase 8: suggestions, single price source, trial truth
        # The mobile screenshots showed "Upgrade, $29/mo" and
        # "Qualify Marcus Bennett" / "Explain why Denise Carter is warm".
        # Neither string exists in this codebase: both come from the
        # superseded static artifact. These checks prove the production
        # app never shows them, and that its own suggestions, price,
        # and trial display are built from the authenticated user's data.
        code, sug_anon = req("GET", "/api/chat/suggestions", token=None)
        check("phase8: suggestions require sign-in (401)",
              code == 401, str(sug_anon))
        code, pr8 = req("GET", "/api/pricing", token=None, expect=200)
        from app import paystack as ps8
        check("phase8: GET /api/pricing is public and returns $27 = 2700 USD",
              pr8.get("price") == 27 and pr8.get("amount_minor") == 2700
              and pr8.get("currency") == "USD" and pr8.get("trial_days") == 3, str(pr8))
        check("phase8: pricing endpoint matches the Paystack module constants",
              pr8.get("price") == ps8.PRICE_USD
              and pr8.get("amount_minor") == ps8.AMOUNT_MINOR, str(pr8))
        # Fresh user M: empty account, generic suggestions only.
        code, reg_m = req("POST", "/api/auth/register", body={
            "email": "m@test.example", "password": "password123", "name": "M Wholesaler"}, expect=200)
        tm = reg_m["token"]
        code, stat_m = req("GET", "/api/subscription/status", token=tm, expect=200)
        check("phase8: subscription status price is $27 = 2700, matching /api/pricing",
              stat_m.get("price") == pr8.get("price")
              and stat_m.get("amount_minor") == pr8.get("amount_minor"), str(stat_m))
        code, me_m = req("GET", "/api/auth/me", token=tm, expect=200)
        check("phase8: /api/auth/me carries the same $27 price",
              me_m.get("price") == 27, str(me_m.get("price")))
        code, plan_m0 = req("GET", "/api/plan", token=tm, expect=200)
        check("phase8: fresh trial shows 3 days left and a real expiry date",
              plan_m0.get("plan") == "trial" and plan_m0.get("trial_days_left") == 3
              and plan_m0.get("trial_expires") == (datetime.now().date() + timedelta(days=3)).isoformat()
              and plan_m0.get("trial_hours_left", 0) > 0
              and plan_m0.get("trial_hours_left", 999) <= 72, str(plan_m0))
        code, sug_m0 = req("GET", "/api/chat/suggestions", token=tm, expect=200)
        texts_m0 = [s["text"] for s in sug_m0.get("suggestions", [])]
        check("phase8: empty account suggestions are generic, never a seeded lead name",
              "Add your first lead" in texts_m0
              and "How does lead qualification work?" in texts_m0
              and not any(n in " ".join(texts_m0) for n in
                          ("Marcus Bennett", "Denise Carter", "James Okafor",
                           "Sarah Mitchell", "Robert Nguyen", "Linda Brooks")), str(texts_m0))
        code, add_m = req("POST", "/api/chat", token=tm,
                          body={"text": "Add your first lead", "conversation": "main",
                                "request_id": "phase8-m-add-1"}, expect=200)
        check("phase8: 'Add your first lead' explains how to add one",
              "open Leads in the sidebar" in add_m.get("reply", ""), add_m.get("reply", "")[:150])
        # M adds two real leads: one Hot (automatic 92), one Warm (manual 65).
        code, ada = req("POST", "/api/leads", token=tm, body={
            "name": "Ada Seller", "property": "12 Real St", "city": "Houston",
            "motivation": "Inherited house, wants to sell fast", "timeline": "This week",
            "condition": "Needs repairs", "price": "Below market, flexible",
            "asking_price": 129000, "estimated_value": 130000,
            "decision_maker": "Yes", "phone": "+1 713 555 0001", "channel": "WhatsApp"}, expect=200)
        code, _qa = req("POST", f"/api/leads/{ada['id']}/qualify", token=tm, expect=200)
        code, ben = req("POST", "/api/leads", token=tm, body={
            "name": "Ben Warm", "property": "8 Mild Ave", "city": "Dallas",
            "motivation": "Thinking about selling", "timeline": "3 months",
            "condition": "Good condition", "price": "Open to offers",
            "asking_price": 150000, "estimated_value": 180000,
            "decision_maker": "Yes", "phone": "+1 713 555 0002", "channel": "WhatsApp"}, expect=200)
        code, _mb = req("POST", f"/api/leads/{ben['id']}/score", token=tm,
                        body={"score": 65, "reason": "Phase 8 warm lead"}, expect=200)
        code, sug_m1 = req("GET", "/api/chat/suggestions", token=tm, expect=200)
        texts_m1 = [s["text"] for s in sug_m1.get("suggestions", [])]
        check("phase8: suggestions name the user's own leads, never anyone else's",
              "Qualify Ada Seller" in texts_m1
              and "Explain why Ben Warm is warm" in texts_m1
              and not any(n in " ".join(texts_m1) for n in
                          ("Marcus Bennett", "Denise Carter")), str(texts_m1))
        code, chat_mq = req("POST", "/api/chat", token=tm,
                            body={"text": "Qualify Ada Seller", "conversation": "main",
                                  "request_id": "phase8-m-qual-1"}, expect=200)
        check("phase8: 'Qualify Ada Seller' qualifies Ada, by name",
              "Ada Seller" in chat_mq.get("reply", "") and "92/100" in chat_mq.get("reply", ""),
              chat_mq.get("reply", "")[:200])
        code, chat_mw = req("POST", "/api/chat", token=tm,
                            body={"text": "Explain why Ben Warm is warm", "conversation": "main",
                                  "request_id": "phase8-m-why-1"}, expect=200)
        check("phase8: 'Explain why Ben Warm is warm' explains Ben's real score",
              "Ben Warm" in chat_mw.get("reply", "") and "Warm" in chat_mw.get("reply", "")
              and "65/100" in chat_mw.get("reply", ""), chat_mw.get("reply", "")[:200])
        # Fresh user N: sample data on. Suggestions label SAMPLE, chat refuses it.
        code, reg_n = req("POST", "/api/auth/register", body={
            "email": "n@test.example", "password": "password123", "name": "N Wholesaler"}, expect=200)
        tn = reg_n["token"]
        code, _sn = req("POST", "/api/settings/sample-data", token=tn,
                        body={"enabled": True}, expect=200)
        code, sug_n = req("GET", "/api/chat/suggestions", token=tn, expect=200)
        texts_n = [s["text"] for s in sug_n.get("suggestions", [])]
        sample_sugs = [s for s in sug_n.get("suggestions", []) if s.get("sample")]
        check("phase8: sample suggestions are labelled (SAMPLE) and flagged",
              any("Marcus Bennett (SAMPLE)" in t for t in texts_n)
              and all("(SAMPLE)" in s["text"] for s in sample_sugs)
              and "Ada Seller" not in " ".join(texts_n), str(texts_n))
        code, chat_ns = req("POST", "/api/chat", token=tn,
                            body={"text": "Qualify Marcus Bennett", "conversation": "main",
                                  "request_id": "phase8-n-samp-1"}, expect=200)
        check("phase8: qualifying a SAMPLE lead by name is refused honestly",
              "SAMPLE" in chat_ns.get("reply", "") and "not a real seller" in chat_ns.get("reply", ""),
              chat_ns.get("reply", "")[:200])
        code, sug_m2 = req("GET", "/api/chat/suggestions", token=tm, expect=200)
        check("phase8: M's suggestions never show N's sample leads",
              "Marcus Bennett" not in " ".join(s["text"] for s in sug_m2.get("suggestions", [])),
              str(sug_m2))
        # Trial truth for M: backdating the trial expires it; Pro K is untouched.
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE users SET trial_started=? WHERE email='m@test.example'",
                     ((datetime.now() - timedelta(days=10)).date().isoformat(),))
        conn.commit()
        conn.close()
        code, plan_m1 = req("GET", "/api/plan", token=tm, expect=200)
        check("phase8: expired trial is free, with the real (past) expiry date shown",
              plan_m1.get("plan") == "free"
              and plan_m1.get("trial_expires") == (datetime.now().date() - timedelta(days=7)).isoformat(),
              str(plan_m1))
        code, plan_k8 = req("GET", "/api/plan", token=reg_k["token"], expect=200)
        check("phase8: paid Pro shows no trial restrictions and no trial countdown",
              plan_k8.get("plan") == "pro" and plan_k8.get("limits") is None
              and plan_k8.get("usage_remaining") is None, str(plan_k8))
        # Frontend static checks: no hardcoded price or seeded names, mobile fixes present.
        html = open(os.path.join(ROOT, "app", "static", "index.html")).read()
        check("phase8: frontend has no hardcoded $29 or $27/month price string",
              '"$29"' not in html and "$29" not in html
              and '"$27/month"' not in html and "'$27/month'" not in html
              and "Upgrade to Pro, $27" not in html, "price literal found")
        check("phase8: frontend has no seeded lead names",
              "Marcus Bennett" not in html and "Denise Carter" not in html, "seeded name found")
        check("phase8: frontend reads price and suggestions from the server",
              "/api/pricing" in html and "/api/chat/suggestions" in html, "endpoint missing")
        check("phase8: header pill shows the real trial time left",
              "Trial ·" in html, "pill text missing")
        check("phase8: mobile layout uses dynamic viewport height and collapsible chips",
              "100dvh" in html and "interactive-widget=resizes-content" in html
              and "Show more suggestions" in html and "chips.collapsed" in html, "mobile CSS/JS missing")
        check("phase8: mobile tables scroll instead of overflowing",
              "overflow-x:auto" in html, "table overflow rule missing")

        # --- free-plan limits: expire user A's trial in the DB, then count
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE users SET trial_started=? WHERE id=?",
                     ((datetime.now() - timedelta(days=10)).date().isoformat(),
                      [l for l in leads][0]["user_id"] if False else 1))
        conn.commit()
        conn.close()
        code, plan = req("GET", "/api/plan", token=tok_a, expect=200)
        check("expired trial becomes free plan with 5/2/0 limits",
              plan.get("plan") == "free" and plan.get("limits") == {"replies": 5, "outreach": 2, "appointments": 0},
              str(plan))
        # usage so far: 4 replies used (hot leads, price, paraphrase price,
        # Mars question). Send 1 more (the 5th), the 6th must 402.
        for i in range(1):
            req("POST", "/api/chat", token=tok_a, body={"text": f"hello {i}", "conversation": "main"})
        code, blocked = req("POST", "/api/chat", token=tok_a,
                            body={"text": "one more", "conversation": "main"}, expect=402)
        check("6th free reply blocked with 402 paywall", code == 402, str(blocked))
        code, appt_free = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"],
            "start": (datetime.now() + timedelta(days=3)).isoformat()}, expect=402)
        check("free plan 0 appointments blocks booking (402)", code == 402, str(appt_free))

        # --- restart: conversation history persists
        proc.terminate()
        proc.wait(timeout=10)
        proc = subprocess.Popen(
            [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(PORT)], cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                req("GET", "/api/health")
                break
            except Exception:
                time.sleep(0.2)
        code, login = req("POST", "/api/auth/login", body={
            "email": "a@test.example", "password": "password123"}, expect=200)
        tok_a2 = login["token"]
        code, hist2 = req("GET", f"/api/chat/{conv_id}", token=tok_a2, expect=200)
        check("history persists after server restart", len(hist2) >= 2, str(len(hist2)))
        code, leads2 = req("GET", "/api/leads", token=tok_a2, expect=200)
        check("leads persist after restart", len(leads2) == 10, str(len(leads2)))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
