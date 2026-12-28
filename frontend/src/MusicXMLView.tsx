import { useEffect, useRef, useState } from "react";

export function MusicXMLView({ url, title }: { url: string; title: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    const abort = new AbortController();
    const target = container.current!;
    let display: { clear: () => void } | undefined;
    let observer: ResizeObserver | undefined;
    setLoading(true); setError("");
    const load = async () => {
      try {
        const [{ OpenSheetMusicDisplay }, response] = await Promise.all([
          import("opensheetmusicdisplay"),
          fetch(url, { signal: abort.signal, redirect: "error" }),
        ]);
        if (!response.ok) throw new Error("MusicXML could not be loaded.");
        const xml = await response.text();
        if (!active) return;
        const renderer = new OpenSheetMusicDisplay(target, {
          backend: "svg", autoResize: false, drawingParameters: "default",
        });
        display = renderer;
        await renderer.load(xml);
        if (!active) return;
        renderer.render();
        if (!target.querySelector("svg")) throw new Error("No notation could be displayed.");
        let width = target.clientWidth;
        observer = new ResizeObserver(() => {
          if (!active || target.clientWidth === width) return;
          width = target.clientWidth;
          try { renderer.render(); }
          catch { setError("MusicXML could not be resized. Switch to Original or Prepared."); }
        });
        observer.observe(target);
        setLoading(false);
      } catch {
        if (active) {
          target.replaceChildren();
          setError("MusicXML could not be displayed. Use Original or Prepared, or download the score for correction in a notation editor.");
          setLoading(false);
        }
      }
    };
    void load();
    return () => {
      active = false; abort.abort(); observer?.disconnect(); display?.clear(); target.replaceChildren();
    };
  }, [url]);
  return <section className="musicxml-reader" aria-label={`MusicXML notation for ${title}`}>
    <div className="musicxml-notice">Automatic transcription — check notes, rhythms, voices and repeats against the original.</div>
    {loading && <p role="status">Rendering MusicXML…</p>}
    {error && <p role="alert">{error}</p>}
    <div ref={container} className="musicxml-notation" />
  </section>;
}
