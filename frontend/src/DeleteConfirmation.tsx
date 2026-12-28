import { useEffect, useRef } from "react";

type Props = {
  title: string;
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: () => void;
};

export function DeleteConfirmation({ title, busy, error, onCancel, onConfirm }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    cancel.current?.focus();
    return () => element.close();
  }, []);
  return <dialog ref={dialog} className="modal delete-confirmation" role="alertdialog"
    aria-labelledby="delete-title" aria-describedby="delete-description"
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <h2 id="delete-title">Delete from server?</h2>
    <div id="delete-description">
      <p>Permanently delete <strong>{title}</strong>, its original files and prepared pages from the server?</p>
      <p>This cannot be undone. Files used by other scores and downloaded copies on tablets will be kept.</p>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="delete-actions">
      <button ref={cancel} type="button" disabled={busy} onClick={onCancel}>Cancel</button>
      <button className="danger" type="button" disabled={busy} onClick={onConfirm}>
        {busy ? "Deleting…" : "Delete from server"}
      </button>
    </div>
  </dialog>;
}
