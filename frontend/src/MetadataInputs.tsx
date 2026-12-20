import { useId, useRef, useState } from "react";

export function uniqueValues(values: string[]) {
  const unique = new Map<string, string>();
  values.forEach(value => {
    const trimmed = value.trim();
    if (trimmed && !unique.has(trimmed.toLowerCase())) unique.set(trimmed.toLowerCase(), trimmed);
  });
  return [...unique.values()];
}

export function parseTags(value: string) {
  return uniqueValues(value.split(","));
}

export function TagChip({ tag, onRemove }: { tag: string; onRemove?: () => void }) {
  const color = [...tag.toLowerCase()].reduce((sum, char) => (sum * 31 + char.charCodeAt(0)) % 6, 0);
  return <span className={`tag-chip tag-color-${color}`}>
    {tag}
    {onRemove && <button type="button" onClick={onRemove} aria-label={`Remove tag ${tag}`}>×</button>}
  </span>;
}

export function ComposerInput({ suggestions, initialValue = "", value, onChange }: {
  suggestions: string[]; initialValue?: string; value?: string; onChange?: (value: string) => void;
}) {
  const id = useId();
  return <label>Composer
    <input name="composer" defaultValue={value === undefined ? initialValue : undefined} value={value}
      onChange={event => onChange?.(event.target.value)} maxLength={300} list={id} autoComplete="off" />
    <datalist id={id}>{suggestions.map(value => <option key={value} value={value} />)}</datalist>
  </label>;
}

export function TagsInput({ suggestions, initialValue = "" }: {
  suggestions: string[]; initialValue?: string;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [tags, setTags] = useState(() => parseTags(initialValue));
  const [draft, setDraft] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const matches = suggestions.filter(tag =>
    !tags.some(selected => selected.toLowerCase() === tag.toLowerCase())
    && tag.toLowerCase().includes(draft.trim().toLowerCase())
    && [...tags, tag].join(",").length <= 2000
  ).slice(0, 8);
  const expanded = open && matches.length > 0;
  const serialized = parseTags([...tags, draft].join(",")).join(",");

  function add(value: string) {
    const additions = parseTags(value).map(tag =>
      suggestions.find(existing => existing.toLowerCase() === tag.toLowerCase()) || tag
    );
    setTags(current => {
      const next = uniqueValues([...current, ...additions]);
      return next.join(",").length <= 2000 ? next : current;
    });
    setDraft("");
    setActive(-1);
  }

  return <div className="tag-field">
    <label htmlFor={id}>Tags</label>
    <input type="hidden" name="tags" value={serialized} />
    <div className="tag-editor" onClick={() => input.current?.focus()}>
      {tags.map(tag => <TagChip key={tag.toLowerCase()} tag={tag}
        onRemove={() => setTags(current => current.filter(value => value !== tag))} />)}
      <input ref={input} id={id} value={draft} role="combobox" aria-autocomplete="list"
        aria-expanded={expanded} aria-controls={`${id}-suggestions`}
        aria-activedescendant={expanded && active >= 0 ? `${id}-option-${active}` : undefined}
        aria-describedby={`${id}-hint`} autoComplete="off"
        maxLength={Math.max(0, 2000 - tags.join(",").length - (tags.length ? 1 : 0))}
        placeholder={tags.length ? "Add another tag…" : "Choose or type a tag…"}
        onFocus={() => setOpen(true)}
        onBlur={() => { add(draft); setOpen(false); }}
        onChange={event => {
          const value = event.target.value;
          if (value.includes(",")) {
            const parts = value.split(",");
            const last = parts.pop()!;
            add(parts.join(","));
            setDraft(last);
          } else setDraft(value);
          setOpen(true); setActive(-1);
        }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Enter") {
            event.preventDefault();
            add(expanded && active >= 0 ? matches[active] : draft);
          } else if (event.key === "ArrowDown" && matches.length) {
            event.preventDefault(); setOpen(true);
            setActive(value => (value + 1) % matches.length);
          } else if (event.key === "ArrowUp" && matches.length) {
            event.preventDefault(); setOpen(true);
            setActive(value => (value <= 0 ? matches.length - 1 : value - 1));
          } else if (event.key === "Escape") {
            event.preventDefault(); setOpen(false); setActive(-1);
          } else if (event.key === "Backspace" && !draft) {
            setTags(current => current.slice(0, -1));
          }
        }} />
    </div>
    {expanded && <div id={`${id}-suggestions`} className="tag-suggestions" role="listbox" aria-label="Existing tags">
      {matches.map((tag, index) => <button key={tag} type="button" role="option" tabIndex={-1}
        id={`${id}-option-${index}`} aria-selected={active === index}
        onMouseDown={event => event.preventDefault()}
        onClick={() => { add(tag); input.current?.focus(); }}>
        <TagChip tag={tag} />
      </button>)}
    </div>}
    <p id={`${id}-hint`} className="hint">Choose an existing tag, or press Enter or comma to add a new one.</p>
  </div>;
}
