"use client";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { EditorContent, useEditor, type Editor } from "@tiptap/react";
import Collaboration from "@tiptap/extension-collaboration";
import CollaborationCursor from "@tiptap/extension-collaboration-cursor";
import { TextSelection } from "@tiptap/pm/state";
import * as Y from "yjs";
import { getSessionUser, getToken } from "@/lib/api";
import { LexProvider, type ProviderEvents } from "@/lib/collab";
import { baseExtensions, blockTexts } from "@/lib/editorSchema";
import { Badge, cx } from "../ui";

export type SelectionInfo = { blockId: string; text: string; offset: number; blockText: string } | null;

function useProvider(p: LexProvider) {
  return useSyncExternalStore(
    (cb) => p.subscribe(cb),
    () => `${p.conn}|${p.saveState}|${p.pending.size}|${p.presence.map((u) => u.id + u.connections).join(",")}|${p.canEdit}|${p.lastError}|${p.rejected.length}|${p.isManualOffline}|${p.dropNextAck}`,
    () => "",
  );
}

export function CollabEditor({ branchId, color, events, onSelection, onEditor, highlightBlocks, focusBlock }: {
  branchId: string; color: string; events: ProviderEvents; onSelection: (s: SelectionInfo) => void;
  onEditor?: (e: Editor | null, p: LexProvider) => void; highlightBlocks: string[]; focusBlock: string | null;
}) {
  const user = getSessionUser();
  const eventsRef = useRef(events);
  eventsRef.current = events;
  const { doc, provider } = useMemo(() => {
    const d = new Y.Doc();
    const p = new LexProvider(branchId, getToken() || "", d, {
      onConflict: (c) => eventsRef.current.onConflict?.(c),
      onHead: (h) => eventsRef.current.onHead?.(h),
      onComments: () => eventsRef.current.onComments?.(),
      onReload: (r) => eventsRef.current.onReload?.(r),
      onRemoteUpdate: () => eventsRef.current.onRemoteUpdate?.(),
      onSaved: () => eventsRef.current.onSaved?.(),
    });
    return { doc: d, provider: p };
  }, [branchId]);
  useEffect(() => () => provider.destroy(), [provider]);
  useProvider(provider);

  const editor = useEditor({
    immediatelyRender: false,
    extensions: [
      ...baseExtensions(),
      Collaboration.configure({ document: doc, field: "default" }),
      CollaborationCursor.configure({ provider, user: { name: user?.name || "Someone", color } }),
    ],
    editorProps: { attributes: { spellcheck: "true" } },
    onSelectionUpdate: ({ editor: ed }) => {
      const { from, to, $from, $to } = ed.state.selection;
      const parent = $from.parent;
      if ($from.sameParent($to) && parent.attrs.blockId) {
        onSelection({ blockId: parent.attrs.blockId, text: ed.state.doc.textBetween(from, to), offset: from - $from.start(), blockText: parent.textContent });
      } else onSelection(null);
    },
  }, [doc]);

  useEffect(() => {
    if (!editor) return;
    provider.getBlockTexts = () => blockTexts(editor.state.doc);
    onEditor?.(editor, provider);
    return () => onEditor?.(null, provider);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor, provider]);

  const editable = provider.canEdit && provider.conn !== "revoked" && provider.conn !== "error";
  useEffect(() => { editor?.setEditable(editable); }, [editor, editable]);

  useEffect(() => {
    if (!focusBlock) return;
    const id = focusBlock.split(":")[0];
    const el = document.querySelector(`.lex-editor [data-block-id="${CSS.escape(id)}"]`);
    el?.scrollIntoView({ block: "center", behavior: "smooth" });
    el?.classList.add("lex-focus-block");
    const t = setTimeout(() => el?.classList.remove("lex-focus-block"), 2000);
    return () => clearTimeout(t);
  }, [focusBlock]);

  const hl = highlightBlocks.map((id) => `.lex-editor [data-block-id="${id.replace(/"/g, "")}"]{box-shadow:inset 3px 0 0 #f59e0b;background:#fffbeb;}`).join("\n");

  return (
    <div className="flex min-h-0 flex-col">
      <StatusBar provider={provider} />
      {provider.conn === "revoked" && (
        <div className="border-b border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800">
          <b>Access removed.</b> {provider.lastError || "You no longer have access to this case."}{" "}
          {provider.pending.size > 0 && <>Your {provider.pending.size} pending change(s) were <b>NOT saved</b> — they remain visible below only in this tab.</>}
        </div>
      )}
      {provider.rejected.length > 0 && provider.conn !== "revoked" && (
        <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-900">{provider.rejected.length} change(s) were refused by the server and not saved: {provider.rejected[provider.rejected.length - 1].reason}</div>
      )}
      {editor && <Toolbar editor={editor} disabled={!editable} />}
      <style>{hl}</style>
      <div className={cx("lex-editor min-h-0 flex-1 overflow-y-auto bg-white", !editable && "readonly")}>
        {!provider.synced && provider.conn === "connecting" ? <div className="p-8 text-sm text-ink-500">Connecting to the live document…</div> : null}
        <EditorContent editor={editor} />
      </div>
    </div>
  );
}

