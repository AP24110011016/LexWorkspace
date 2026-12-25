// LexProvider: Yjs sync over the authenticated LexWorkspace WebSocket (see backend/app/collab.py).
//
// - Every local change is sent with a client-generated id and stays "pending" until the server
//   confirms it was committed to the database ("ack"). Only then does the UI say "Saved".
// - A lost ack is harmless: pending updates are re-sent with the SAME id on reconnect and the
//   server answers "duplicate" without storing it twice.
// - Offline edits stay in this tab's Y.Doc; on reconnect we first receive what we missed, detect
//   same-paragraph conflicts, then send our pending changes. If access was removed meanwhile the
//   server refuses them and we keep showing the unsaved text instead of pretending it was saved.
import * as Y from "yjs";
import { Awareness, applyAwarenessUpdate, encodeAwarenessUpdate, removeAwarenessStates } from "y-protocols/awareness";
import { WS_URL, uuid } from "./api";
import { detectConflicts, type ConflictItem } from "./conflicts";

export type ConnState = "connecting" | "online" | "offline" | "revoked" | "error";
export type SaveState = "saved" | "saving" | "unsaved_offline" | "not_saved";
export type PresenceUser = { id: string; name: string; color: string; can_edit: boolean; connections: number };

type Listener = () => void;

