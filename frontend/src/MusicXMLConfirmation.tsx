import { useEffect, useRef } from "react";

export function MusicXMLConfirmation({ title, busy, error, onCancel, onConfirm }: {
  title: string; busy: boolean; error: string; onCancel: () => void; onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const confirming = useRef(false);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal(); cancel.current?.focus();
    return () => element.close();
  }, []);
  useEffect(() => { if (!busy) confirming.current = false; }, [busy]);
  return <dialog ref={dialog} className="modal musicxml-confirmation" role="alertdialog"
    aria-labelledby="musicxml-confirm-title" aria-describedby="musicxml-confirm-description"
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <h2 id="musicxml-confirm-title">Convert to MusicXML?</h2>
    <p id="musicxml-confirm-description">Transcribe prepared pages of <strong>{title}</strong> using local Audiveris.
      The task will join the server queue and continue after this dialog closes. Originals, prepared pages and saved metadata stay unchanged.
      Existing MusicXML is replaced only if conversion succeeds. Save unsaved form edits first.</p>
    <p>A notification will report completion or the failure reason. Automatic recognition can miss or misread music. Review the result in a notation editor before using it.
      Tablet downloads remain independent snapshots.</p>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="delete-actions">
      <button ref={cancel} type="button" disabled={busy} onClick={onCancel}>Cancel</button>
      <button type="button" className="accent" disabled={busy} onClick={() => {
        if (confirming.current) return;
        confirming.current = true; onConfirm();
      }}>{busy ? "Queuing…" : "Convert to MusicXML"}</button>
    </div>
  </dialog>;
}