function StatusBar({ provider: p }: { provider: LexProvider }) {
  const [tools, setTools] = useState(false);
  const conn = {
    connecting: <Badge tone="gray">Connecting…</Badge>,
    online: <Badge tone="green">● Live</Badge>,
    offline: <Badge tone="amber">○ Offline</Badge>,
    revoked: <Badge tone="red">Access removed</Badge>,
    error: <Badge tone="red">Disconnected</Badge>,
  }[p.conn];
  const save = {
    saved: <span className="text-green-700">✓ All changes saved{p.lastSavedAt ? ` · ${new Date(p.lastSavedAt).toLocaleTimeString()}` : ""}</span>,
    saving: <span className="text-ink-600">Saving… ({p.pending.size})</span>,
    unsaved_offline: <span className="text-amber-700">Offline — {p.pending.size || "new"} change(s) kept in this tab, not yet saved</span>,
    not_saved: <span className="font-semibold text-red-700">Changes NOT saved</span>,
  }[p.saveState];
  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-ink-200 bg-white px-3 py-1.5 text-xs">
      {conn}
      <span>{save}</span>
      {!p.canEdit && p.conn === "online" && <Badge tone="gray">Read-only</Badge>}
      <div className="ml-auto flex items-center gap-1">
        {p.presence.map((u) => (
          <span key={u.id} title={`${u.name}${u.can_edit ? "" : " (read-only)"} · ${u.connections} tab(s)`}
            className="flex h-6 items-center rounded-full px-2 text-[11px] font-semibold text-white" style={{ background: u.color }}>{u.name.split(" ")[0]}</span>
        ))}
        <button className="btn btn-ghost btn-sm ml-2" onClick={() => setTools((x) => !x)} title="Tools to reproduce the recovery checks">Test tools ▾</button>
      </div>
      {tools && (
        <div className="flex w-full flex-wrap gap-2 border-t border-ink-100 pt-1.5">
          <button className="btn btn-secondary btn-sm" onClick={() => p.setOffline(!p.isManualOffline)}>{p.isManualOffline ? "Reconnect" : "Go offline"}</button>
          <button className={cx("btn btn-sm", p.dropNextAck ? "btn-primary" : "btn-secondary")} onClick={() => { p.dropNextAck = !p.dropNextAck; p.resendPending(); }}>
            {p.dropNextAck ? "Next “Saved” reply will be lost" : "Lose next “Saved” reply"}</button>
          <button className="btn btn-secondary btn-sm" onClick={() => p.resendPending()}>Re-send pending ({p.pending.size})</button>
          <span className="self-center text-ink-500">Re-sent changes keep their ids, so the server stores each one once.</span>
        </div>
      )}
    </div>
  );
}

function moveBlock(editor: Editor, dir: -1 | 1) {
  const { state, view } = editor;
  const $from = state.selection.$from;
  if ($from.depth < 1) return;
  const start = $from.before(1);
  const node = state.doc.nodeAt(start);
  if (!node) return;
  const end = start + node.nodeSize;
  const tr = state.tr;
  let insertAt: number;
  if (dir < 0) {
    const prev = state.doc.resolve(start).nodeBefore;
    if (!prev) return;
    tr.delete(start, end);
    insertAt = start - prev.nodeSize;
  } else {
    const next = state.doc.nodeAt(end);
    if (!next) return;
    tr.delete(start, end);
    insertAt = start + next.nodeSize;
  }
  tr.insert(insertAt, node); // same node, same blockId: comments and citations follow the clause
  tr.setSelection(TextSelection.near(tr.doc.resolve(insertAt + 1)));
  view.dispatch(tr.scrollIntoView());
  view.focus();
}

function Toolbar({ editor, disabled }: { editor: Editor; disabled: boolean }) {
  const B = ({ on, label, active, title }: { on: () => void; label: string; active?: boolean; title?: string }) => (
    <button type="button" title={title || label} disabled={disabled} onMouseDown={(e) => e.preventDefault()} onClick={on}
      className={cx("rounded px-2 py-1 text-xs font-medium hover:bg-ink-100 disabled:opacity-40", active && "bg-ink-200")}>{label}</button>
  );
  const c = () => editor.chain().focus();
  return (
    <div className="flex flex-wrap items-center gap-0.5 border-b border-ink-200 bg-ink-50 px-2 py-1">
      <B label="↶" title="Undo (your own changes)" on={() => c().undo().run()} />
      <B label="↷" title="Redo" on={() => c().redo().run()} />
      <span className="mx-1 h-4 w-px bg-ink-200" />
      <B label="B" active={editor.isActive("bold")} on={() => c().toggleBold().run()} />
      <B label="I" active={editor.isActive("italic")} on={() => c().toggleItalic().run()} />
      <B label="U" active={editor.isActive("underline")} on={() => c().toggleUnderline().run()} />
      <span className="mx-1 h-4 w-px bg-ink-200" />
      <B label="¶" title="Paragraph" active={editor.isActive("paragraph")} on={() => c().setParagraph().run()} />
      <B label="H1" active={editor.isActive("heading", { level: 1 })} on={() => c().toggleHeading({ level: 1 }).run()} />
      <B label="H2" active={editor.isActive("heading", { level: 2 })} on={() => c().toggleHeading({ level: 2 }).run()} />
      <B label="H3" active={editor.isActive("heading", { level: 3 })} on={() => c().toggleHeading({ level: 3 }).run()} />
      <span className="mx-1 h-4 w-px bg-ink-200" />
      <B label="• List" active={editor.isActive("bulletList")} on={() => c().toggleBulletList().run()} />
      <B label="1. List" active={editor.isActive("orderedList")} on={() => c().toggleOrderedList().run()} />
      <B label="Table" on={() => c().insertTable({ rows: 3, cols: 3, withHeaderRow: false }).run()} />
      {editor.isActive("table") && <><B label="+row" on={() => c().addRowAfter().run()} /><B label="+col" on={() => c().addColumnAfter().run()} /><B label="−table" on={() => c().deleteTable().run()} /></>}
      <span className="mx-1 h-4 w-px bg-ink-200" />
      <B label="Move clause ↑" title="Move this paragraph up (keeps its comments and source links)" on={() => moveBlock(editor, -1)} />
      <B label="Move clause ↓" title="Move this paragraph down" on={() => moveBlock(editor, 1)} />
    </div>
  );
}
