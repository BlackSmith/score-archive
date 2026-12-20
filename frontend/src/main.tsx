import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { ComposerInput, parseTags, TagChip, TagsInput, uniqueValues } from "./MetadataInputs";
import { ImportForm } from "./ImportForm";
import "./style.css";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

type Source = { id: string; filename: string; media_type: string; pages: number; size: number };
type Score = {
  id: string; title: string; composer: string; instrument: string;
  tags: string; notes: string; pages: number; size: number; files: Source[];
  prepared_pages: { id: string; source_file_id: string; source_page: number; side: string }[];
};
type WakeLock = { release: () => Promise<void>; addEventListener: (name: string, fn: () => void) => void };
const wakeAPI = navigator as Navigator & { wakeLock?: { request: (kind: "screen") => Promise<WakeLock> } };

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${response.status}).`);
  }
  return response.json();
}

function Viewer({ score, onClose }: { score: Score; onClose: () => void }) {
  const [version, setVersion] = useState(score.prepared_pages?.length ? "prepared" : "original");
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
  const originals = score.files.flatMap(file =>
    Array.from({ length: file.pages }, (_, index) => ({
      file, number: index + 1, url: `/api/files/${file.id}`, sourceFile: file.id, sourcePage: index,
    }))
  );
  const prepared = (score.prepared_pages || []).map(sheet => ({
    file: { id: sheet.id, media_type: "image/png", filename: "", pages: 1, size: 0 },
    number: 1, url: `/api/prepared-pages/${sheet.id}`,
    sourceFile: sheet.source_file_id, sourcePage: sheet.source_page,
  }));
  const pages = version === "prepared" ? prepared : originals;
  const current = pages[page];
  const move = (delta: number) => setPage(p => Math.max(0, Math.min(pages.length - 1, p + delta)));

  useEffect(() => () => {
    pdfTasks.current.forEach(task => { void task.destroy(); });
    pdfTasks.current.clear();
  }, []);

  useEffect(() => {
    const resize = () => setSize({ width: window.innerWidth, height: window.innerHeight });
    const key = (event: KeyboardEvent) => {
      if (["ArrowRight", "ArrowDown", " "].includes(event.key)) { event.preventDefault(); move(1); }
      if (["ArrowLeft", "ArrowUp"].includes(event.key)) { event.preventDefault(); move(-1); }
      if (event.key === "Escape") setPlaying(false);
    };
    window.addEventListener("resize", resize);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("resize", resize); window.removeEventListener("keydown", key); };
  }, [pages.length]);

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
  }, [page, size, playing, current.url, current.number]);

  async function startPlaying() {
    setPlaying(true); setNotice("");
    try {
      if (!document.fullscreenElement && root.current?.requestFullscreen) await root.current.requestFullscreen();
      else if (!document.fullscreenElement) setNotice("Fullscreen is unavailable in this browser.");
    } catch { setNotice("Fullscreen was not allowed. The reading view is still active."); }
  }
  async function close() {
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
    onClose();
  }
  return <div ref={root} className={`viewer ${playing ? "playing" : ""}`}>
    <header className="viewer-bar">
      <button onClick={() => void close()}>← Library</button>
      <span className="viewer-title">{score.title}</span>
      {prepared.length > 0 && <select aria-label="Score version" value={version} onChange={event => {
        const next = event.target.value === "prepared" ? prepared : originals;
        let index = next.findIndex(sheet => sheet.sourceFile === current.sourceFile && sheet.sourcePage === current.sourcePage);
        if (version === "prepared") lastPreparedPage.current = page;
        else {
          const previous = prepared[lastPreparedPage.current];
          if (previous?.sourceFile === current.sourceFile && previous.sourcePage === current.sourcePage) index = lastPreparedPage.current;
        }
        setVersion(event.target.value); setPage(Math.max(0, index));
      }}><option value="original">Original</option><option value="prepared">Prepared</option></select>}
      <span className="page-count">{page + 1} / {pages.length}</span>
      {awake && <span className="awake">Screen awake</span>}
      {!playing ? <button className="accent" onClick={() => void startPlaying()}>Start playing ↗</button>
        : <button onClick={() => { setPlaying(false); if (document.fullscreenElement) void document.exitFullscreen(); }}>End playing</button>}
    </header>
    {notice && <div className="viewer-notice" role="status">{notice}</div>}
    <div className="sheet">
      {loading && <span className="loading" role="status">Loading page…</span>}
      {error ? <div role="alert">{error} <a href={`/api/files/${current.sourceFile}`} target="_blank" rel="noreferrer">Open original</a></div>
        : <canvas ref={canvas} aria-label={`Page ${page + 1} of ${score.title}`} />}
      <button className="turn previous" aria-label="Previous page" disabled={page === 0} onClick={() => move(-1)} />
      <button className="turn next" aria-label="Next page" disabled={page === pages.length - 1} onClick={() => move(1)} />
    </div>
    {!playing && <footer className="viewer-footer">
      <button disabled={page === 0} onClick={() => move(-1)}>← Previous</button>
      <span>Tap the left or right side to turn pages</span>
      <button disabled={page === pages.length - 1} onClick={() => move(1)}>Next →</button>
    </footer>}
  </div>;
}

function App() {
  const [scores, setScores] = useState<Score[]>([]);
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
  const refresh = async () => {
    try { setScores(await request<Score[]>("/api/documents")); }
    catch (e) { setError((e as Error).message); }
    finally { setLoading(false); }
  };
  useEffect(() => { void refresh(); }, []);
  useEffect(() => {
    try { localStorage.setItem("score-archive-library-view", libraryView); }
    catch { /* The view still works when browser storage is unavailable. */ }
  }, [libraryView]);
  const filtered = scores.filter(s =>
    `${s.title} ${s.composer} ${s.instrument} ${s.tags}`.toLowerCase().includes(search.toLowerCase())
    && (!instrument || s.instrument === instrument));
  const composers = uniqueValues(scores.map(score => score.composer)).sort((a, b) => a.localeCompare(b));
  const tagSuggestions = uniqueValues(scores.flatMap(score => parseTags(score.tags))).sort((a, b) => a.localeCompare(b));
  async function upload(data: FormData) {
    setUploading(true); setError("");
    try {
      await request("/api/documents", { method: "POST", body: data });
      setShowUpload(false); await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setUploading(false); }
  }
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setSaving(true); setError("");
    const data = Object.fromEntries(new FormData(event.currentTarget));
    try {
      await request(`/api/documents/${selected!.id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      });
      setSelected(null); await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }
  if (viewing) return <Viewer score={viewing} onClose={() => setViewing(null)} />;
  return <div className="app">
    <aside className="sidebar">
      <a className="brand" href="/">𝄞 <span>Score Archive<small>YOUR PERSONAL MUSIC LIBRARY</small></span></a>
      <div className="nav-label">WORKSPACE</div>
      <div className="nav-active">▤ <span>All scores</span><b>{scores.length}</b></div>
      <div className="sidebar-note">A place for your music.<br />Ready for your next rehearsal.</div>
      <div className="local-badge"><i /> Personal archive <small>Stored on your server</small></div>
    </aside>
    <main>
      <div className="topline">LIBRARY <span> / </span> ALL SCORES</div>
      <header className="heading">
        <div><p className="eyebrow">YOUR COLLECTION, IN HARMONY</p><h1>All scores<span>.</span></h1>
          <p className="muted">Find your music. Pick up where inspiration begins.</p></div>
        <button className="accent" onClick={() => { setError(""); setShowUpload(true); }}>＋ Add scores</button>
      </header>
      {error && <div className="error" role="alert">{error}<button onClick={() => setError("")} aria-label="Dismiss error">×</button></div>}
      <section className="toolbar">
        <label className="search"><span>⌕</span><input aria-label="Search scores" placeholder="Search title, composer, or tag…" value={search} onChange={e => setSearch(e.target.value)} /></label>
        <select aria-label="Filter by instrument" value={instrument} onChange={e => setInstrument(e.target.value)}>
          <option value="">All instruments</option>
          {[...new Set(scores.map(s => s.instrument).filter(Boolean))].sort().map(i => <option key={i}>{i}</option>)}
        </select>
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
              <th scope="col">Tags</th><th scope="col">Pages</th><th scope="col">Actions</th>
            </tr></thead>
            <tbody>{filtered.map(score => <tr key={score.id}>
              <th scope="row"><button className="score-table-title" onClick={() => setViewing(score)}>{score.title}</button></th>
              <td>{score.composer || "Composer not specified"}</td>
              <td>{score.instrument || "—"}</td>
              <td><div className="tags">{parseTags(score.tags).map(tag => <TagChip key={tag} tag={tag} />)}</div></td>
              <td className="score-table-pages">{score.prepared_pages?.length || score.pages}</td>
              <td><button aria-label={`Edit ${score.title}`} onClick={() => { setError(""); setSelected(score); }}>Edit</button></td>
            </tr>)}</tbody>
          </table>
        </div> : <div className="grid">
        {filtered.map((score, index) => <article className="score-card" key={score.id}>
          <button className={`cover cover-${index % 4}`} onClick={() => setViewing(score)} aria-label={`Open ${score.title}`}>
            <div className="staff"><span>𝄞</span><span>♪</span><span>♫</span><span>♩</span></div>
            <span className="file-type">{score.files[0]?.media_type === "application/pdf" ? "PDF" : "IMAGES"}</span>
            <span className="cover-open">Open score ↗</span>
          </button>
          <div className="card-content"><div className="card-title"><h2><button onClick={() => setViewing(score)}>{score.title}</button></h2>
            <button className="edit" aria-label={`Edit ${score.title}`} onClick={() => { setError(""); setSelected(score); }}>···</button></div>
            <p className="composer">{score.composer || "Composer not specified"}</p>
            <div className="tags">{score.instrument && <span>{score.instrument}</span>}{parseTags(score.tags).map(tag => <TagChip key={tag} tag={tag} />)}</div>
            <div className="card-footer"><span>{score.prepared_pages?.length || score.pages} {(score.prepared_pages?.length || score.pages) === 1 ? "page" : "pages"}</span><span>{(score.size / 1024 / 1024).toFixed(1)} MB originals</span></div>
          </div>
        </article>)}
      </div> : <div className="empty"><div className="empty-symbol">𝄞</div><h2>{scores.length ? "No matching scores" : "Your next rehearsal starts here"}</h2><p>{scores.length ? "Try another search or instrument." : "Add a PDF or a set of scanned pages to start your library."}</p>{!scores.length && <button className="accent" onClick={() => setShowUpload(true)}>＋ Add your first score</button>}</div>}
      <footer className="library-footer">Made for the music you love.</footer>
    </main>
    {showUpload && <div className="modal-backdrop"><section className="modal import-modal" role="dialog" aria-modal="true" aria-labelledby="upload-title">
      <header><h2 id="upload-title">Add scores</h2><button disabled={uploading} onClick={() => setShowUpload(false)} aria-label="Close upload">×</button></header>
      <p className="muted">Keep your originals. Organize the music your way.</p>
      <ImportForm composers={composers} tags={tagSuggestions} onUpload={upload} uploading={uploading} error={error} />
    </section></div>}
    {selected && <div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="edit-title">
      <header><h2 id="edit-title">Score details</h2><button disabled={saving} onClick={() => setSelected(null)} aria-label="Close details">×</button></header>
      <form onSubmit={save}>
        <label>Title<input name="title" defaultValue={selected.title} required maxLength={300} /></label>
        <ComposerInput suggestions={composers} initialValue={selected.composer} />
        <label>Instrument<input name="instrument" defaultValue={selected.instrument} maxLength={300} /></label>
        <TagsInput suggestions={tagSuggestions} initialValue={selected.tags} />
        <label>Notes<textarea name="notes" defaultValue={selected.notes} maxLength={10000} /></label>
        <div className="originals">{selected.files.map(file => <a key={file.id} href={`/api/files/${file.id}`} target="_blank" rel="noreferrer">{file.filename} ↗</a>)}</div>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="accent wide" disabled={saving}>{saving ? "Saving…" : "Save changes"}</button>
      </form>
    </section></div>}
  </div>;
}

createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
