const warningLabels: Record<string, string> = {
  DURATION_CLAMPED_AT_BARLINE: "Notes shortened at a barline",
  UNREPRESENTABLE_DURATION: "Note lengths approximated",
  SNAP_COLLAPSED_DURATION: "Short notes expanded to one grid step",
  UNRESOLVED_COLLISION: "Notes overlap after snapping to the grid",
  TEMPO_UNCERTAIN: "No clear tempo detected",
  TEMPO_ESTIMATE_WEAK: "Uncertain tempo in part of the take",
  TEMPO_MAP_UNTRUSTED: "Automatic tempo changes disabled",
  FIRST_BEAT_DROPPED: "Notes skipped before the first beat",
  NO_NOTES: "No notes detected",
};

export function WarningSummary({ warnings }: { warnings: string[] }) {
  if (!warnings.length) return <span className="badge" data-warnings={0}>No warnings</span>;

  const groups = new Map<string, string[]>();
  for (const warning of warnings) {
    const code = warning.match(/^[A-Z][A-Z_]+(?=\s|$)/)?.[0];
    const label = (code && warningLabels[code]) || "Other warnings";
    const message = (code && warningLabels[code] ? warning.slice(code.length).trim() : warning) || label;
    const entries = groups.get(label) ?? [];
    entries.push(message);
    groups.set(label, entries);
  }

  return (
    <details className="warning-summary">
      <summary>{warnings.length} {warnings.length === 1 ? "warning" : "warnings"}</summary>
      <p>These are places to review in the generated score.</p>
      {[...groups.entries()].sort((a, b) => b[1].length - a[1].length).map(([label, entries]) => (
        <details key={label} className="warning-group">
          <summary>{label} ({entries.length})</summary>
          <ul>
            {entries.map((entry, index) => <li key={index}>{entry}</li>)}
          </ul>
        </details>
      ))}
    </details>
  );
}
