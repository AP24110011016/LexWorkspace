// Interop check: the server (pycrdt) and the browser (Yjs + y-prosemirror + Tiptap schema) must
// read and write the same document structure. Run with the API up: node scripts/yjs-interop.mjs
import * as Y from "yjs";
import { getSchema } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import Underline from "@tiptap/extension-underline";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import { Extension } from "@tiptap/core";
import { yXmlFragmentToProseMirrorRootNode, prosemirrorToYXmlFragment } from "y-prosemirror";

const API = process.env.API || "http://127.0.0.1:8000";
const BlockId = Extension.create({ name: "blockId", addGlobalAttributes() { return [
  { types: ["paragraph", "heading", "table"], attributes: { blockId: { default: null } } },
  { types: ["heading"], attributes: { docxStyle: { default: null } } }]; } });
const schema = getSchema([StarterKit.configure({ history: false }), Underline, Table, TableRow, TableHeader, TableCell, BlockId]);

const j = async (path, opts = {}, token) => {
  const r = await fetch(API + path, { ...opts, headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) } });
  if (!r.ok) throw new Error(path + " " + r.status + " " + (await r.text()));
  return r.json();
};
const b64 = (u) => Buffer.from(u).toString("base64");
const unb64 = (s) => new Uint8Array(Buffer.from(s, "base64"));

const login = async (email, password) => (await j("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) })).access_token;
const tok = await login("arjun@mehtarao.example", "Arjun-Lex-2026!");
const matters = await j("/api/matters", {}, tok);
const sah = matters.find((m) => m.code === "A-ACQ-001");
const tree = await j(`/api/matters/${sah.id}/tree`, {}, tok);
const draft = tree.documents.find((d) => d.kind === "draft");
const branch = draft.branches.find((b) => b.name === "team-draft");

function connect(token, branchId) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(`${API.replace("http", "ws")}/ws/collab/${branchId}`);
    const doc = new Y.Doc();
    const acks = new Map();
    ws.onopen = () => ws.send(JSON.stringify({ t: "auth", token }));
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.t === "welcome") ws.send(JSON.stringify({ t: "sync", sv: b64(Y.encodeStateVector(doc)) }));
      if (m.t === "sync") { Y.applyUpdate(doc, unb64(m.update), "server"); resolve({ ws, doc, acks, blocks: m.blocks }); }
      if (m.t === "update") Y.applyUpdate(doc, unb64(m.update), "server");
      if (m.t === "ack") acks.get(m.id)?.(m);
    };
    ws.onerror = reject;
  });
}

const c = await connect(tok, branch.id);
// 1) server-written doc → ProseMirror with the real editor schema
const pm = yXmlFragmentToProseMirrorRootNode(c.doc.getXmlFragment("default"), schema);
pm.check();
const texts = {};
pm.descendants((n) => { if (n.attrs?.blockId) { texts[n.attrs.blockId] = n.textContent; return false; } return true; });
const serverBlocks = c.blocks;
const same = Object.keys(serverBlocks).every((id) => serverBlocks[id] === texts[id]);
console.log("decode server doc with Tiptap schema:", same ? "OK" : "MISMATCH", Object.keys(texts).length, "blocks");
const heading = pm.content.content.find((n) => n.type.name === "heading");
console.log("heading level type:", typeof heading.attrs.level, heading.attrs.level);

// 2) ProseMirror-generated content (as the browser would write it) → server decode
const tmp = new Y.Doc();
const json = { type: "doc", content: [
  { type: "heading", attrs: { level: 2, blockId: "interop-h" }, content: [{ type: "text", text: "Interop heading" }] },
  { type: "paragraph", attrs: { blockId: "interop-p" }, content: [{ type: "text", text: "Bold ", marks: [{ type: "bold" }] }, { type: "text", text: "and हिन्दी", marks: [{ type: "italic" }] }] },
  { type: "bulletList", content: [{ type: "listItem", content: [{ type: "paragraph", attrs: { blockId: "interop-li" }, content: [{ type: "text", text: "item" }] }] }] },
] };
const frag = c.doc.getXmlFragment("default");
const before = Y.encodeStateVector(c.doc);
c.doc.transact(() => {
  // append the PM-generated elements at the end of the live document
  prosemirrorToYXmlFragment(schema.nodeFromJSON(json), tmp.getXmlFragment("default"));
  const els = tmp.getXmlFragment("default").toArray().map((el) => el.clone());
  frag.insert(frag.length, els);
});
const upd = Y.encodeStateAsUpdate(c.doc, before);
const id = "interop-" + Date.now();
const ack = await new Promise((res) => { c.acks.set(id, res); c.ws.send(JSON.stringify({ t: "update", id, update: b64(upd) })); });
console.log("server ack:", ack.status);
const working = await j(`/api/branches/${branch.id}/working`, {}, tok);
const tail = working.content.blocks.slice(-3).map((b) => [b.id, b.type, b.level ?? "", b.list ?? "", b.runs.map((r) => r.text + "[" + r.marks.join(",") + "]").join("")]);
console.log("server decoded PM content:", JSON.stringify(tail));
c.ws.close();