function toB64(u: Uint8Array): string {
  let s = "";
  for (let i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
  return btoa(s);
}
function fromB64(s: string): Uint8Array {
  const bin = atob(s);
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}

export type ProviderEvents = {
  onConflict?: (c: unknown) => void;
  onHead?: (headRevisionId: string) => void;
  onComments?: () => void;
  onReload?: (reason: string) => void;
  onRemoteUpdate?: () => void;
  onSaved?: () => void;
};

export class LexProvider {
  doc: Y.Doc;
  awareness: Awareness;
  branchId: string;
  token: string;
  conn: ConnState = "connecting";
  canEdit = false;
  synced = false;
  presence: PresenceUser[] = [];
  lastError = "";
  lastSavedAt: number | null = null;
  pending = new Map<string, Uint8Array>();
  rejected: { id: string; reason: string }[] = [];
  /** test tool: simulate the network dropping the next "Saved" reply */
  dropNextAck = false;
  events: ProviderEvents;
  getBlockTexts: () => Record<string, string> = () => ({});

  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private buffer: Uint8Array[] = [];
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private manualOffline = false;
  private retryDelay = 500;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private baseTexts: Record<string, string> | null = null;
  private destroyed = false;

  constructor(branchId: string, token: string, doc: Y.Doc, events: ProviderEvents = {}) {
    this.branchId = branchId;
    this.token = token;
    this.doc = doc;
    this.events = events;
    this.awareness = new Awareness(doc);
    doc.on("update", this.onDocUpdate);
    this.awareness.on("update", this.onAwarenessUpdate);
    this.connect();
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }
  private emit() {
    this.listeners.forEach((l) => l());
  }

  get saveState(): SaveState {
    if (this.conn === "revoked" && (this.pending.size || this.buffer.length)) return "not_saved";
    if (this.pending.size === 0 && this.buffer.length === 0) return "saved";
    return this.conn === "online" ? "saving" : "unsaved_offline";
  }

  // ------------------------------------------------------------------ connection
  private connect() {
    if (this.destroyed || this.manualOffline || this.conn === "revoked") return;
    this.conn = "connecting";
    this.emit();
    const ws = new WebSocket(`${WS_URL}/ws/collab/${this.branchId}`);
    this.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ t: "auth", token: this.token }));
    ws.onmessage = (ev) => this.onMessage(JSON.parse(String(ev.data)));
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.synced = false;
      if (this.baseTexts === null) this.baseTexts = this.getBlockTexts();
      if (ev.code === 4403) {
        this.conn = "revoked";
      } else if (ev.code === 4401 || ev.code === 4404) {
        this.conn = "error";
      } else {
        this.conn = "offline";
        if (!this.manualOffline && !this.destroyed) {
          const delay = ev.code === 4409 ? 200 : this.retryDelay;
          this.retryDelay = Math.min(this.retryDelay * 2, 8000);
          this.reconnectTimer = setTimeout(() => this.connect(), delay);
        }
      }
      this.emit();
    };
  }

  private send(msg: object) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(msg));
  }

  private onMessage(msg: Record<string, any>) {
    switch (msg.t) {
      case "welcome":
        this.canEdit = !!msg.can_edit;
        this.send({ t: "sync", sv: toB64(Y.encodeStateVector(this.doc)) });
        break;
      case "sync": {
        // 1) conflict check BEFORE merging, against what the server already saved
        const serverTexts = (msg.blocks || {}) as Record<string, string>;
        if (this.baseTexts && this.pending.size + this.buffer.length > 0) {
          const items: ConflictItem[] = detectConflicts(this.baseTexts, this.getBlockTexts(), serverTexts);
          if (items.length) this.send({ t: "conflicts", items });
        }
        // 2) merge what we missed
        Y.applyUpdate(this.doc, fromB64(msg.update), this);
        this.synced = true;
        this.conn = "online";
        this.retryDelay = 500;
        this.baseTexts = null;
        // 3) re-send pending changes with their original ids (idempotent on the server)
        this.flushBuffer();
        this.pending.forEach((u, id) => this.send({ t: "update", id, update: toB64(u) }));
        const local = this.awareness.getLocalState();
        if (local) this.awareness.setLocalState(local);
        this.emit();
        break;
      }
      case "update":
        Y.applyUpdate(this.doc, fromB64(msg.update), this);
        this.events.onRemoteUpdate?.();
        break;
      case "ack":
        if (this.dropNextAck) {
          this.dropNextAck = false; // simulate a lost "Saved" reply: the change stays pending
          this.emit();
          break;
        }
        if (this.pending.delete(msg.id) && this.pending.size === 0) {
          this.lastSavedAt = Date.now();
          this.events.onSaved?.();
        }
        this.emit();
        break;
      case "nack":
        this.pending.delete(msg.id);
        this.rejected.push({ id: msg.id, reason: msg.message });
        this.lastError = msg.message;
        this.emit();
        break;
      case "awareness":
        applyAwarenessUpdate(this.awareness, fromB64(msg.update), this);
        break;
      case "awareness_remove":
        removeAwarenessStates(this.awareness, msg.clients, this);
        break;
      case "presence":
        this.presence = msg.users;
        this.emit();
        break;
      case "conflict":
        this.events.onConflict?.(msg.conflict);
        break;
      case "conflict_resolved":
        this.events.onConflict?.(msg.conflict);
        break;
      case "head":
        this.events.onHead?.(msg.head_revision_id);
        break;
      case "comments":
        this.events.onComments?.();
        break;
      case "reload":
      case "role_changed":
        this.events.onReload?.(msg.reason || "Your role changed");
        break;
      case "error":
        this.lastError = msg.message || "Error";
        if (msg.code === "revoked") this.conn = "revoked";
        this.emit();
        break;
    }
  }

  // ------------------------------------------------------------------ local changes
  private onDocUpdate = (update: Uint8Array, origin: unknown) => {
    if (origin === this) return; // came from the server
    this.buffer.push(update);
    if (!this.flushTimer) this.flushTimer = setTimeout(() => this.flushBuffer(), 120);
    this.emit();
  };

  private flushBuffer() {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    if (!this.buffer.length) return;
    const merged = Y.mergeUpdates(this.buffer);
    this.buffer = [];
    const id = uuid();
    this.pending.set(id, merged);
    if (this.conn === "online") this.send({ t: "update", id, update: toB64(merged) });
    this.emit();
  }

  private onAwarenessUpdate = ({ added, updated, removed }: { added: number[]; updated: number[]; removed: number[] }, origin: unknown) => {
    if (origin === this) return;
    const changed = added.concat(updated, removed);
    this.send({ t: "awareness", client: this.doc.clientID, update: toB64(encodeAwarenessUpdate(this.awareness, changed)) });
  };

  // ------------------------------------------------------------------ controls
  /** Test/demo tool: simulate losing the network (the tab keeps working offline). */
  setOffline(offline: boolean) {
    this.manualOffline = offline;
    if (offline) {
      if (this.baseTexts === null) this.baseTexts = this.getBlockTexts();
      if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
      const ws = this.ws;
      this.ws = null;
      this.synced = false;
      this.conn = "offline";
      ws?.close();
      this.emit();
    } else if (this.conn !== "revoked") {
      this.connect();
    }
  }

  get isManualOffline() {
    return this.manualOffline;
  }

  /** Re-send everything still pending (same ids) — e.g. after a lost "Saved" reply. */
  resendPending() {
    this.flushBuffer();
    this.pending.forEach((u, id) => this.send({ t: "update", id, update: toB64(u) }));
  }

  destroy() {
    this.destroyed = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.doc.off("update", this.onDocUpdate);
    this.awareness.off("update", this.onAwarenessUpdate);
    removeAwarenessStates(this.awareness, [this.doc.clientID], "destroy");
    this.ws?.close();
    this.ws = null;
  }
}
