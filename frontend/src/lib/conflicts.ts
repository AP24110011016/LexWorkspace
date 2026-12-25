// Offline-conflict detection (pure function, unit-tested in conflicts.test.ts).
//
// Yjs always converges, but if two people rewrote the same sentence offline the converged text can
// be an unreadable interleaving. So on reconnect we compare, per paragraph:
//   base   = text when this tab went offline
//   local  = text in this tab now (includes the offline edit)
//   server = text the server already saved (may include another user's offline edit)
// If both sides changed the same paragraph differently, both intended texts are recorded as a
// conflict for a person to choose — nobody's work is silently discarded.

export type ConflictItem = { block_id: string; base: string; mine: string; theirs: string };

export function detectConflicts(
  base: Record<string, string>,
  local: Record<string, string>,
  server: Record<string, string>,
): ConflictItem[] {
  const out: ConflictItem[] = [];
  for (const id of Object.keys(base)) {
    const b = base[id];
    const mine = local[id];
    const theirs = server[id];
    if (mine === undefined || theirs === undefined) continue; // deleted on one side: CRDT keeps deletion; comments flag it
    if (mine !== b && theirs !== b && mine !== theirs) out.push({ block_id: id, base: b, mine, theirs });
  }
  return out;
}
