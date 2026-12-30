import { useEffect, useRef } from "react";

type Props = {
  title: string;
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: () => void;
};

export function ReprocessConfirmation({ title, busy, error, onCancel, onConfirm }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    cancel.current?.focus();
    return () => element.close();
  }, []);
  return <dialog ref={dialog} className="modal reprocess-confirmation" role="alertdialog"
    aria-labelledby="reprocess-title" aria-describedby="reprocess-description"
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <h2 id="reprocess-title">Reprocess photographs?</h2>
    <div id="reprocess-description">
      <p>Rotate, crop and split the photographs of <strong>{title}</strong> again and retry metadata OCR?</p>
      <p>This replaces prepared pages and removes their MusicXML transcription, which can be regenerated afterward. Originals and saved manual metadata are kept.
        Save any unsaved edits before continuing. Downloaded copies are not refreshed automatically.</p>
      <p>Processing can take a while. Review the resulting pages for clipped or overlapping sheets.</p>
      <p>The task joins the server queue and continues after this dialog closes. A notification reports completion or the failure reason.</p>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="delete-actions">
      <button ref={cancel} type="button" disabled={busy} onClick={onCancel}>Cancel</button>
      <button className="accent" type="button" disabled={busy} onClick={onConfirm}>
        {busy ? "Queuing…" : "Reprocess photographs"}
      </button>
    </div>
  </dialog>;
}
