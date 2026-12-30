import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { ComposerInput, parseTags, TagChip, TagsInput, uniqueValues } from "./MetadataInputs";
import { ImportForm } from "./ImportForm";
import { Icon } from "./Icon";
import { DeleteConfirmation } from "./DeleteConfirmation";
import { ReprocessConfirmation } from "./ReprocessConfirmation";
import { MusicXMLConfirmation } from "./MusicXMLConfirmation";
import { MusicXMLView } from "./MusicXMLView";
import { BackgroundJob, JobNotifications, newRequestId } from "./JobNotifications";
import { apiFetch, apiUrl, isTablet, setTabletServer, tabletAction, TabletState } from "./tablet";
import "./style.css";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

type Source = { id: string; filename: string; media_type: string; pages: number; size: number };
type Score = {
  id: string; title: string; composer: string; instrument: string;
  tags: string; notes: string; pages: number; size: number; files: Source[];
  prepared_pages: { id: string; source_file_id: string; source_page: number; side: string }[];
  musicxml_scores?: { id: string; filename: string; position: number }[];
  omr_available?: boolean;
  local_available?: boolean; remote_available?: boolean;
};
type WakeLock = { release: () => Promise<void>; addEventListener: (name: string, fn: () => void) => void };
const wakeAPI = navigator as Navigator & { wakeLock?: { request: (kind: "screen") => Promise<WakeLock> } };

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${response.status}).`);
  }
  return response.json();
}

function Viewer({ score, onClose }: { score: Score; onClose: () => void }) {
  const sourceUrl = (kind: "files" | "prepared-pages" | "musicxml", id: string) =>
    isTablet && score.local_available ? `/tablet/${kind}/${id}` : apiUrl(`/api/${kind}/${id}`);
  const [requestedVersion, setVersion] = useState(score.prepared_pages?.length ? "prepared" : "original");
  const version = requestedVersion === "musicxml" && !score.musicxml_scores?.length
    ? score.prepared_pages?.length ? "prepared" : "original"
    : requestedVersion === "prepared" && !score.prepared_pages?.length ? "original" : requestedVersion;
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [awake, setAwake] = useState(false);
  const [notice, setNotice] = useState("");
  const [size, setSize] = useState({ width: window.innerWidth, height: window.innerHeight });
  const [playing, setPlaying] = useState(false);
  const canvas = useRef<HTMLCanvasElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const pdfTasks = useRef(new Map<string, pdfjs.PDFDocumentLoadingTask>());
  const lastPreparedPage = useRef(0);
  const resources = useRef({ prepared: score.prepared_pages?.[0]?.id, musicxml: score.musicxml_scores?.[0]?.id });
  useEffect(() => {
    const current = { prepared: score.prepared_pages?.[0]?.id, musicxml: score.musicxml_scores?.[0]?.id };
    if ((version === "prepared" && resources.current.prepared !== current.prepared)
        || (version === "musicxml" && resources.current.musicxml !== current.musicxml)) setPage(0);
    resources.current = current;
    setVersion(version);
  }, [score.prepared_pages?.[0]?.id, score.musicxml_scores?.[0]?.id, version]);
  const originals = score.files.flatMap(file =>
    Array.from({ length: file.pages }, (_, index) => ({
      file, number: index + 1, url: sourceUrl("files", file.id), sourceFile: file.id, sourcePage: index,
    }))
  );
  const prepared = (score.prepared_pages || []).map(sheet => ({
    file: { id: sheet.id, media_type: "image/png", filename: "", pages: 1, size: 0 },
    number: 1, url: sourceUrl("prepared-pages", sheet.id),
    sourceFile: sheet.source_file_id, sourcePage: sheet.source_page,
  }));
  const musicxml = (score.musicxml_scores || []).map(sheet => ({
    file: { id: sheet.id, media_type: "application/vnd.recordare.musicxml+xml", filename: sheet.filename, pages: 1, size: 0 },
    number: 1, url: sourceUrl("musicxml", sheet.id), sourceFile: "", sourcePage: 0,
  }));
  const pages = version === "musicxml" ? musicxml : version === "prepared" ? prepared : originals;
  const current = pages[Math.min(page, pages.length - 1)];
  const move = (delta: number) => setPage(p => Math.max(0, Math.min(pages.length - 1, p + delta)));
  useEffect(() => {
    const ended = () => {
      setPlaying(false);
      if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
    };
    window.addEventListener("tablet-reading-ended", ended);
    return () => {
      window.removeEventListener("tablet-reading-ended", ended);
      if (isTablet) tabletAction("endReading");
    };
  }, []);

  useEffect(() => () => {
    pdfTasks.current.forEach(task => { void task.destroy(); });
    pdfTasks.current.clear();
  }, []);

  useEffect(() => {
    const resize = () => setSize({ width: window.innerWidth, height: window.innerHeight });
    const key = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLElement && event.target.closest("select,input,textarea,button,a")) return;
      if (version === "musicxml" && ["ArrowDown", "ArrowUp", " "].includes(event.key)) return;
      if (["ArrowRight", "ArrowDown", " "].includes(event.key)) { event.preventDefault(); move(1); }
      if (["ArrowLeft", "ArrowUp"].includes(event.key)) { event.preventDefault(); move(-1); }
      if (event.key === "Escape") setPlaying(false);
    };
    window.addEventListener("resize", resize);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("resize", resize); window.removeEventListener("keydown", key); };
  }, [pages.length, version]);

  useEffect(() => {
    let active = true;
    let lock: WakeLock | undefined;
    const acquire = async () => {
      if (!playing || document.visibilityState !== "visible") return;
      if (!wakeAPI.wakeLock) { setNotice("Keep your screen awake manually: wake lock requires a supported browser and HTTPS."); return; }
      try {
        const acquired = await wakeAPI.wakeLock.request("screen");
        if (!active) { await acquired.release(); return; }
        lock = acquired;
        setAwake(true);
        acquired.addEventListener("release", () => { if (active) setAwake(false); });
      } catch { if (active) setNotice("Screen wake lock unavailable. Check your auto-lock settings."); }
    };
    void acquire();
    document.addEventListener("visibilitychange", acquire);
    return () => { active = false; document.removeEventListener("visibilitychange", acquire); void lock?.release(); setAwake(false); };
  }, [playing]);

  useEffect(() => {
    let cancelled = false;
    let rendering: pdfjs.RenderTask | undefined;
    let task: pdfjs.PDFDocumentLoadingTask | undefined;
    if (version === "musicxml") { setLoading(false); setError(""); return; }
    if (current.file.media_type === "application/pdf") {
      task = pdfTasks.current.get(current.file.id);
      if (!task) {
        task = pdfjs.getDocument({ url: current.url });
        pdfTasks.current.set(current.file.id, task);
      }
    }
    setLoading(true); setError("");
    const render = async () => {
      try {
        const target = canvas.current!;
        const context = target.getContext("2d")!;
        let width: number, height: number;
        const availableHeight = Math.max(100, size.height - (playing ? 58 : 130));
        if (task) {
          const pdf = await task.promise;
          const sheet = await pdf.getPage(current.number);
          if (cancelled) return;
          const viewport = sheet.getViewport({ scale: 1 });
          const scale = Math.min((size.width - 24) / viewport.width, availableHeight / viewport.height);
          width = viewport.width * scale; height = viewport.height * scale;
          const ratio = Math.min(window.devicePixelRatio || 1, 2);
          target.width = Math.floor(width * ratio); target.height = Math.floor(height * ratio);
          target.style.width = `${width}px`; target.style.height = `${height}px`;
          rendering = sheet.render({ canvas: target, canvasContext: context, viewport: sheet.getViewport({ scale: scale * ratio }) });
          await rendering.promise;
          if (current.number < pdf.numPages) void pdf.getPage(current.number + 1).catch(() => {});
        } else {
          const image = new Image();
          image.src = current.url;
          await image.decode();
          if (cancelled) return;
          const scale = Math.min((size.width - 24) / image.width, availableHeight / image.height);
          width = image.width * scale; height = image.height * scale;
          const ratio = Math.min(window.devicePixelRatio || 1, 2);
          target.width = Math.floor(width * ratio); target.height = Math.floor(height * ratio);
          target.style.width = `${width}px`; target.style.height = `${height}px`;
          context.drawImage(image, 0, 0, target.width, target.height);
          const next = pages[page + 1];
          if (next && next.file.media_type !== "application/pdf") {
            const preload = new Image();
            preload.src = next.url;
          }
        }
        if (!cancelled) setLoading(false);
      } catch { if (!cancelled) { setError("This page could not be displayed. Try opening the original."); setLoading(false); } }
    };
    void render();
    return () => { cancelled = true; rendering?.cancel(); };
  }, [page, size, playing, current.url, current.number, version]);

  async function startPlaying() {
    setPlaying(true); setNotice("");
    if (isTablet) tabletAction("reading", score.id);
    try {
      if (!document.fullscreenElement && root.current?.requestFullscreen) await root.current.requestFullscreen();
      else if (!document.fullscreenElement) setNotice("Fullscreen is unavailable in this browser.");
    } catch { setNotice("Fullscreen was not allowed. The reading view is still active."); }
  }
  async function close() {
    if (isTablet) tabletAction("endReading");
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
    onClose();
  }
  return <div ref={root} className={`viewer ${playing ? "playing" : ""}`}>
    <header className="viewer-bar">
      <button onClick={() => void close()}>← Library</button>
      <span className="viewer-title">{score.title}</span>
      {isTablet && <span className="awake" role="status">{score.local_available ? "Downloaded" : "Online only"}</span>}
      {(prepared.length > 0 || musicxml.length > 0) && <select aria-label="Score version" value={version} onChange={event => {
        const next = event.target.value === "musicxml" ? musicxml : event.target.value === "prepared" ? prepared : originals;
        let index = next.findIndex(sheet => sheet.sourceFile === current.sourceFile && sheet.sourcePage === current.sourcePage);
        if (version === "prepared") lastPreparedPage.current = page;
        else if (event.target.value === "prepared") {
          const previous = prepared[lastPreparedPage.current];
          if (previous?.sourceFile === current.sourceFile && previous.sourcePage === current.sourcePage) index = lastPreparedPage.current;
        }
        setVersion(event.target.value); setPage(Math.max(0, Math.min(next.length - 1, index)));
      }}><option value="original">Original</option>{prepared.length > 0 && <option value="prepared">Prepared</option>}
        {musicxml.length > 0 && <option value="musicxml">MusicXML</option>}</select>}
      <span className="page-count">{page + 1} / {pages.length}{version === "musicxml" ? " scores" : ""}</span>
      {version === "musicxml" && !isTablet && <a className="musicxml-download" href={current.url} download={current.file.filename}>Download MusicXML</a>}
      {awake && <span className="awake">Screen awake</span>}
      {!playing ? <button className="accent" onClick={() => void startPlaying()}>Start playing ↗</button>
        : <button onClick={() => { setPlaying(false); if (isTablet) tabletAction("endReading"); if (document.fullscreenElement) void document.exitFullscreen(); }}>End playing</button>}
    </header>
    {notice && <div className="viewer-notice" role="status">{notice}</div>}
    <div className={`sheet ${version === "musicxml" ? "sheet-musicxml" : ""}`}>
      {loading && <span className="loading" role="status">Loading page…</span>}
      {version === "musicxml" ? <MusicXMLView url={current.url} title={score.title} /> : error ? <div className="reader-error" role="alert">{error} <button onClick={() => void close()}>Return to library</button> <a href={sourceUrl("files", current.sourceFile)} target="_blank" rel="noreferrer">Open original</a></div>
        : <canvas ref={canvas} aria-label={`Page ${page + 1} of ${score.title}`} />}
      {version !== "musicxml" && <><button className="turn previous" aria-label="Previous page" disabled={page === 0} onClick={() => move(-1)} />
      <button className="turn next" aria-label="Next page" disabled={page === pages.length - 1} onClick={() => move(1)} /></>}
    </div>
    {!playing && <footer className="viewer-footer">
      <button disabled={page === 0} onClick={() => move(-1)}>← Previous</button>
      <span>{version === "musicxml" ? "Scroll to read; Previous / Next select exported scores" : "Tap the left or right side to turn pages"}</span>
      <button disabled={page === pages.length - 1} onClick={() => move(1)}>Next →</button>
    </footer>}
  </div>;
}

function App() {
  const [scores, setScores] = useState<Score[]>([]);
  const [tablet, setTablet] = useState<TabletState<Score>>({ server: "", online: false, documents: [], pendingPhotos: 0 });
  const [availability, setAvailability] = useState("all");
  const [menuOpen, setMenuOpen] = useState(false);
  const offline = isTablet && !tablet.online;
  const [search, setSearch] = useState("");
  const [instrument, setInstrument] = useState("");
  const [libraryView, setLibraryView] = useState<"cards" | "table">(() => {
    try { return localStorage.getItem("score-archive-library-view") === "table" ? "table" : "cards"; }
    catch { return "cards"; }
  });
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [selected, setSelected] = useState<Score | null>(null);
  const [viewing, setViewing] = useState<Score | null>(null);
  const [saving, setSaving] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<{ score: Score; server: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [pendingReprocess, setPendingReprocess] = useState<{ score: Score; server: string; requestId: string } | null>(null);
  const [reprocessing, setReprocessing] = useState(false);
  const [reprocessError, setReprocessError] = useState("");
  const [pendingMusicXML, setPendingMusicXML] = useState<{ score: Score; server: string; requestId: string } | null>(null);
  const [converting, setConverting] = useState(false);
  const [conversionError, setConversionError] = useState("");
  const tabletServer = useRef("");
  const refresh = async () => {
    if (isTablet) { tabletAction("refresh"); return; }
    try {
      const current = await request<Score[]>("/api/documents");
      setScores(current);
      setViewing(previous => previous ? current.find(score => score.id === previous.id) || null : null);
    }
    catch (e) { setError((e as Error).message); }
    finally { setLoading(false); }
  };
  useEffect(() => {
    if (!isTablet) { void refresh(); return; }
    const receive = (event: Event) => {
      const state = (event as CustomEvent<TabletState<Score>>).detail;
      if (tabletServer.current && tabletServer.current !== state.server) {
        setSelected(null); setShowUpload(false); setViewing(null);
      }
      setTabletServer(state.server);
      tabletServer.current = state.server;
      setTablet(state);
      setScores(state.documents);
      setViewing(previous => previous ? state.documents.find(score => score.id === previous.id) || null : null);
      setError(state.error || "");
      setLoading(false);
      if (!state.online) { setShowUpload(false); setSelected(null); setAvailability(value => value === "server" ? "all" : value); }
      setPendingDelete(current => !state.online || current?.server !== state.server ? null : current);
      setPendingReprocess(current => !state.online || current?.server !== state.server ? null : current);
      setPendingMusicXML(current => !state.online || current?.server !== state.server ? null : current);
    };
    window.addEventListener("tablet-state", receive);
    tabletAction("refresh");
    const timer = window.setInterval(() => tabletAction("refresh"), 15_000);
    return () => { window.removeEventListener("tablet-state", receive); window.clearInterval(timer); };
  }, []);
  useEffect(() => {
    try { localStorage.setItem("score-archive-library-view", libraryView); }
    catch { /* The view still works when browser storage is unavailable. */ }
  }, [libraryView]);
  const filtered = scores.filter(s =>
    `${s.title} ${s.composer} ${s.instrument} ${s.tags}`.toLowerCase().includes(search.toLowerCase())
    && (!instrument || s.instrument === instrument)
    && (!isTablet || (s.local_available || tablet.online && s.remote_available))
    && (!isTablet || availability === "all" || (availability === "downloaded" ? s.local_available : !s.local_available && s.remote_available)));
  const composers = uniqueValues(scores.map(score => score.composer)).sort((a, b) => a.localeCompare(b));
  const tagSuggestions = uniqueValues(scores.flatMap(score => parseTags(score.tags))).sort((a, b) => a.localeCompare(b));
  async function upload(data: FormData) {
    if (offline) return;
    setUploading(true); setError("");
    try {
      await request("/api/documents", { method: "POST", body: data });
      setShowUpload(false); await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setUploading(false); }
  }
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (offline || reprocessing || deleting || converting) return;
    setSaving(true); setError("");
    const data = Object.fromEntries(new FormData(event.currentTarget));
    try {
      await request(`/api/documents/${selected!.id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      });
      setSelected(null); await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }
  async function deleteScore() {
    if (!pendingDelete || deleting || reprocessing || converting || offline || saving) return;
    const { score, server } = pendingDelete;
    if (isTablet && (tabletServer.current !== server || !score.remote_available)) return;
    setDeleting(true); setDeleteError("");
    try {
      const response = await apiFetch(`/api/documents/${encodeURIComponent(score.id)}`, { method: "DELETE" });
      if (!response.ok && response.status !== 404) {
        const body = await response.json().catch(() => null);
        throw new Error(typeof body?.detail === "string" ? body.detail : `Deletion failed (${response.status}).`);
      }
      if (isTablet && tabletServer.current !== server) return;
      setSelected(null); setPendingDelete(null);
      if (isTablet) await refresh();
      else setScores(current => current.filter(item => item.id !== score.id));
    } catch (e) {
      if (!isTablet || tabletServer.current === server) setDeleteError((e as Error).message);
    } finally { setDeleting(false); }
  }
  async function reprocessScore() {
    if (!pendingReprocess || reprocessing || deleting || converting || saving || offline) return;
    const { score, server, requestId } = pendingReprocess;
    if (isTablet && (tabletServer.current !== server || !score.remote_available)) return;
    setReprocessing(true); setReprocessError("");
    try {
      const job = await request<BackgroundJob>(`/api/documents/${encodeURIComponent(score.id)}/jobs`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "reprocess", request_id: requestId, expected_pages: score.prepared_pages?.map(page => page.id) || [] }),
      });
      if (isTablet && tabletServer.current !== server) return;
      window.dispatchEvent(new CustomEvent("archive-job-queued", { detail: { job, server: isTablet ? server : window.location.origin } }));
      setSelected(null); setPendingReprocess(null);
    } catch (e) {
      if (!isTablet || tabletServer.current === server) setReprocessError((e as Error).message);
    } finally { setReprocessing(false); }
  }
  async function convertMusicXML() {
    if (!pendingMusicXML || converting || deleting || reprocessing || saving || offline) return;
    const { score, server, requestId } = pendingMusicXML;
    if (isTablet && (tabletServer.current !== server || !score.remote_available)) return;
    setConverting(true); setConversionError("");
    try {
      const job = await request<BackgroundJob>(`/api/documents/${encodeURIComponent(score.id)}/jobs`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "musicxml", request_id: requestId, expected_pages: score.prepared_pages?.map(page => page.id) || [] }),
      });
      if (isTablet && tabletServer.current !== server) return;
      window.dispatchEvent(new CustomEvent("archive-job-queued", { detail: { job, server: isTablet ? server : window.location.origin } }));
      setSelected(null); setPendingMusicXML(null);
    } catch (e) {
      if (!isTablet || tabletServer.current === server) setConversionError((e as Error).message);
    } finally { setConverting(false); }
  }
  const status = (score: Score) => isTablet && <span className={`download-status ${score.local_available ? "downloaded" : ""}`}><span aria-hidden="true">{score.local_available ? "↓" : "☁"}</span> {score.local_available ? "Downloaded" : "Online only"}</span>;
  const localActions = (score: Score) => isTablet && <div className="local-actions" aria-label={`Local storage for ${score.title}`}>
    {score.local_available
      ? <button className="icon-button" disabled={tablet.busy} onClick={() => tabletAction("remove", score.id)}
          title="Remove local copy" aria-label={`Remove local copy of ${score.title}`}><Icon name="trash" /></button>
      : <button className="icon-button" disabled={!tablet.online || !score.remote_available || tablet.busy}
          onClick={() => tabletAction("download", score.id)} title={tablet.busy ? "Downloading…" : "Download for offline reading"}
          aria-label={`Download ${score.title}`}><Icon name="download" /></button>}
  </div>;
  return <>
    <JobNotifications server={isTablet ? tablet.server : window.location.origin} enabled={!offline}
      onChanged={() => { void refresh(); }} />
    {viewing ? <Viewer score={viewing} onClose={() => { setViewing(null); void refresh(); }} /> : <div className={`app ${isTablet ? "tablet-app" : ""}`}>
    <aside className="sidebar">
      <a className="brand" href="/">
        <svg className="brand-mark" viewBox="0 0 40 72" fill="none" stroke="currentColor"
          strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
          <path d="M22 51C8 55 4 41 12 32L25 17C34 4 20 1 19 14C18 27 26 44 26 58C26 70 13 71 13 62C13 57 19 57 19 61M13 44C8 32 30 29 32 41C34 54 13 58 9 44" />
        </svg>
        <span>Score Archive<small>YOUR PERSONAL MUSIC LIBRARY</small></span>
      </a>
      {isTablet && <button className="tablet-menu-toggle" aria-expanded={menuOpen} aria-controls="tablet-navigation" onClick={() => setMenuOpen(open => !open)}>☰ Menu</button>}
      <div className="nav-label">WORKSPACE</div>
      <div className="nav-active">▤ <span>All scores</span><b>{scores.length}</b></div>
      {isTablet && <nav id="tablet-navigation" className={`tablet-navigation ${menuOpen ? "is-open" : ""}`} aria-label="Tablet">
        <button onClick={() => tabletAction("photos")}><Icon name="camera" />Photograph scores</button>
      </nav>}
      <div className="sidebar-note">A place for your music.<br />Ready for your next rehearsal.</div>
      <div className="sidebar-bottom">
        {isTablet && <button className="settings-link" onClick={() => tabletAction("settings")}><Icon name="settings" />Settings</button>}
        {isTablet && <div className="upload-status" role="status" aria-label={`${tablet.pendingPhotos} photos ready to upload`}>
          <Icon name="upload" /><span>Upload queue</span><b>{tablet.pendingPhotos}</b>
        </div>}
        <div className="local-badge" role="status"><i /> {isTablet ? tablet.online ? "Connected" : "Offline" : "Personal archive"} <small>{isTablet ? tablet.online ? "Server and downloaded scores" : "Downloaded on this device" : "Stored on your server"}</small></div>
      </div>
    </aside>
    <main>
      <div className="topline">LIBRARY <span> / </span> ALL SCORES</div>
      <header className="heading">
        <div><p className="eyebrow">YOUR COLLECTION, IN HARMONY</p><h1>All scores<span>.</span></h1>
          <p className="muted">Find your music. Pick up where inspiration begins.</p></div>
        {!offline && <button className="accent" onClick={() => { setError(""); setShowUpload(true); }}>＋ Add scores</button>}
      </header>
      {error && <div className="error" role="alert">{error}<button onClick={() => { setError(""); if (isTablet) tabletAction("refresh"); }} aria-label="Dismiss error">×</button></div>}
      <section className="toolbar">
        <label className="search"><span>⌕</span><input aria-label="Search scores" placeholder="Search title, composer, or tag…" value={search} onChange={e => setSearch(e.target.value)} /></label>
        <select aria-label="Filter by instrument" value={instrument} onChange={e => setInstrument(e.target.value)}>
          <option value="">All instruments</option>
          {[...new Set(scores.map(s => s.instrument).filter(Boolean))].sort().map(i => <option key={i}>{i}</option>)}
        </select>
        {isTablet && <select aria-label="Filter by availability" value={availability} onChange={event => setAvailability(event.target.value)}>
          <option value="all">All scores</option><option value="downloaded">Downloaded</option>
          {tablet.online && <option value="server">Server only</option>}
        </select>}
        <div className="view-switch" role="group" aria-label="Library view">
          <button aria-pressed={libraryView === "cards"} onClick={() => setLibraryView("cards")}>Cards</button>
          <button aria-pressed={libraryView === "table"} onClick={() => setLibraryView("table")}>Table</button>
        </div>
      </section>
      <div className="section-title"><span>{filtered.length} {filtered.length === 1 ? "score" : "scores"} in your library</span><span>NEWEST FIRST</span></div>
      {loading ? <div className="empty">Loading your library…</div> : filtered.length ? libraryView === "table" ?
        <div className="score-table-scroll" role="region" aria-label="Scores table" tabIndex={0}>
          <table className="score-table">
            <caption className="visually-hidden">Scores in your library, newest first</caption>
            <thead><tr>
              <th scope="col">Title</th><th scope="col">Composer</th><th scope="col">Instrument</th>
              <th scope="col">Tags</th><th scope="col">Pages</th>{isTablet && <th scope="col">Availability</th>}<th scope="col">Actions</th>
            </tr></thead>
            <tbody>{filtered.map(score => <tr key={score.id}>
              <th scope="row"><button className="score-table-title" onClick={() => setViewing(score)}>{score.title}</button></th>
              <td>{score.composer || "Composer not specified"}</td>
              <td>{score.instrument || "—"}</td>
              <td><div className="tags">{parseTags(score.tags).map(tag => <TagChip key={tag} tag={tag} />)}</div></td>
              <td className="score-table-pages">{score.prepared_pages?.length || score.pages}</td>
              {isTablet && <td>{status(score)}</td>}
              <td>{!offline && (!isTablet || score.remote_available) && <button aria-label={`Edit ${score.title}`} onClick={() => { setError(""); setSelected(score); }}>Edit</button>}{localActions(score)}</td>
            </tr>)}</tbody>
          </table>
        </div> : <div className="grid">
        {filtered.map((score, index) => <article className="score-card" key={score.id}>
          <button className={`cover cover-${index % 4}`} onClick={() => setViewing(score)} aria-label={`Open ${score.title}`}>
            <div className="staff"><span>𝄞</span><span>♪</span><span>♫</span><span>♩</span></div>
            <span className="file-type">{score.files[0]?.media_type === "application/pdf" ? "PDF" : "IMAGES"}</span>
            <span className="cover-open">Open score ↗</span>
          </button>
          <div className="card-content"><div className="card-title"><h2><button title={score.title} onClick={() => setViewing(score)}>{score.title}</button></h2>
            {!offline && (!isTablet || score.remote_available) && <button className="edit" aria-label={`Edit ${score.title}`} onClick={() => { setError(""); setSelected(score); }}>···</button>}</div>
            {status(score)}
            <p className="composer">{score.composer || "Composer not specified"}</p>
            <div className="tags">{score.instrument && <span>{score.instrument}</span>}{parseTags(score.tags).map(tag => <TagChip key={tag} tag={tag} />)}</div>
            <div className="card-footer"><span>{score.prepared_pages?.length || score.pages} {(score.prepared_pages?.length || score.pages) === 1 ? "page" : "pages"}</span><span>{(score.size / 1024 / 1024).toFixed(1)} MB</span>{localActions(score)}</div>
          </div>
        </article>)}
      </div> : <div className="empty"><div className="empty-symbol">𝄞</div><h2>{scores.length ? "No matching scores" : offline ? "No downloaded scores" : "Your next rehearsal starts here"}</h2><p>{scores.length ? "Try another search, instrument, or availability filter." : offline ? "Connect to your server in Settings, then download scores to read offline." : "Add a PDF or a set of scanned pages to start your library."}</p>{!offline && !scores.length && <button className="accent" onClick={() => setShowUpload(true)}>＋ Add your first score</button>}</div>}
      <footer className="library-footer">Made for the music you love.</footer>
    </main>
    {!offline && showUpload && <div className="modal-backdrop"><section className="modal import-modal" role="dialog" aria-modal="true" aria-labelledby="upload-title">
      <header><h2 id="upload-title">Add scores</h2><button disabled={uploading} onClick={() => setShowUpload(false)} aria-label="Close upload">×</button></header>
      <p className="muted">Keep your originals. Organize the music your way.</p>
      <ImportForm composers={composers} tags={tagSuggestions} onUpload={upload} uploading={uploading} error={error} />
    </section></div>}
    {!offline && selected && <div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="edit-title">
      <header><h2 id="edit-title">Score details</h2><button disabled={saving || deleting || reprocessing || converting} onClick={() => setSelected(null)} aria-label="Close details">×</button></header>
      <form onSubmit={save}>
        <label>Title<input name="title" defaultValue={selected.title} required maxLength={300} /></label>
        <ComposerInput suggestions={composers} initialValue={selected.composer} />
        <label>Instrument<input name="instrument" defaultValue={selected.instrument} maxLength={300} /></label>
        <TagsInput suggestions={tagSuggestions} initialValue={selected.tags} />
        <label>Notes<textarea name="notes" defaultValue={selected.notes} maxLength={10000} /></label>
        <div className="originals">{selected.files.map(file => <a key={file.id} href={apiUrl(`/api/files/${file.id}`)} target="_blank" rel="noreferrer">{file.filename} ↗</a>)}</div>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="accent wide" disabled={saving || deleting || reprocessing || converting}>{saving ? "Saving…" : "Save changes"}</button>
      </form>
      {selected.files.length > 0 && selected.files.every(file => file.media_type !== "application/pdf") && <button className="wide server-delete"
        type="button" disabled={saving || deleting || reprocessing || converting} onClick={() => {
          setReprocessError(""); setPendingReprocess({ score: selected, server: isTablet ? tablet.server : "", requestId: newRequestId() });
        }}>Reprocess photographs…</button>}
      {(selected.prepared_pages?.length || 0) > 0 && <>
        <button className="wide server-delete" type="button"
          disabled={saving || deleting || reprocessing || converting || !selected.omr_available}
          onClick={() => { setConversionError(""); setPendingMusicXML({ score: selected, server: isTablet ? tablet.server : "", requestId: newRequestId() }); }}>
          Convert to MusicXML…
        </button>
        {!selected.omr_available && <p className="hint">MusicXML conversion requires Audiveris to be configured on the server.</p>}
      </>}
      <button className="danger wide server-delete" type="button" disabled={saving || deleting || reprocessing || converting}
        onClick={() => { setDeleteError(""); setPendingDelete({ score: selected, server: isTablet ? tablet.server : "" }); }}>
        Delete from server…
      </button>
    </section></div>}
    {pendingDelete && <DeleteConfirmation title={pendingDelete.score.title} busy={deleting} error={deleteError}
      onCancel={() => { if (!deleting) setPendingDelete(null); }} onConfirm={() => void deleteScore()} />}
    {pendingReprocess && <ReprocessConfirmation title={pendingReprocess.score.title} busy={reprocessing} error={reprocessError}
      onCancel={() => { if (!reprocessing) setPendingReprocess(null); }} onConfirm={() => void reprocessScore()} />}
    {pendingMusicXML && <MusicXMLConfirmation title={pendingMusicXML.score.title} busy={converting} error={conversionError}
      onCancel={() => { if (!converting) setPendingMusicXML(null); }} onConfirm={() => void convertMusicXML()} />}
  </div>}
  </>;
}

createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
