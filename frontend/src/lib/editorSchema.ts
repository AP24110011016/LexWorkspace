// Editor schema shared by all clients. It must match the server's Yjs bridge (backend/app/ydoc.py):
// paragraphs, headings and tables carry a persistent `blockId` attribute; marks are bold/italic/underline.
import { Extension, type AnyExtension } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import Underline from "@tiptap/extension-underline";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import { Plugin, PluginKey } from "@tiptap/pm/state";
import type { Node as PMNode } from "@tiptap/pm/model";
import { ySyncPluginKey } from "y-prosemirror";

export const BLOCK_TYPES = ["paragraph", "heading", "table"];

export function newBlockId(): string {
  const bytes = new Uint8Array(6);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) crypto.getRandomValues(bytes);
  else for (let i = 0; i < 6; i++) bytes[i] = Math.floor(Math.random() * 256);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Gives every paragraph/heading/table a unique, persistent id. Ids are only assigned by the client
 * that made the local change (never while applying remote Yjs updates), so two clients never fight
 * over the same node. Splitting a paragraph copies its attrs; the second half gets a new id. */
export const BlockId = Extension.create({
  name: "blockId",
  addGlobalAttributes() {
    return [
      {
        types: BLOCK_TYPES,
        attributes: {
          blockId: {
            default: null,
            keepOnSplit: false,
            parseHTML: (el: HTMLElement) => el.getAttribute("data-block-id"),
            renderHTML: (attrs: Record<string, unknown>) => (attrs.blockId ? { "data-block-id": String(attrs.blockId) } : {}),
          },
        },
      },
      {
        types: ["heading"],
        attributes: {
          docxStyle: {
            default: null,
            parseHTML: (el: HTMLElement) => el.getAttribute("data-docx-style"),
            renderHTML: (attrs: Record<string, unknown>) => (attrs.docxStyle ? { "data-docx-style": String(attrs.docxStyle) } : {}),
          },
        },
      },
    ];
  },
  addProseMirrorPlugins() {
    return [
      new Plugin({
        key: new PluginKey("blockIdAssign"),
        appendTransaction: (trs, _old, state) => {
          if (!trs.some((tr) => tr.docChanged)) return null;
          if (trs.every((tr) => tr.getMeta(ySyncPluginKey)?.isChangeOrigin)) return null; // remote change
          const seen = new Set<string>();
          const tr = state.tr;
          let changed = false;
          state.doc.descendants((node: PMNode, pos: number) => {
            if (!BLOCK_TYPES.includes(node.type.name)) return true;
            const id = node.attrs.blockId as string | null;
            if (!id || seen.has(id)) {
              tr.setNodeMarkup(pos, undefined, { ...node.attrs, blockId: newBlockId() });
              changed = true;
            } else seen.add(id);
            return node.type.name !== "table"; // table cell paragraphs keep their own ids too
          });
          if (!changed) return null;
          tr.setMeta("addToHistory", false);
          return tr;
        },
      }),
    ];
  },
});

export function baseExtensions(): AnyExtension[] {
  return [
    StarterKit.configure({ history: false, codeBlock: false, blockquote: false, horizontalRule: false, code: false, strike: false }),
    Underline,
    Table.configure({ resizable: false }),
    TableRow,
    TableHeader,
    TableCell,
    BlockId,
  ];
}

/** Plain text of every top-level block, keyed by block id (mirrors the server's to_blocks). */
export function blockTexts(doc: PMNode): Record<string, string> {
  const out: Record<string, string> = {};
  doc.descendants((node) => {
    if ((node.type.name === "paragraph" || node.type.name === "heading") && node.attrs.blockId) {
      out[node.attrs.blockId as string] = node.textContent;
      return false;
    }
    if (node.type.name === "table" && node.attrs.blockId) {
      const rows: string[] = [];
      node.forEach((row) => {
        const cells: string[] = [];
        row.forEach((cell) => cells.push(cell.textContent));
        rows.push(cells.join(" | "));
      });
      out[node.attrs.blockId as string] = rows.join("\n");
      return false;
    }
    return true;
  });
  return out;
}
