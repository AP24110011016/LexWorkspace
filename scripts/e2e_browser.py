"""Browser end-to-end check of the real UI (Next.js + Tiptap + Yjs) with two users.

Prerequisites: API on :8000 and frontend on :3000 running, data freshly reset
(`cd backend && python -m app.cli reset`, then restart the API). Requires `pip install playwright`
and a Chromium (`python -m playwright install chromium`, or set CHROME=/path/to/chrome).

    python scripts/e2e_browser.py            # prints each check; screenshots go to scripts/e2e-shots/
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, expect, sync_playwright

WEB = os.environ.get("WEB", "http://localhost:3000")
API = os.environ.get("API", "http://localhost:8000")
SHOTS = Path(__file__).parent / "e2e-shots"
SHOTS.mkdir(exist_ok=True)
expect.set_options(timeout=15000)
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def login(page: Page, who: str) -> None:
    page.goto(f"{WEB}/login")
    page.get_by_role("button", name=who).click()
    page.wait_for_url(f"{WEB}/")


def api_token(email: str, password: str) -> str:
    return httpx.post(f"{API}/api/auth/login", json={"email": email, "password": password}).json()["access_token"]


def para(page: Page, text: str):
    return page.locator(".lex-editor .ProseMirror p", has_text=text).first


def select_text(page: Page, text: str) -> None:
    """Select `text` inside the editor (like a user dragging over it)."""
    page.locator(".lex-editor .ProseMirror p", has_text=text).first.click()  # focus first, then select
    page.evaluate("""(t) => {
      const ps=[...document.querySelectorAll('.lex-editor .ProseMirror p')];
      const el=ps.find(p=>p.innerText.includes(t)); el.scrollIntoView();
      const w=document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n;
      while((n=w.nextNode())){ const i=n.textContent.indexOf(t); if(i>=0){
        const r=document.createRange(); r.setStart(n,i); r.setEnd(n,i+t.length);
        const s=window.getSelection(); s.removeAllRanges(); s.addRange(r); return; } } }""", text)
    page.wait_for_timeout(100)


def click_end_of(page: Page, text: str) -> None:
    p = para(page, text)
    p.click()
    page.keyboard.press("End")


def main() -> int:
    tm = api_token("maya@mehtarao.example", "Maya-Lex-2026!")
    H = {"Authorization": f"Bearer {tm}"}
    sah = next(m for m in httpx.get(f"{API}/api/matters", headers=H).json() if m["code"] == "A-ACQ-001")
    tree = httpx.get(f"{API}/api/matters/{sah['id']}/tree", headers=H).json()
    draft = next(d for d in tree["documents"] if d["kind"] == "draft")
    team = next(b["id"] for b in draft["branches"] if b["name"] == "team-draft")
    url = f"{WEB}/drafts/{draft['id']}?branch={team}"

    with sync_playwright() as p:
        launch = {"headless": True}
        if os.environ.get("CHROME"):
            launch["executable_path"] = os.environ["CHROME"]
        browser = p.chromium.launch(**launch)
        ctx_a, ctx_n, ctx_l = (browser.new_context(viewport={"width": 1500, "height": 950}) for _ in range(3))
        a, n, leena = ctx_a.new_page(), ctx_n.new_page(), ctx_l.new_page()

        # ---------------------------------------------------------------- permissions in the UI
        login(leena, "Leena Shah")
        leena.goto(url)
        expect(leena.get_by_text("does not exist or you do not have access")).to_be_visible()
        check("Leena cannot open the Sahyadri draft (UI)", True)
        leena.goto(f"{WEB}/")
        expect(leena.get_by_role("link", name="B-MATTER-001 Malabar Trading")).to_be_visible()
        check("Leena sees only Malabar", leena.get_by_text("Sahyadri").count() == 0 and leena.get_by_text("Aravali").count() == 0)

        # ---------------------------------------------------------------- two users, same branch
        login(a, "Arjun Rao")
        login(n, "Nisha Verma")
        a.goto(url); n.goto(url)
        for pg in (a, n):
            expect(pg.get_by_text("● Live").first).to_be_visible()
            expect(para(pg, "takes effect on 15 June 2027")).to_be_visible()
        expect(a.locator("span[title^='Nisha Verma']").first).to_be_visible()
        check("Presence shows both editors", True)
        a.screenshot(path=str(SHOTS / "01-editor-two-users.png"))

        # latency: Arjun types a marker, measure until Nisha's DOM shows it (same machine clock)
        click_end_of(a, "This amount is subject to negotiation")
        marker = f" [probe {int(time.time())}]"
        t0 = time.perf_counter()
        a.keyboard.type(marker, delay=0)
        n.wait_for_function("m => document.querySelector('.lex-editor .ProseMirror').innerText.includes(m)", arg=marker.strip(), timeout=10000)
        ms = (time.perf_counter() - t0) * 1000
        check("Edit appears for the other user", True, f"{ms:.0f} ms from Arjun's keystrokes to Nisha's screen (browser, incl. 120 ms send batching)")
        (Path(__file__).parent / ".browser-latency.txt").write_text(f"{ms:.0f}\n")
        expect(a.get_by_text("✓ All changes saved").first).to_be_visible()
        check("'Saved' shown after server ack", True)
        # undo marker
        for _ in range(len(marker)):
            a.keyboard.press("Backspace")
        expect(a.get_by_text("✓ All changes saved").first).to_be_visible()

        # ---------------------------------------------------------------- offline edits of the same sentence
        for pg in (a, n):
            pg.get_by_role("button", name="Test tools ▾").click()
            pg.get_by_role("button", name="Go offline").click()
            expect(pg.get_by_text("○ Offline").first).to_be_visible()
        # Arjun: 15 June → 1 July ; Nisha: 15 June → 15 July (same sentence)
        for pg, new in ((a, "1 July 2027"), (n, "15 July 2027")):
            p_ = para(pg, "takes effect on 15 June 2027")
            p_.click()
            pg.evaluate("""() => {
              const el=[...document.querySelectorAll('.lex-editor .ProseMirror p')].find(p=>p.innerText.includes('15 June 2027'));
              const r=document.createRange(); const tn=[...el.childNodes].find(x=>x.nodeType===3 && x.textContent.includes('15 June 2027'));
              const i=tn.textContent.indexOf('15 June 2027'); r.setStart(tn,i); r.setEnd(tn,i+'15 June 2027'.length);
              const s=window.getSelection(); s.removeAllRanges(); s.addRange(r); }""")
            pg.keyboard.type(new)
        expect(a.get_by_text("kept in this tab").first).to_be_visible()
        check("Offline edits kept in the tab, not shown as saved", True)
        a.get_by_role("button", name="Reconnect").click()
        expect(a.get_by_text("✓ All changes saved").first).to_be_visible()
        n.get_by_role("button", name="Reconnect").click()
        expect(n.get_by_text("editing conflict(s)").first).to_be_visible()
        n.get_by_role("button", name="Conflicts", exact=False).last.click()
        expect(n.get_by_text("needs a decision").first).to_be_visible()
        body = n.locator(".overflow-y-auto").last.inner_text()
        check("Both offline versions kept as a conflict", "1 July 2027" in body and "15 July 2027" in body)
        n.screenshot(path=str(SHOTS / "02-offline-conflict.png"))
        n.get_by_role("button", name="Use this version").first.click()
        expect(n.get_by_text("resolved").first).to_be_visible()
        time.sleep(0.8)
        ta = a.locator(".lex-editor .ProseMirror").inner_text()
        tn = n.locator(".lex-editor .ProseMirror").inner_text()
        check("Both copies converge after the decision", ta == tn)

        # ---------------------------------------------------------------- access removed while offline
        n.get_by_role("button", name="Go offline").click()
        click_end_of(n, "Disclosure to an authorised adviser")
        n.keyboard.type(" NISHA-UNSENT-EDIT")
        nisha_id = next(m["user_id"] for m in httpx.get(f"{API}/api/matters/{sah['id']}/members", headers=H).json() if m["name"] == "Nisha Verma")
        assert httpx.delete(f"{API}/api/matters/{sah['id']}/members/{nisha_id}", headers=H).status_code == 200
        n.get_by_role("button", name="Reconnect").click()
        expect(n.get_by_text("Access removed").first).to_be_visible()
        expect(n.get_by_text("NOT saved").first).to_be_visible()
        work = httpx.get(f"{API}/api/branches/{team}/working", headers=H).json()
        check("Removed user's pending edit was not saved", "NISHA-UNSENT-EDIT" not in str(work))
        n.screenshot(path=str(SHOTS / "03-access-removed.png"))
        check("Arjun's editor no longer shows Nisha's unsent text", "NISHA-UNSENT-EDIT" not in a.locator(".lex-editor .ProseMirror").inner_text())

        # ---------------------------------------------------------------- other pages render
        a.goto(f"{WEB}/matters/{sah['id']}?tab=Review%20table")
        expect(a.get_by_text("Different values — needs review").first).to_be_visible()
        expect(a.get_by_text("Unknown — not stated in the sources (not 0)").first).to_be_visible()
        a.screenshot(path=str(SHOTS / "04-review-table.png"), full_page=True)
        check("Review table shows conflicts and unknown notice period", True)
        a.goto(f"{WEB}/matters/{sah['id']}")
        expect(a.get_by_text("01_acquisition_agreement_v1.docx").first).to_be_visible()
        a.screenshot(path=str(SHOTS / "05-documents.png"))

        # ---------------------------------------------------------------- branch, AI, save, review, merge
        main_id = next(b["id"] for b in draft["branches"] if b["name"] == "main")
        r1 = httpx.get(f"{API}/api/branches/{main_id}", headers=H).json()["head"]["id"]
        ta = api_token("arjun@mehtarao.example", "Arjun-Lex-2026!")
        br = httpx.post(f"{API}/api/documents/{draft['id']}/branches", headers={"Authorization": f"Bearer {ta}"},
                        json={"name": "arjun-liability", "from_revision_id": r1}).json()["id"]
        a.goto(f"{WEB}/drafts/{draft['id']}?branch={br}")
        expect(a.get_by_text("● Live").first).to_be_visible()
        select_text(a, "INR 3,000,000")
        a.keyboard.type("INR 4,000,000")
        expect(a.get_by_text("✓ All changes saved").first).to_be_visible()
        expect(para(a, "shall not exceed INR 4,000,000. This amount")).to_be_visible()
        expect(a.get_by_text("Unsaved changes since r1").first).to_be_visible()
        check("Header shows unsaved changes since last version", True)
        a.get_by_role("button", name="Save version").click()
        a.get_by_placeholder("Change note").fill("Liability cap INR 4,000,000 per client request")
        a.locator("div.card button", has_text="Save version").last.click()
        expect(a.get_by_text("Saved version r").first).to_be_visible()
        check("Version saved from the UI", True)
        # AI rewrite (NORMAL): select the confidentiality sentence, ask, accept
        sel = "Each party shall protect confidential transaction information for three years from the effective date."
        select_text(a, sel)
        a.get_by_role("button", name="AI", exact=True).click()
        expect(a.get_by_text(sel[:40]).first).to_be_visible()
        a.get_by_role("button", name="Ask AI").click()
        expect(a.get_by_text("Waiting for review").first).to_be_visible(timeout=20000)
        a.screenshot(path=str(SHOTS / "06-ai-proposal.png"))
        a.get_by_role("button", name="Accept", exact=True).click()
        expect(a.get_by_text("Accepted — saved as a new version").first).to_be_visible()
        expect(para(a, "must protect confidential transaction information")).to_be_visible()
        check("AI proposal accepted only on click, becomes a revision", True)
        a.get_by_role("button", name="Request review…").click()
        a.get_by_role("button", name="Submit for review").click()
        a.wait_for_url("**/reviews/**")
        review_url = a.url
        check("Review requested from the editor", True)

        # Maya: preview, approve, merge
        maya = browser.new_context(viewport={"width": 1500, "height": 950}).new_page()
        login(maya, "Maya Sen")
        maya.goto(review_url)
        maya.get_by_role("button", name="Prepare merge preview").click()
        expect(maya.get_by_text("starting version r1").first).to_be_visible()
        maya.get_by_role("button", name="Approve as partner").click()
        expect(maya.get_by_text("Approved this exact version").first).to_be_visible()
        maya.screenshot(path=str(SHOTS / "07-review-approved.png"), full_page=True)
        maya.get_by_role("button", name="Merge approved version").click()
        expect(maya.get_by_text("Merged by Maya Sen").first).to_be_visible()
        maya.screenshot(path=str(SHOTS / "08-merged.png"), full_page=True)
        main_text = str(httpx.get(f"{API}/api/branches/{main_id}/working", headers=H).json())
        check("Approved merge updates protected main",
              "shall not exceed INR 4,000,000. This amount" in main_text and "must protect" in main_text and "INR 3,000,000" not in main_text)

        # Kabir comments on main (read-only editor, comments allowed)
        kab = browser.new_context(viewport={"width": 1500, "height": 950}).new_page()
        login(kab, "Kabir Das")
        kab.goto(f"{WEB}/drafts/{draft['id']}?branch={main_id}")
        expect(kab.get_by_text("Protected — read-only").first).to_be_visible()
        select_text(kab, "INR 4,000,000")
        kab.get_by_placeholder("Write a comment…").fill("Commercial terms proposed INR 5,000,000 — confirm with client.")
        kab.get_by_role("button", name="Comment", exact=True).click()
        expect(kab.get_by_text("Commercial terms proposed INR 5,000,000").first).to_be_visible()
        check("Invited reviewer comments on a passage", True)
        kab.screenshot(path=str(SHOTS / "09-reviewer-comment.png"))
        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} browser checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
