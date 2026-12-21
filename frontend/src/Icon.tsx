type IconName = "download" | "trash" | "settings" | "camera" | "upload";

const paths: Record<IconName, string> = {
  download: "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
  trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  settings: "m9 3-.7 2.2-2 .9L4.2 6 2 9.8l1.5 1.6v2.2L2 15.2 4.2 19l2.1-.1 2 .9L9 22h6l.7-2.2 2-.9 2.1.1 2.2-3.8-1.5-1.6v-2.2L22 9.8 19.8 6l-2.1.1-2-.9L15 3H9ZM15.5 12.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0Z",
  camera: "M3 6h5l2-3h4l2 3h5v15H3V6Zm13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  upload: "M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4",
};

export function Icon({ name }: { name: IconName }) {
  return <svg className="action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d={paths[name]} />
  </svg>;
}
