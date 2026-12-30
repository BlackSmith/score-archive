import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { apiUrl } from "./tablet";

export type BackgroundJob = {
  id: string; document_id: string; title: string; kind: "reprocess" | "musicxml";
  status: "queued" | "running" | "succeeded" | "failed"; error: string;
  queue_position: number | null;
};

export function newRequestId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
  const hex = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function JobNotifications({ server, enabled, onChanged }: {
  server: string; enabled: boolean; onChanged: () => void;
}) {
  const [jobs, setJobs] = useState<BackgroundJob[]>([]);
  const [jobServer, setJobServer] = useState(server);
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [connected, setConnected] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [portal, setPortal] = useState<Element>(document.fullscreenElement || document.body);
  const changed = useRef(onChanged);
  const currentServer = useRef(server);
  currentServer.current = server;
  changed.current = onChanged;
  const storageKey = `score-archive-dismissed-jobs:${server}`;
  useEffect(() => {
    const fullscreen = () => setPortal(document.fullscreenElement || document.body);
    document.addEventListener("fullscreenchange", fullscreen);
    return () => document.removeEventListener("fullscreenchange", fullscreen);
  }, []);

  useEffect(() => {
    setJobs([]); setJobServer(server); setConnected(false);
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
      setDismissed(Array.isArray(saved) ? saved.filter(id => typeof id === "string") : []);
    }
    catch { setDismissed([]); }
    if (!enabled || !server) return;
    let active = true;
    let socket: WebSocket | undefined;
    let reconnect: number | undefined;
    let retry = 1000;
    let pending: AbortController | undefined;
    const known = new Map<string, BackgroundJob>();
    const rank = (job: BackgroundJob) => job.status === "queued" ? 0 : job.status === "running" ? 1 : 2;
    const http = new URL(apiUrl("/api/jobs"), window.location.href).href;
    const websocket = new URL(`${http}/ws`);
    websocket.protocol = websocket.protocol === "https:" ? "wss:" : "ws:";
    const accept = (snapshot: BackgroundJob[]) => {
      if (!active || currentServer.current !== server || !Array.isArray(snapshot)) return;
      let completed = false;
      const merged = snapshot.map(incoming => {
        const previous = known.get(incoming.id);
        const job = previous && rank(previous) > rank(incoming) ? previous : incoming;
        if (previous?.status !== job.status && ["succeeded", "failed"].includes(job.status)) completed = true;
        known.set(job.id, job);
        return job;
      });
      setJobs(merged);
      if (completed) { setCollapsed(false); changed.current(); }
    };
    const refresh = async () => {
      if (!active || pending) return;
      const abort = new AbortController();
      pending = abort;
      const timeout = window.setTimeout(() => abort.abort(), 8000);
      try {
        const response = await fetch(http, { signal: abort.signal, redirect: "error", cache: "no-store" });
        if (response.ok) accept((await response.json()).jobs);
      } catch { /* Reconnection and periodic short requests recover missed updates. */ }
      finally { window.clearTimeout(timeout); pending = undefined; }
    };
    const connect = () => {
      if (!active) return;
      try {
        socket = new WebSocket(websocket);
        socket.onopen = () => { if (active) { setConnected(true); retry = 1000; void refresh(); } };
        socket.onmessage = event => {
          if (!active) return;
          try {
            const message = JSON.parse(event.data);
            if (message.type === "jobs") accept(message.jobs);
          } catch { /* Ignore malformed frames; the HTTP snapshot remains available. */ }
        };
        socket.onerror = () => socket?.close();
        socket.onclose = () => {
          if (!active) return;
          setConnected(false); reconnect = window.setTimeout(connect, retry);
          retry = Math.min(15_000, retry * 2);
        };
      } catch {
        setConnected(false); reconnect = window.setTimeout(connect, retry);
        retry = Math.min(15_000, retry * 2);
      }
    };
    const queued = (event: Event) => {
      const detail = (event as CustomEvent<{ server: string; job: BackgroundJob }>).detail;
      if (!active || detail.server !== server) return;
      setJobs(current => {
        const previous = current.find(job => job.id === detail.job.id);
        if (previous && rank(previous) > rank(detail.job)) return current;
        return [detail.job, ...current.filter(job => job.id !== detail.job.id)];
      });
      void refresh();
    };
    window.addEventListener("archive-job-queued", queued);
    void refresh(); connect();
    const fallback = window.setInterval(() => { void refresh(); }, 10_000);
    return () => {
      active = false; pending?.abort(); socket?.close();
      window.clearTimeout(reconnect); window.clearInterval(fallback);
      window.removeEventListener("archive-job-queued", queued);
    };
  }, [server, enabled, storageKey]);

  const visible = jobs.filter(job => !dismissed.includes(job.id) || ["queued", "running"].includes(job.status));
  if (!enabled || jobServer !== server || !visible.length) return null;
  const dismiss = (ids: string[]) => {
    const next = [...new Set([...dismissed, ...ids])].slice(-1000);
    setDismissed(next);
    try { localStorage.setItem(storageKey, JSON.stringify(next)); }
    catch { /* Dismissal still works for the current page. */ }
  };
  return createPortal(<section className="job-notifications" aria-label="Server processing queue">
    <header><strong>Server tasks</strong><small>{connected ? "Live updates" : "Reconnecting · checking status"}</small>
      <button type="button" aria-expanded={!collapsed} onClick={() => setCollapsed(value => !value)}>
        {collapsed ? "Show tasks" : "Hide details"}</button>
      {visible.some(job => ["succeeded", "failed"].includes(job.status)) && <button type="button"
        onClick={() => dismiss(visible.filter(job => ["succeeded", "failed"].includes(job.status)).map(job => job.id))}>Dismiss finished</button>}
    </header>
    <div className="job-list" hidden={collapsed} aria-live="polite" aria-relevant="additions text">
      {visible.map(job => <div key={job.id} className={`job-notice job-${job.status}`}>
        <strong>{job.kind === "reprocess" ? "Photo reprocessing" : "MusicXML conversion"} — {job.title}</strong>
        <span>{job.status === "queued" ? `Waiting · position ${job.queue_position ?? "pending"}` :
          job.status === "running" ? "Processing…" :
          job.status === "succeeded" ? "Completed. The server library has been refreshed." : `Failed: ${job.error}`}</span>
      </div>)}
    </div>
  </section>, portal);
}
