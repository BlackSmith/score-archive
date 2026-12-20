import { useEffect, useMemo, useRef, useState } from "react";
import * as pdfjs from "pdfjs-dist";

export type PageRecipe = {
  page: number;
  rotation: number;
  crop: [number, number, number, number];
  split: number | null;
  clean: boolean;
};
export type FileRecipe = { enabled: boolean; pages: PageRecipe[] };
export const defaultPage = (page = 0): PageRecipe => ({
  page, rotation: 0, crop: [0, 0, 1, 1], split: null, clean: false,
});
export const initialRecipes = (files: File[]): FileRecipe[] =>
  files.map(file => ({ enabled: !file.name.toLowerCase().endsWith(".pdf"), pages: [] }));

export async function loadSource(file: File, page: number, signal: AbortSignal) {
  if (file.name.toLowerCase().endsWith(".pdf")) {
    const task = pdfjs.getDocument({ data: new Uint8Array(await file.arrayBuffer()) });
    const abort = () => { void task.destroy(); };
    signal.addEventListener("abort", abort, { once: true });
    try {
      if (signal.aborted) throw new DOMException("Aborted", "AbortError");
      const pdf = await task.promise;
      const sheet = await pdf.getPage(page + 1);
      const base = sheet.getViewport({ scale: 1 });
      const viewport = sheet.getViewport({ scale: Math.min(3, 2400 / Math.max(base.width, base.height)) });
      const canvas = document.createElement("canvas");
      canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
      await sheet.render({ canvas, canvasContext: canvas.getContext("2d")!, viewport }).promise;
      return { canvas, count: pdf.numPages };
    } finally {
      signal.removeEventListener("abort", abort);
      await task.destroy();
    }
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    if (image.naturalWidth * image.naturalHeight > 40_000_000) throw new Error("Preparation supports images up to 40 megapixels.");
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 2400 / Math.max(image.naturalWidth, image.naturalHeight));
    canvas.width = Math.round(image.naturalWidth * scale); canvas.height = Math.round(image.naturalHeight * scale);
    canvas.getContext("2d")!.drawImage(image, 0, 0, canvas.width, canvas.height);
    return { canvas, count: 1 };
  } finally { URL.revokeObjectURL(url); }
}

function rotatedCanvas(source: HTMLCanvasElement, rotation: number) {
  const canvas = document.createElement("canvas");
  canvas.width = rotation % 180 ? source.height : source.width;
  canvas.height = rotation % 180 ? source.width : source.height;
  const context = canvas.getContext("2d")!;
  context.translate(canvas.width / 2, canvas.height / 2);
  context.rotate(rotation * Math.PI / 180);
  context.drawImage(source, -source.width / 2, -source.height / 2);
  return canvas;
}

export function preparedCanvas(source: HTMLCanvasElement, recipe: PageRecipe, side: "whole" | "left" | "right" = "whole") {
  const rotated = rotatedCanvas(source, recipe.rotation);
  const [left, top, right, bottom] = recipe.crop;
  let x = Math.round(left * rotated.width);
  const y = Math.round(top * rotated.height);
  let width = Math.max(2, Math.round(right * rotated.width) - x);
  const height = Math.max(2, Math.round(bottom * rotated.height) - y);
  if (recipe.split !== null && side !== "whole") {
    const cut = Math.max(1, Math.min(width - 1, Math.round(width * recipe.split)));
    if (side === "left") width = cut;
    else { x += cut; width -= cut; }
  }
  const canvas = document.createElement("canvas");
  canvas.width = width; canvas.height = height;
  const context = canvas.getContext("2d")!;
  context.drawImage(rotated, x, y, width, height, 0, 0, width, height);
  if (recipe.clean) {
    const pixels = context.getImageData(0, 0, width, height);
    let low = 255, high = 0;
    for (let index = 0; index < pixels.data.length; index += 4) {
      const gray = (pixels.data[index] * 19595 + pixels.data[index + 1] * 38470 + pixels.data[index + 2] * 7471 + 32768) >> 16;
      pixels.data[index] = gray;
      low = Math.min(low, gray); high = Math.max(high, gray);
    }
    for (let index = 0; index < pixels.data.length; index += 4) {
      const value = high > low ? Math.floor((pixels.data[index] - low) * 255 / (high - low)) : pixels.data[index];
      pixels.data[index] = value; pixels.data[index + 1] = value; pixels.data[index + 2] = value;
    }
    context.putImageData(pixels, 0, 0);
  }
  return canvas;
}

