"""Git-style version control for drafts: immutable revisions, revision DAG, merge base (lowest
common ancestor), human-readable diff and clause-by-clause three-way merge.

Pure functions (`merge_base_of`, `three_way_merge`, `apply_resolutions`, `diff_contents`) take
plain data so they can be unit-tested without a database.
"""
from __future__ import annotations

import difflib
import re
from collections import deque
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import docmodel as dm
from .models import Branch, Document, Revision, RevisionParent, User


class MergeError(Exception):
    """The merge cannot proceed safely (no/ambiguous merge base, unresolved conflict...)."""


# ------------------------------------------------------------------ revision creation
def create_revision(
    db: Session,
    *,
    doc: Document,
    branch: Branch | None,
    author: User | None,
    content: dict,
    message: str,
    kind: str,
    parents: list[str],
    idempotency_key: str | None = None,
    restored_from_id: str | None = None,
) -> Revision:
    """Insert an immutable revision with its parent links (caller commits)."""
    content = dm.normalize(content)
    # Serialise per-document sequence numbers.
    db.execute(select(Document.id).where(Document.id == doc.id).with_for_update())
    seq = (db.scalar(select(func.max(Revision.seq)).where(Revision.document_id == doc.id)) or 0) + 1
    rev = Revision(
        document_id=doc.id,
        seq=seq,
        branch_id=branch.id if branch else None,
        author_id=author.id if author else None,
        message=message.strip() or "(no message)",
        kind=kind,
        content=content,
        content_hash=dm.content_hash(content),
        idempotency_key=idempotency_key,
        restored_from_id=restored_from_id,
    )
    db.add(rev)
    db.flush()
    for pos, pid in enumerate(parents):
        db.add(RevisionParent(revision_id=rev.id, position=pos, parent_id=pid))
    db.flush()
    return rev


def advance_head(db: Session, branch: Branch, expected_head: str, new_head: str) -> None:
    """Compare-and-set on the branch head; a concurrent change makes this fail loudly."""
    res = db.execute(
        update(Branch)
        .where(Branch.id == branch.id, Branch.head_revision_id == expected_head)
        .values(head_revision_id=new_head)
    )
    if res.rowcount != 1:
        raise HTTPException(409, "The branch changed while saving. Reload and try again.")
    branch.head_revision_id = new_head


# ------------------------------------------------------------------ graph & merge base
def parent_map(db: Session, document_id: str) -> dict[str, list[str]]:
    rows = db.execute(
        select(RevisionParent.revision_id, RevisionParent.parent_id, RevisionParent.position)
        .join(Revision, Revision.id == RevisionParent.revision_id)
        .where(Revision.document_id == document_id)
        .order_by(RevisionParent.position)
    ).all()
    parents: dict[str, list[str]] = {}
    for rid, pid, _ in rows:
        parents.setdefault(rid, []).append(pid)
    return parents


def ancestors(parents: dict[str, list[str]], rev: str) -> set[str]:
    seen = {rev}
    q = deque([rev])
    while q:
        for p in parents.get(q.popleft(), []):
            if p not in seen:
                seen.add(p)
                q.append(p)
    return seen


def merge_base_of(parents: dict[str, list[str]], a: str, b: str) -> str:
    """Lowest common ancestor of a and b. Raises MergeError if none or ambiguous."""
    common = ancestors(parents, a) & ancestors(parents, b)
    if not common:
        raise MergeError("These drafts have no shared starting version, so they cannot be merged safely.")
    best = {c for c in common if not any(c != d and c in ancestors(parents, d) for d in common)}
    if len(best) != 1:
        raise MergeError(
            "There is more than one equally recent shared starting version (criss-cross history). "
            "Merge one branch into the other first so the starting version is unambiguous."
        )
    return best.pop()


# ------------------------------------------------------------------ diff
_TOKEN = re.compile(r"\s+|[^\s]+")


def word_diff(a: str, b: str) -> list[dict]:
    ta, tb = _TOKEN.findall(a), _TOKEN.findall(b)
    out: list[dict] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=ta, b=tb, autojunk=False).get_opcodes():
        if op == "equal":
            out.append({"op": "eq", "text": "".join(ta[i1:i2])})
        else:
            if i2 > i1:
                out.append({"op": "del", "text": "".join(ta[i1:i2])})
            if j2 > j1:
                out.append({"op": "ins", "text": "".join(tb[j1:j2])})
    return out


