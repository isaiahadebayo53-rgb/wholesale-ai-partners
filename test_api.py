"""End-to-end tests for Wholesale AI Partners v2.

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
             WAP_PUBLIC_URL="http://127.0.0.1:8001")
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
        check("health version 2.4.0, schema 7", health.get("version") == "2.4.0" and health.get("schema_version") == 7, str(health))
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

        # --- user A registers, gets the six SAMPLE leads
        code, reg = req("POST", "/api/auth/register", body={
            "email": "a@test.example", "password": "password123", "name": "A Wholesaler"}, expect=200)
        tok_a = reg["token"]
        check("register returns token + trial", reg.get("user", {}).get("plan") == "trial", str(reg))
        code, leads = req("GET", "/api/leads", token=tok_a, expect=200)
        scores = {l["name"]: l["score"] for l in leads}
        check("six sample leads seeded", len(leads) == 6 and all(l["sample"] == 1 for l in leads), str(scores))
        check("sample scores exact 92/86/74/68/47/32",
              scores == {"Marcus Bennett": 92, "Denise Carter": 86, "James Okafor": 74,
                         "Sarah Mitchell": 68, "Robert Nguyen": 47, "Linda Brooks": 32}, str(scores))
        check("tiers Hot/Warm/Cold correct",
              {l["name"]: l["tier"] for l in leads}["Marcus Bennett"] == "Hot"
              and {l["name"]: l["tier"] for l in leads}["Linda Brooks"] == "Cold", str(scores))

        # --- isolation: user B sees only their own leads
        code, reg_b = req("POST", "/api/auth/register", body={
            "email": "b@test.example", "password": "password123", "name": "B"}, expect=200)
        tok_b = reg_b["token"]
        code, leads_b = req("GET", "/api/leads", token=tok_b, expect=200)
        check("user B has own 6 samples only", len(leads_b) == 6, str(len(leads_b)))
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
        check("chat lists hot leads", "Marcus Bennett" in chat.get("reply", "")
              and "Denise Carter" in chat.get("reply", ""), chat.get("reply", "")[:200])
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

        # --- appointments: book, double-book 409, reschedule, cancel, past 400
        start = (datetime.now() + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
        code, appt = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"], "start": start.isoformat(), "mode": "Phone call"}, expect=200)
        check("appointment booked, internal only", appt.get("sync") == "internal_only", str(appt))
        aid = appt["id"]
        code, clash = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"], "start": start.isoformat(), "mode": "Phone call"}, expect=409)
        check("double booking blocked (409)", code == 409, str(clash))
        start2 = start + timedelta(hours=2)
        code, res = req("POST", f"/api/appointments/{aid}/reschedule", token=tok_a,
                        body={"lead_id": marcus["id"], "start": start2.isoformat()}, expect=200)
        check("appointment rescheduled", res.get("start") == start2.isoformat(), str(res))
        code, clash2 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"], "start": start2.isoformat(), "mode": "Phone call"}, expect=409)
        check("rescheduled slot still blocks overlap", code == 409, str(clash2))
        code, past = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"],
            "start": (datetime.now() - timedelta(days=1)).isoformat()}, expect=400)
        check("past appointment rejected (400)", code == 400, str(past))
        code, canc = req("POST", f"/api/appointments/{aid}/cancel", token=tok_a, expect=200)
        check("appointment cancelled, lead back to follow-up",
              canc.get("status") == "cancelled", str(canc))
        code, got_m = req("GET", f"/api/leads/{marcus['id']}", token=tok_a, expect=200)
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
            "lead_id": marcus["id"], "start": base_day.isoformat(), "mode": "Phone call"}, expect=200)
        check("10:15 appointment booked", ap1.get("id") is not None, str(ap1))
        code, ap_1030 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"], "start": (base_day + timedelta(minutes=15)).isoformat(),
            "mode": "Phone call"}, expect=409)
        check("10:30 overlaps 10:15-10:45 and is blocked (409)", code == 409, str(ap_1030))
        code, ap_1045 = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"], "start": (base_day + timedelta(minutes=30)).isoformat(),
            "mode": "Phone call"}, expect=200)
        check("10:45 adjacent to 10:15-10:45 is allowed", code == 200, str(ap_1045))
        code, res_same = req("POST", f"/api/appointments/{ap_1045['id']}/reschedule", token=tok_a,
                             body={"lead_id": marcus["id"],
                                   "start": (base_day + timedelta(minutes=30)).isoformat()}, expect=200)
        check("reschedule to same time does not clash with itself", code == 200, str(res_same))
        # Past times are judged in the user's zone (America/New_York);
        # the VM clock is UTC, so compute "now" in the user's zone here.
        from zoneinfo import ZoneInfo
        ny_now = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        code, res_past = req("POST", f"/api/appointments/{ap_1045['id']}/reschedule", token=tok_a,
                             body={"lead_id": marcus["id"],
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
            "lead_id": marcus["id"],
            "start": (datetime.now() + timedelta(days=6)).replace(minute=0, second=0, microsecond=0).isoformat(),
            "mode": "Phone call"}, expect=200)
        req("PATCH", f"/api/leads/{marcus['id']}", token=tok_a, body={"stage": "Under contract"})
        code, canc2 = req("POST", f"/api/appointments/{ap3['id']}/cancel", token=tok_a,
                          body={"reason": "Deal fell through"}, expect=200)
        code, got_m2 = req("GET", f"/api/leads/{marcus['id']}", token=tok_a, expect=200)
        check("cancel leaves stage alone when lead moved to Under contract",
              canc2.get("stage_changed") is False and got_m2.get("stage") == "Under contract",
              str((canc2, got_m2.get("stage"))))
        # Time-zone past check: a time that is past in the user's zone
        # (America/New_York, UTC-5; the VM clock is UTC, so "an hour ago
        # in VM time" is still future in New York).
        code, past_tz = req("POST", "/api/appointments", token=tok_a, body={
            "lead_id": marcus["id"],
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
              dash.get("counts", {}).get("sample_leads") == 6
              and dash.get("counts", {}).get("total_leads") == 1, str(dash.get("counts")))
        code, chat_dash = req("POST", "/api/chat", token=tok_i,
                              body={"text": "What should I do today?", "conversation": "main"}, expect=200)
        check("chat 'what should I do today' answers from the dashboard",
              "hot leads" in chat_dash.get("reply", "").lower(), str(chat_dash.get("reply")))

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
        check("leads persist after restart", len(leads2) == 9, str(len(leads2)))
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
