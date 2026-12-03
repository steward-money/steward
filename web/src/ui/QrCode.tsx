import { encode } from 'uqr';
import './qr.css';

/** The dark modules of a QR code for `text`, no border. The one place the encoder is named. */
export function qrMatrix(text: string): boolean[][] {
  return encode(text, { ecc: 'M', border: 0 }).data;
}

const QUIET = 4;
const INK = '#17212A';

/** A QR code drawn here, from a local encoder; nothing is fetched. Ink on white in both themes. */
export function QrCode({ text, label, size = 176 }: { text: string; label: string; size?: number }) {
  const m = qrMatrix(text);
  const n = m.length;
  const side = n + QUIET * 2;
  let d = '';
  m.forEach((row, y) =>
    row.forEach((dark, x) => {
      if (dark) d += `M${x + QUIET} ${y + QUIET}h1v1h-1z`;
    }),
  );
  return (
    <svg className="qr" role="img" aria-label={label} viewBox={`0 0 ${side} ${side}`} width={size} height={size} shapeRendering="crispEdges">
      <rect width={side} height={side} fill="#FFFFFF" />
      <path d={d} fill={INK} />
    </svg>
  );
}