export function PagePreparation({ files, recipes, onChange, onBusy }: {
  files: File[]; recipes: FileRecipe[]; onChange: (recipes: FileRecipe[]) => void;
  onBusy: (busy: boolean) => void;
}) {
  const [fileIndex, setFileIndex] = useState(0);
  const [page, setPage] = useState(0);
  const [source, setSource] = useState<HTMLCanvasElement | null>(null);
  const [count, setCount] = useState(1);
  const [error, setError] = useState("");
  const [previewSide, setPreviewSide] = useState<"left" | "right">("left");
  const [previewOpen, setPreviewOpen] = useState(false);
  const stage = useRef<HTMLDivElement>(null);
  const drag = useRef<{ corner: number; pointer: number } | null>(null);
  const file = files[fileIndex];
  const settings = recipes[fileIndex];
  const recipe = settings?.pages.find(item => item.page === page) || defaultPage(page);

  useEffect(() => { setFileIndex(0); setPage(0); setCount(1); }, [files]);
  useEffect(() => {
    if (!file) return;
    const controller = new AbortController();
    setSource(null); setError(""); onBusy(true);
    void loadSource(file, page, controller.signal).then(result => {
      if (!controller.signal.aborted) { setSource(result.canvas); setCount(result.count); onBusy(false); }
    }).catch(error => {
      if (!controller.signal.aborted) { setError((error as Error).message); onBusy(false); }
    });
    return () => { controller.abort(); };
  }, [file, page, onBusy]);

  const rotated = useMemo(() => source ? rotatedCanvas(source, recipe.rotation) : null, [source, recipe.rotation]);
  const rotatedUrl = useMemo(() => rotated?.toDataURL("image/jpeg", .85), [rotated]);
  const previewUrl = useMemo(() =>
    source && previewOpen
      ? preparedCanvas(source, recipe, recipe.split === null ? "whole" : previewSide).toDataURL("image/jpeg", .85)
      : "",
  [source, previewOpen, previewSide, recipe.rotation, ...recipe.crop, recipe.split, recipe.clean]);
  if (!file || !settings) return null;
  function update(patch: Partial<PageRecipe>) {
    const next = { ...recipe, ...patch };
    onChange(recipes.map((value, index) => index === fileIndex
      ? { enabled: true, pages: [...value.pages.filter(item => item.page !== page), next] } : value));
  }
  function edge(index: number, value: number) {
    const crop = [...recipe.crop] as PageRecipe["crop"];
    crop[index] = index < 2
      ? Math.max(0, Math.min(crop[index + 2] - .02, value))
      : Math.min(1, Math.max(crop[index - 2] + .02, value));
    update({ crop });
  }
  const [left, top, right, bottom] = recipe.crop;

  return <section className="preparation" aria-label="Page preparation">
    <div className="prep-heading"><h3>Prepare pages</h3><span>Original files are always kept.</span></div>
    <div className="prep-selectors">
      <label>Source<select aria-label="Preparation source" value={fileIndex} onChange={event => {
        setFileIndex(Number(event.target.value)); setPage(0); setCount(1);
      }}>{files.map((file, index) => <option key={index} value={index}>{file.name}</option>)}</select></label>
      {count > 1 && <label>Page<select aria-label="Source page" value={page} onChange={event => setPage(Number(event.target.value))}>
        {Array.from({ length: Math.min(count, 200) }, (_, index) => <option key={index} value={index}>{index + 1}</option>)}
      </select></label>}
    </div>
    <label className="checkbox"><input type="checkbox" checked={settings.enabled}
      onChange={event => onChange(recipes.map((value, index) => index === fileIndex ? { ...value, enabled: event.target.checked } : value))} />
      Save a prepared version of this source</label>
    {count > 200 && <p className="hint">Preparation supports up to 200 source pages. Keep the original PDF without preparation for this file.</p>}
    {settings.enabled && <>
      <div className="prep-actions">
        <button type="button" onClick={() => update({ rotation: (recipe.rotation + 270) % 360, crop: [0, 0, 1, 1] })}>↶ Rotate left</button>
        <button type="button" onClick={() => update({ rotation: (recipe.rotation + 90) % 360, crop: [0, 0, 1, 1] })}>↷ Rotate right</button>
        <button type="button" onClick={() => update({ crop: [0, 0, 1, 1] })}>Reset crop</button>
      </div>
      <label>Page layout<select aria-label="Page layout" value={recipe.split === null ? "single" : "spread"}
        onChange={event => update({ split: event.target.value === "spread" ? .5 : null })}>
        <option value="single">Single page</option><option value="spread">Two-page spread (left, then right)</option>
      </select></label>
      {source && source.width > source.height * 1.15 && recipe.rotation % 180 === 0 && recipe.split === null
        && <p className="hint">This landscape source may be a two-page spread. Check the preview and choose the matching layout above.</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {!source && !error && <p role="status">Loading source preview…</p>}
      {rotated && <div ref={stage} className="prep-stage" style={{ aspectRatio: `${rotated.width} / ${rotated.height}` }}
        onPointerMove={event => {
          if (!drag.current || drag.current.pointer !== event.pointerId) return;
          const box = stage.current!.getBoundingClientRect();
          const x = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
          const y = Math.max(0, Math.min(1, (event.clientY - box.top) / box.height));
          if (drag.current.corner === 4) {
            update({ split: Math.max(.05, Math.min(.95, (x - left) / (right - left))) });
          } else {
            const corner = drag.current.corner;
            const crop = [...recipe.crop] as PageRecipe["crop"];
            const xi = corner % 2 ? 2 : 0, yi = corner >= 2 ? 3 : 1;
            crop[xi] = xi === 0 ? Math.min(right - .02, x) : Math.max(left + .02, x);
            crop[yi] = yi === 1 ? Math.min(bottom - .02, y) : Math.max(top + .02, y);
            update({ crop });
          }
        }}
        onPointerUp={() => { drag.current = null; }}
        onPointerCancel={() => { drag.current = null; }}>
        <img src={rotatedUrl} alt="Source with adjustable crop" draggable={false} />
        <div className="crop-region" style={{ left: `${left * 100}%`, top: `${top * 100}%`, width: `${(right - left) * 100}%`, height: `${(bottom - top) * 100}%` }}>
          {[0, 1, 2, 3].map(corner => <span key={corner} className={`crop-handle corner-${corner}`}
            onPointerDown={event => {
              event.preventDefault(); drag.current = { corner, pointer: event.pointerId };
              stage.current!.setPointerCapture(event.pointerId);
            }} />)}
          {recipe.split !== null && <span className="split-line" style={{ left: `${recipe.split * 100}%` }}
            onPointerDown={event => {
              event.preventDefault(); drag.current = { corner: 4, pointer: event.pointerId };
              stage.current!.setPointerCapture(event.pointerId);
            }} />}
        </div>
      </div>}
      <div className="crop-fields">
        {["Left", "Top", "Right", "Bottom"].map((name, index) => <label key={name}>{name} %
          <input type="number" aria-label={`Crop ${name.toLowerCase()} percent`} min={0} max={100} step={.1}
            value={Number((recipe.crop[index] * 100).toFixed(1))}
            onChange={event => edge(index, Number(event.target.value) / 100)} />
        </label>)}
      </div>
      {recipe.split !== null && <label>Split position: {Math.round(recipe.split * 100)}%
        <input aria-label="Split position" type="range" min={5} max={95} value={recipe.split * 100}
          onChange={event => update({ split: Number(event.target.value) / 100 })} />
      </label>}
      <label className="checkbox"><input type="checkbox" checked={recipe.clean} onChange={event => update({ clean: event.target.checked })} />
        Grayscale and gentle contrast (keeps small musical marks)</label>
      {source && <details className="prepared-preview" open={previewOpen} onToggle={event => setPreviewOpen(event.currentTarget.open)}>
        <summary>Result preview{recipe.split === null ? ": 1 page" : ": 2 pages"}</summary>
        {recipe.split !== null && <div className="prep-actions">
          <button type="button" aria-pressed={previewSide === "left"} onClick={() => setPreviewSide("left")}>Left page</button>
          <button type="button" aria-pressed={previewSide === "right"} onClick={() => setPreviewSide("right")}>Right page</button>
        </div>}
        {previewUrl && <img src={previewUrl} alt="Prepared page preview" />}
      </details>}
      <p className="hint">Drag the corners to crop. Drag the dashed divider to split. Keep titles, lyrics, and musical directions.</p>
    </>}
  </section>;
}
