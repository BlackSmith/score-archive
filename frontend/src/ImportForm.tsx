import { useEffect, useRef, useState } from "react";
import { ComposerInput, TagsInput } from "./MetadataInputs";
import { defaultPage, FileRecipe, initialRecipes, loadSource, PagePreparation, preparedCanvas } from "./PagePreparation";
import { apiFetch } from "./tablet";

type Props = {
  composers: string[]; tags: string[]; uploading: boolean; error: string;
  onUpload: (data: FormData) => Promise<void>;
};

export function ImportForm({ composers, tags, uploading, error, onUpload }: Props) {
  const [files, setFiles] = useState<File[]>([]);
  const [recipes, setRecipes] = useState<FileRecipe[]>([]);
  const [title, setTitle] = useState("");
  const [composer, setComposer] = useState("");
  const dirty = useRef({ title: false, composer: false });
  const [preparing, setPreparing] = useState(false);
  const [ocrBusy, setOcrBusy] = useState(false);
  const [ocrMessage, setOcrMessage] = useState("");
  const [retry, setRetry] = useState(0);
  const firstRecipe = recipes[0]?.enabled
    ? recipes[0].pages.find(page => page.page === 0) || defaultPage() : defaultPage();
  const ocrKey = JSON.stringify(firstRecipe);

  useEffect(() => {
    if (!files.length) return;
    const controller = new AbortController();
    setOcrBusy(true); setOcrMessage("Reading metadata from the first prepared page…");
    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const { canvas } = await loadSource(files[0], 0, controller.signal);
          const recipe = JSON.parse(ocrKey);
          const prepared = preparedCanvas(canvas, recipe, recipe.split === null ? "whole" : "left");
          const blob = await new Promise<Blob>((resolve, reject) =>
            prepared.toBlob(blob => blob ? resolve(blob) : reject(new Error("Cannot prepare the OCR image.")), "image/png"));
          if (controller.signal.aborted) return;
          const body = new FormData();
          body.append("file", blob, "prepared-header.png");
          const response = await apiFetch("/api/ocr", { method: "POST", body, signal: controller.signal });
          if (!response.ok) throw new Error("OCR could not read this page. Enter metadata manually.");
          const result = await response.json() as { title: string; composer: string; warning: string };
          if (controller.signal.aborted) return;
          if (!dirty.current.title) setTitle(result.title);
          if (!dirty.current.composer) {
            setComposer(composers.find(name => name.toLowerCase() === result.composer.toLowerCase()) || result.composer);
          }
          setOcrMessage(result.warning || "OCR finished. Review the fields, then add your files.");
        } catch (error) {
          if (!controller.signal.aborted) setOcrMessage((error as Error).message);
        } finally {
          if (!controller.signal.aborted) setOcrBusy(false);
        }
      })();
    }, 750);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [files, ocrKey, retry]);

  return <form onSubmit={event => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    data.delete("files");
    files.forEach(file => data.append("files", file));
    data.set("preparation", JSON.stringify(recipes));
    void onUpload(data);
  }}>
    <fieldset disabled={uploading} className="import-fields">
      <label className="dropzone file-picker">＋ Choose PDF or images
        <input aria-label="Choose PDF or images" name="files" type="file" multiple required accept=".pdf,.jpg,.jpeg,.png,.webp"
          onChange={event => {
            const next = Array.from(event.target.files || []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
            setFiles(next); setRecipes(initialRecipes(next));
            if (!dirty.current.title) setTitle("");
            if (!dirty.current.composer) setComposer("");
            setOcrMessage("");
          }} />
      </label>
      {!!files.length && <div className="file-list">{files.map((file, index) => <div key={index}>{index + 1}. {file.name}</div>)}</div>}
      <p className="hint">100 MB per file · 250 MB total · images sorted by filename</p>
      {files.length > 0 && <PagePreparation files={files} recipes={recipes} onChange={setRecipes} onBusy={setPreparing} />}
      <label className="checkbox"><input type="checkbox" name="group" value="true" /> Combine images into one multi-page document</label>
      {files.length > 1 && <p className="hint">Metadata below applies to this batch. For different works, import separately.</p>}
      {files.length > 0 && <div className="ocr-status">
        <p role="status">{ocrMessage}</p>
        <button type="button" disabled={ocrBusy} onClick={() => setRetry(value => value + 1)}>Read metadata again</button>
      </div>}
      <label>Title<input name="title" value={title} maxLength={300} placeholder="Use filename if empty"
        onChange={event => { dirty.current.title = true; setTitle(event.target.value); }} /></label>
      <div className="form-row">
        <ComposerInput suggestions={composers} value={composer}
          onChange={value => { dirty.current.composer = true; setComposer(value); }} />
        <label>Instrument<input name="instrument" maxLength={300} /></label>
      </div>
      <TagsInput suggestions={tags} />
      {error && <p className="error" role="alert">{error}</p>}
      <button className="accent wide" disabled={uploading || preparing || ocrBusy || !files.length}>
        {uploading ? "Adding files…" : ocrBusy ? "Reading metadata…" : `Add ${files.length || ""} ${files.length === 1 ? "file" : "files"}`}
      </button>
    </fieldset>
  </form>;
}
