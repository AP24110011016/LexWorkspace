import { describe, expect, it } from "vitest";
import { detectConflicts } from "./conflicts";

describe("detectConflicts (offline same-paragraph edits)", () => {
  const base = { p1: "takes effect on 15 June 2027", p2: "cap INR 3,000,000", p3: "confidentiality" };

  it("flags a paragraph changed differently on both sides", () => {
    const local = { ...base, p1: "takes effect on 15 July 2027" };
    const server = { ...base, p1: "takes effect on 1 July 2027" };
    expect(detectConflicts(base, local, server)).toEqual([
      { block_id: "p1", base: base.p1, mine: "takes effect on 15 July 2027", theirs: "takes effect on 1 July 2027" },
    ]);
  });

  it("does not flag edits to different paragraphs (CRDT combines them safely)", () => {
    const local = { ...base, p1: "takes effect on 1 July 2027" };
    const server = { ...base, p2: "cap INR 4,000,000" };
    expect(detectConflicts(base, local, server)).toEqual([]);
  });

  it("does not flag identical edits or one-sided edits", () => {
    const same = { ...base, p2: "cap INR 4,000,000" };
    expect(detectConflicts(base, same, same)).toEqual([]);
    expect(detectConflicts(base, same, base)).toEqual([]);
    expect(detectConflicts(base, base, same)).toEqual([]);
  });

  it("ignores paragraphs deleted on one side (comments mark those unresolved instead)", () => {
    const local = { p1: "x", p3: base.p3 } as Record<string, string>;
    const server = { ...base, p2: "changed" };
    expect(detectConflicts(base, local, server)).toEqual([]);
  });
});
