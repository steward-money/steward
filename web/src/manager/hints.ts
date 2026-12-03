// What this page's browser can say about its computer, for the machine check to weigh (the manager decides whether
// it describes the machine Docker runs on). Anything the browser won't say is null.
export type Hints = {
  os: 'windows' | 'mac' | 'linux' | 'other' | null;
  arch: 'x86' | 'arm' | null;
  cores: number | null;
  battery: boolean | null;
};

type Battery = { charging: boolean; level: number; chargingTime: number; dischargingTime: number };
type HighEntropy = { platform?: string; architecture?: string };
type Nav = Navigator & {
  getBattery?: () => Promise<Battery>;
  userAgentData?: { getHighEntropyValues: (keys: string[]) => Promise<HighEntropy> };
};

function osOf(text: string): Hints['os'] {
  const t = text.toLowerCase();
  if (t.includes('win')) return 'windows';
  if (t.includes('mac')) return 'mac';
  if (t.includes('linux') || t.includes('x11')) return 'linux';
  return t ? 'other' : null;
}

function archOf(text: string): Hints['arch'] {
  const t = text.toLowerCase();
  if (t.includes('arm') || t.includes('aarch64')) return 'arm';
  if (t.includes('x86') || t.includes('x64') || t.includes('amd64') || t.includes('intel')) return 'x86';
  return null;
}

async function battery(nav: Nav): Promise<boolean | null> {
  if (typeof nav.getBattery !== 'function') return null;
  try {
    const b = await nav.getBattery();
    // A desktop reads as always plugged in and full.
    return !(b.charging && b.level === 1 && b.chargingTime === 0 && b.dischargingTime === Infinity);
  } catch { return null; }
}

export async function collectHints(nav: Navigator = navigator): Promise<Hints> {
  const n = nav as Nav;
  let os: Hints['os'] = null;
  let arch: Hints['arch'] = null;
  try {
    if (n.userAgentData) {
      const v = await n.userAgentData.getHighEntropyValues(['platform', 'architecture']);
      os = osOf(v.platform ?? '');
      arch = archOf(v.architecture ?? '');
    }
  } catch { /* fall back to the user agent */ }
  if (os === null) os = osOf(n.userAgent ?? '');
  if (arch === null) arch = archOf(n.userAgent ?? '');
  return { os, arch, cores: n.hardwareConcurrency || null, battery: await battery(n) };
}
