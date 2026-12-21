import { useId, useRef, useState } from "react";
import { explain } from "./explain";

export function Info({ concept }: { concept: string }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const noteId = useId();

  const closeIfOutside = (e: React.FocusEvent) => {
    if (!wrapRef.current?.contains(e.relatedTarget as Node)) setOpen(false);
  };

  return (
    <span className="info" ref={wrapRef}>
      <button
        type="button"
        className="info-btn"
        aria-label={`What is ${concept === "bpm" ? "BPM" : concept}?`}
        aria-expanded={open}
        aria-controls={noteId}
        onClick={() => setOpen((o) => !o)}
        onBlur={closeIfOutside}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false);
        }}
      >
        ?
      </button>
      {open ? (
        <span role="note" className="info-pop" id={noteId}>
          {explain(concept)}
        </span>
      ) : null}
    </span>
  );
}
