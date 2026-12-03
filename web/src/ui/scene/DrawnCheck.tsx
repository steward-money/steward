import './scene.css';

// The check that draws itself in when `drawn` turns true (its stroke and motion live in scene.css).
export function DrawnCheck({ drawn }: { drawn: boolean }) {
  return (
    <svg className="drawn-check" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
      <path className="drawn-check__path" data-drawn={drawn} d="M3 8.5l3.2 3L13 4.5" fill="none" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