def diff_contents(old: dict, new: dict) -> list[dict]:
    """Block-level diff keyed by persistent block id, in the new document's order, with removed
    blocks shown where they used to be."""
    om, nm = dm.block_map(old), dm.block_map(new)
    old_ids = [b["id"] for b in old["blocks"]]
    new_ids = [b["id"] for b in new["blocks"]]
    common_old = [i for i in old_ids if i in nm]
    common_new = [i for i in new_ids if i in om]
    # Blocks outside the longest common subsequence of common ids have moved.
    sm = difflib.SequenceMatcher(a=common_old, b=common_new, autojunk=False)
    stable = set()
    for blk in sm.get_matching_blocks():
        stable.update(common_old[blk.a: blk.a + blk.size])
    rows: list[dict] = []
    removed_after: dict[str | None, list[str]] = {}
    prev = None
    for bid in old_ids:
        if bid not in nm:
            removed_after.setdefault(prev, []).append(bid)
        else:
            prev = bid

    def emit_removed(after):
        for rid in removed_after.get(after, []):
            ob = om[rid]
            rows.append({"block_id": rid, "op": "removed", "type": ob["type"], "old": dm.block_text(ob), "new": None})

    emit_removed(None)
    for bid in new_ids:
        nb = nm[bid]
        if bid not in om:
            rows.append({"block_id": bid, "op": "added", "type": nb["type"], "old": None, "new": dm.block_text(nb)})
        else:
            ob = om[bid]
            changed = dm.block_signature(ob) != dm.block_signature(nb)
            moved = bid not in stable
            op = "modified" if changed else "unchanged"
            if moved:
                op = "moved_modified" if changed else "moved"
            row = {"block_id": bid, "op": op, "type": nb["type"], "old": dm.block_text(ob), "new": dm.block_text(nb)}
            if changed:
                row["words"] = word_diff(row["old"], row["new"])
                if dm.block_text(ob) == dm.block_text(nb):
                    row["format_only"] = True
            rows.append(row)
        emit_removed(bid)
    return rows


# ------------------------------------------------------------------ three-way merge
@dataclass
class _Sides:
    base: dict
    target: dict  # "ours": the branch being merged into
    source: dict  # "theirs": the branch being merged


def _label(b: dict | None) -> str:
    if not b:
        return ""
    t = dm.block_text(b)
    return t if len(t) <= 70 else t[:67] + "…"


