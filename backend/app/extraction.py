"""Rule-based finder for the review table (effective date, liability cap, notice period).

Every finding records the exact file version and paragraph it came from. Absence is recorded
explicitly ("absent") and "no notice period agreed" as "not_agreed" — a missing value is never
turned into 0 days. Findings are re-derived per file version; older versions keep their own
findings, so replacing a source never redirects an existing citation to the new file.
"""
from __future__ import annotations

import re
from datetime import date

FIELDS = {
    "effective_date": "Effective date",
    "liability_cap": "Liability cap",
    "notice_period": "Notice period",
}
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], start=1)}
DATE_RE = re.compile(r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})\b", re.I)
INR_RE = re.compile(r"\bINR\s?([\d,]+)\b")
DAYS_RE = re.compile(r"\b(\d{1,3})\s+(?:calendar\s+|business\s+|working\s+)?days?\b", re.I)
EFFECTIVE_KW = re.compile(r"takes effect|effective date|effective on|becomes effective|commenc", re.I)
LIABILITY_KW = re.compile(r"liabilit", re.I)
NOTICE_KW = re.compile(r"\bnotice\b", re.I)
NOT_AGREED = re.compile(r"no notice period has been agreed|notice period is (?:still )?undecided|not (?:yet )?(?:been )?agreed", re.I)
PROPOSED = re.compile(r"\bpropos|\bsuggest", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _fmt_inr(n: int) -> str:
    return f"INR {n:,}"


def _clause(par: dict) -> str:
    c = (par.get("clause") or "").strip()
    m = re.match(r"^(\d+)\.\s*(.*)$", c)
    if m:
        return f"clause {m.group(1)} ({m.group(2)})" if m.group(2) else f"clause {m.group(1)}"
    return c or (f"page {par['page']}" if par.get("page") else "")


def extract(paragraphs: list[dict]) -> list[dict]:
    """Return findings for one file version: [{field, kind, value, display, paragraph_index,
    clause_label, sentence}]."""
    found: list[dict] = []
    seen: set[str] = set()
    for par in paragraphs:
        if par.get("style", "").startswith("Heading") or par.get("style") == "Title":
            continue
        for sentence in SENT_SPLIT.split(par["text"]):
            kind = "proposed" if PROPOSED.search(sentence) else "stated"
            if EFFECTIVE_KW.search(sentence):
                m = DATE_RE.search(sentence)
                if m:
                    d = date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
                    found.append(dict(field="effective_date", kind=kind, value=d.isoformat(),
                                      display=f"{d.day} {d.strftime('%B')} {d.year}",
                                      paragraph_index=par["index"], clause_label=_clause(par), sentence=sentence))
                    seen.add("effective_date")
            if LIABILITY_KW.search(sentence):
                m = INR_RE.search(sentence)
                if m:
                    n = int(m.group(1).replace(",", ""))
                    found.append(dict(field="liability_cap", kind=kind, value=str(n), display=_fmt_inr(n),
                                      paragraph_index=par["index"], clause_label=_clause(par), sentence=sentence))
                    seen.add("liability_cap")
            if NOTICE_KW.search(sentence):
                if NOT_AGREED.search(sentence):
                    found.append(dict(field="notice_period", kind="not_agreed", value=None,
                                      display="Not agreed (no number of days given)",
                                      paragraph_index=par["index"], clause_label=_clause(par), sentence=sentence))
                    seen.add("notice_period")
                else:
                    m = DAYS_RE.search(sentence)
                    if m:
                        n = int(m.group(1))
                        found.append(dict(field="notice_period", kind=kind, value=str(n), display=f"{n} days",
                                          paragraph_index=par["index"], clause_label=_clause(par), sentence=sentence))
                        seen.add("notice_period")
    for f, label in FIELDS.items():
        if f not in seen:
            found.append(dict(field=f, kind="absent", value=None, display=f"No {label.lower()} clause found",
                              paragraph_index=None, clause_label="", sentence=""))
    return found


def summarize(field: str, current: list[dict], corrections: list[dict]) -> dict:
    """Review status for one row, from findings of the source versions under review."""
    values = {f["value"] for f in current if f["kind"] in ("stated", "proposed")}
    not_agreed = any(f["kind"] == "not_agreed" for f in current)
    approved = [c for c in corrections if c["status"] == "approved"]
    pending = [c for c in corrections if c["status"] == "proposed"]
    if len(values) > 1 or (values and not_agreed):
        status, label = "conflict", "Different values — needs review"
    elif not values:
        status, label = "unknown", "Unknown — not stated in the sources (not 0)"
    elif all(f["kind"] == "proposed" for f in current if f["kind"] in ("stated", "proposed")):
        status, label = "proposed", "Proposed only — needs confirmation"
    else:
        status, label = "consistent", "Sources agree"
    if approved:
        label += f" · lawyer correction approved by partner ({approved[-1]['value']})"
    elif pending:
        label += f" · lawyer correction entered, not approved ({pending[-1]['value']})"
    return {"status": status, "status_label": label}
