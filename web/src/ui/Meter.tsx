import './Meter.css';

export type MeterLevel = 0 | 1 | 2 | 3 | 4;

/** Four quiet segments. Hidden from screen readers: the words beside it carry the meaning. Never red; a short or
 *  common password leaves it empty rather than alarmed. */
export function Meter({ level }: { level: MeterLevel }) {
  return (
    <div className={`pace-meter pace-meter--l${level}`} aria-hidden="true">
      {[1, 2, 3, 4].map((n) => <i key={n} className={n <= level ? 'on' : undefined} />)}
    </div>
  );
}

/** Spec 7.4: length only, never composition. Empty when common (once the check has said so) or under 12 characters. */
export function passwordLevel(password: string, common: boolean | null): MeterLevel {
  const n = [...password].length;
  if (common === true || n < 12) return 0;
  if (n < 16) return 1;
  if (n < 20) return 2;
  if (n < 28) return 3;
  return 4;
}