def three_way_merge(base: dict, target: dict, source: dict, order_choice: str = "target") -> dict:
    """Clause-by-clause merge. Returns {"slots", "conflicts", "rows", "order_conflict"}.

    Each block id is decided independently:
      unchanged on one side → take the other side's version (or deletion);
      changed identically on both → take it; changed differently → conflict;
      deleted on one side and edited on the other → conflict (never silently lost).
    """
    B, T, S = dm.block_map(base), dm.block_map(target), dm.block_map(source)
    sig = dm.block_signature
    decided: dict[str, dict | None] = {}  # id -> block to keep (None = removed)
    conflicts: dict[str, dict] = {}
    rows: list[dict] = []
    all_ids = list(dict.fromkeys([b["id"] for b in base["blocks"]] + [b["id"] for b in target["blocks"]]
                                 + [b["id"] for b in source["blocks"]]))
    for bid in all_ids:
        b, t, s = B.get(bid), T.get(bid), S.get(bid)
        decision = ""
        if b is not None:
            if t is not None and s is not None:
                if sig(t) == sig(s):
                    decided[bid], decision = t, ("unchanged" if sig(t) == sig(b) else "same_change")
                elif sig(t) == sig(b):
                    decided[bid], decision = s, "from_source"
                elif sig(s) == sig(b):
                    decided[bid], decision = t, "from_target"
                else:
                    decision = "conflict"
                    conflicts[bid] = {"id": f"c-{bid}", "block_id": bid, "kind": "both_modified"}
            elif t is not None and s is None:
                if sig(t) == sig(b):
                    decided[bid], decision = None, "deleted_in_source"
                else:
                    decision = "conflict"
                    conflicts[bid] = {"id": f"c-{bid}", "block_id": bid, "kind": "edited_in_target_deleted_in_source"}
            elif t is None and s is not None:
                if sig(s) == sig(b):
                    decided[bid], decision = None, "deleted_in_target"
                else:
                    decision = "conflict"
                    conflicts[bid] = {"id": f"c-{bid}", "block_id": bid, "kind": "deleted_in_target_edited_in_source"}
            else:
                decided[bid], decision = None, "deleted_in_both"
        else:
            if t is not None and s is not None and sig(t) != sig(s):
                decision = "conflict"
                conflicts[bid] = {"id": f"c-{bid}", "block_id": bid, "kind": "both_added"}
            elif t is not None:
                decided[bid], decision = t, ("added_in_target" if s is None else "same_change")
            else:
                decided[bid], decision = s, "added_in_source"
        if bid in conflicts:
            conflicts[bid].update({"base": b, "target": t, "source": s})
        rows.append({
            "block_id": bid,
            "label": _label(t or s or b),
            "base": dm.block_text(b) if b else None,
            "target": dm.block_text(t) if t else None,
            "source": dm.block_text(s) if s else None,
            "decision": decision,
            "conflict_id": conflicts[bid]["id"] if bid in conflicts else None,
        })

    # ---- order: moves are detected relative to the base order of blocks present everywhere
    common = [x for x in (b["id"] for b in base["blocks"]) if x in T and x in S]
    seq_t = [x for x in (b["id"] for b in target["blocks"]) if x in common]
    seq_s = [x for x in (b["id"] for b in source["blocks"]) if x in common]
    order_conflict = False
    if seq_t == common:
        primary, other = source, target
    elif seq_s == common or seq_s == seq_t:
        primary, other = target, source
    else:
        order_conflict = True
        primary, other = (source, target) if order_choice == "source" else (target, source)

    keep = set(decided) | set(conflicts)
    keep = {x for x in keep if decided.get(x, True) is not None or x in conflicts}
    order: list[str] = [x for x in (b["id"] for b in primary["blocks"]) if x in keep]
    placed = set(order)
    other_ids = [b["id"] for b in other["blocks"]]
    for idx, x in enumerate(other_ids):
        if x in keep and x not in placed:
            pos = 0
            for prev in reversed(other_ids[:idx]):
                if prev in placed:
                    pos = order.index(prev) + 1
                    break
            order.insert(pos, x)
            placed.add(x)
    for x in keep:  # blocks only in base that conflict (deleted on both sides cannot conflict)
        if x not in placed:
            order.append(x)

    slots = [{"conflict_id": conflicts[x]["id"]} if x in conflicts else {"block": decided[x]} for x in order]
    row_pos = {x: i for i, x in enumerate(order)}
    rows.sort(key=lambda r: row_pos.get(r["block_id"], len(order)))
    return {"slots": slots, "conflicts": list(conflicts.values()), "rows": rows, "order_conflict": order_conflict}


def apply_resolutions(merge: dict, resolutions: dict) -> dict:
    """Build final content. Raises MergeError if any conflict is unresolved."""
    conflicts = {c["id"]: c for c in merge["conflicts"]}
    missing = [cid for cid in conflicts if cid not in resolutions]
    if merge.get("order_conflict") and "order" not in resolutions:
        missing.append("order")
    if missing:
        raise MergeError(f"{len(missing)} conflict(s) still need a decision")
    blocks: list[dict] = []
    for slot in merge["slots"]:
        if "block" in slot:
            blocks.append(slot["block"])
            continue
        c = conflicts[slot["conflict_id"]]
        r = resolutions[c["id"]]
        choice = r["choice"]
        if choice == "target":
            if c["target"]:
                blocks.append(c["target"])
        elif choice == "source":
            if c["source"]:
                blocks.append(c["source"])
        elif choice == "both":
            if c["target"]:
                blocks.append(c["target"])
            if c["source"]:
                blocks.append({**c["source"], "id": c["source"]["id"] + "-s"})
        elif choice == "custom":
            template = c["target"] or c["source"] or c["base"]
            blocks.append({**template, "runs": [{"text": r.get("text", ""), "marks": []}]})
        elif choice == "delete":
            pass
        else:
            raise MergeError(f"Unknown resolution '{choice}'")
    return dm.normalize({"blocks": blocks})
