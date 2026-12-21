declare global {
  interface Window {
    ScoreTablet?: { postMessage: (message: string) => void };
  }
}

export const isTablet = window.location.origin === "https://offline.scorearchive.invalid" || !!window.ScoreTablet;

export type TabletState<T> = {
  server: string;
  online: boolean;
  documents: T[];
  pendingPhotos: number;
  busy?: boolean;
  error?: string;
};

let server = "";

export function setTabletServer(value: string) {
  server = value.replace(/\/+$/, "");
}

export function tabletAction(action: "settings" | "photos" | "uploads" | "download" | "remove" | "refresh" | "reading" | "endReading", id?: string) {
  window.ScoreTablet?.postMessage(JSON.stringify({ action, ...(id ? { id } : {}) }));
}

export function apiUrl(path: string): string {
  if (!isTablet) return path;
  if (!server) throw new Error("Configure your server in Settings first.");
  return `${server}${path.startsWith("/") ? path : `/${path}`}`;
}

export function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  return fetch(apiUrl(path), { ...init, redirect: "error" });
}
