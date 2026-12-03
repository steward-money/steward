import type { MachineCheckData } from '../ui/machineCheck/contract';

// The setup window's only server is the manager that served it (src/steward_manager). Types mirror its answers.
export type ErrorCode = 'no_release' | 'no_docker' | 'existing' | 'offline' | 'disk_full' | 'not_signed' | 'unchecked'
  | 'port_taken' | 'no_answer' | 'compose';
export type StepId = 'download' | 'check' | 'start';
export type StepState = 'waiting' | 'running' | 'done' | 'failed';
export type Step = { id: StepId; state: StepState; done_bytes: number; total_bytes: number };
export type Progress = {
  steps: Step[]; error: ErrorCode | null; finished: boolean; stopped: boolean;
  backups?: { folder: string | null; problem: string | null } | null;   // the folder a fresh start made, or why it couldn't
};
export type Found = { kind: 'container' | 'volume'; name: string; why: 'project' | 'image' | 'data' | 'volume' };
export type State = {
  tag: string | null; docker: boolean; desktop?: boolean; download_bytes: number | null; running: boolean;
  existing: { own: boolean; own_tag: string | null; foreign: Found[] };
  adopted?: { name: string; data_shown: string; version: string | null } | null;
  adoptable?: { name: string; running: boolean; data_shown: string } | null;
  adopt_blocked?: 'own' | 'none_running' | 'several' | null;
  caps?: string[];                  // what the install's own image can do; empty for a release before these buttons
  phone?: { on: boolean; address: string | null };
  ask?: { on: boolean; kept: boolean; ready: boolean };   // ready: the gateway up, with a key, and paired
};
export type CheckStatus = { running: boolean; data: MachineCheckData | null; ask_laptop: boolean };
export type CheckState ='idle' | 'measuring' | 'measured' | 'failed';

export const TOKEN_HEADER = 'X-Steward-Setup-Token';

export class ManagerError extends Error {
  status: number;
  code?: string;
  detail?: string;             // Steward's sentence for a weak password, the one answer that carries words
  who?: string;                // a busy answer's word for the change that holds the manager's claim, or an unfinished answer's
  constructor(status: number, code?: string, detail?: string, who?: string) {
    super(code ?? `The setup window answered ${status}`);
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.who = who;
  }
}

let token: string | null = null;
export function setManagerToken(t: string | null): void { token = t; }

// A request that never reached the server means the window has closed (it exits after 15 minutes with nothing going, or when
// it replaced itself). The page listens once it has loaded, and says so, whichever screen asked.
const closedListeners = new Set<() => void>();
export function onWindowClosed(fn: () => void): () => void {
  closedListeners.add(fn);
  return () => { closedListeners.delete(fn); };
}

export async function managerFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set(TOKEN_HEADER, token);
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  let res: Response;
  try { res = await fetch(path, { ...init, headers }); }
  catch {
    closedListeners.forEach((fn) => fn());
    throw new ManagerError(0, 'closed');
  }
  let body: unknown = null;
  try { body = await res.json(); } catch { /* an answer with no JSON in it */ }
  if (!res.ok) {
    const sent = body && typeof body === 'object' && 'error' in body && typeof body.error === 'string' ? body.error : undefined;
    const code = res.status === 401 ? 'token' : sent;
    const detail = body && typeof body === 'object' && 'message' in body && typeof body.message === 'string' ? body.message : undefined;
    const who = body && typeof body === 'object' && 'who' in body && typeof body.who === 'string' ? body.who : undefined;
    throw new ManagerError(res.status, code, detail, who);
  }
  return body as T;
}

/** Whether the manager refused because another change is still going. */
export const isBusy = (e: unknown): boolean => e instanceof ManagerError && e.code === 'busy';
/** Whether the manager refused because an update or a restore waits to be finished. */
export const isUnfinished = (e: unknown): boolean => e instanceof ManagerError && e.code === 'unfinished';
/** Whether the manager refused a change for its claim, busy or unfinished alike. useChange's line says which, so a
 *  screen shows no failure line of its own for either. */
export const isHeldBack = (e: unknown): boolean => isBusy(e) || isUnfinished(e);

// The update (src/steward_manager/updates.py and update.py).
export type UpdateState = {
  enabled: boolean; checking: boolean; by_hand: boolean;
  notice: { version: string; notes_url: string } | null;
};
export type Phase = 'checking' | 'downloading' | 'stopping' | 'backing_up' | 'switching' | 'starting' | 'done'
  | 'rolling_back' | 'rolled_back' | 'abandoned' | 'stuck';
export type UpdateError = 'not_current' | 'unhealthy_before' | 'offline' | 'not_signed' | 'unchecked' | 'disk_full' | 'download' | 'unsafe_project'
  | 'backup' | 'skipped' | 'compose' | 'no_answer' | 'restore';
export type UpdateProgress = {
  phase: Phase | null; error: UpdateError | null; from: string | null; to: string | null;
  download: [number, number]; lines: string[]; next_line: string | null; running: boolean; pruned?: number;
  window?: 'replaced' | 'kept' | null;   // after an update: the setup window made its successor, or could not
};
/** The phases an update ends in; stuck is not one, it waits for Try again. */
export const UPDATE_ENDED: readonly Phase[] = ['done', 'rolled_back', 'abandoned'];

// Backups and restore (src/steward_manager/restore_flow.py, backups_folder.py).
export type BackupFolder = { folder: string | null; suggested: string | null; kind: 'windows' | 'mac' | 'linux' | 'unknown'; adopted: boolean };
export type BackupRun = { stamp: string; made_at: string; files: number };
export type KeptSet = { id: string; made_at: string; restored: string };
export type BackupsView = { folder: string | null; runs: BackupRun[]; kept: KeptSet[]; can_restore: boolean };
export type Member = { username: string; display_name: string; person: string };
export type RestoreProgress = {
  state: 'checking' | 'stopping' | 'restoring' | 'starting' | 'done' | 'failed' | null;
  error: 'not_supported' | 'refused' | 'restore' | 'no_answer' | 'cant_finish' | null; refused: string | null; kept: string | null; running: boolean;
};

// Phone access (src/steward_manager/phone.py).
export type Missing = 'magic_dns' | 'https' | 'approval';
export type PhoneError = 'not_own' | 'offline' | 'disk_full' | 'compose' | 'no_status' | 'no_answer' | 'waited';
export type PhonePhase = 'off' | 'starting' | 'sign_in' | 'name_taken' | 'settings' | 'waiting' | 'moving' | 'on' | 'renamed' | 'turning_off';
export type PhoneProgress = {
  phase: PhonePhase; error: PhoneError | null; login_url: string | null; tailnet: string | null;
  missing: Missing[]; address: string | null; name: string | null;
  busy?: string | null;        // in phase waiting: the change that holds the manager's claim, which phone access waits for
  unfinished?: string | null;  // in phase waiting: the update or the restore that waits to be finished, when nothing holds it
  device: string | null;       // the device's own name (`steward`, or `steward-1` when another is called steward); none while off
  key_expiry: string | null;   // the day (YYYY-MM-DD) Tailscale signs this computer out, when it says one
};

// A local model (src/steward_manager/models.py).
export type ModelError = 'not_on' | 'offline' | 'disk_full' | 'compose' | 'no_ollama' | 'needs_disk' | 'disk_unknown' | 'busy';
export type ModelProgress = {
  where: 'docker' | 'app' | null; choices: { docker: boolean; app: boolean; scans: boolean };
  have: { sorting: boolean; scans: boolean }; error: ModelError | null;
  pull: { which: 'sorting' | 'scans'; state: 'pulling' | 'stopped'; done_bytes: number | null; total_bytes: number | null } | null;
  /** A change of where going on the manager: Ollama's image downloading (bytes once Docker says a size), then the start. */
  changing: { where: 'docker' | 'app' | null; stage: 'downloading' | 'starting'; done_bytes: number | null; total_bytes: number | null } | null;
};

// Ask on this computer (src/steward_manager/ask.py).
export type AskPhase = 'off' | 'downloading' | 'checking' | 'starting' | 'name_check' | 'key' | 'pair' | 'on' | 'turning_off';
export type AskError = 'not_own' | 'needs_memory' | 'offline' | 'disk_full' | 'not_signed' | 'unchecked' | 'compose' | 'no_answer' | 'busy';
export type AskProgress = {
  phase: AskPhase; error: AskError | null; download: [number, number]; kept: boolean; key: boolean; paired: boolean;
  code: string | null; code_seconds: number | null; code_gone?: boolean;
  key_note: 'unchecked' | 'cap_spent' | 'billing' | 'config' | 'refused_kept' | 'refused_held' | null;
  memory_gb: number | null; host: 'windows' | 'mac' | 'linux';    // Docker's memory and the kind of computer, for the memory message
};

// Restore on a new computer (src/steward_manager/restore_new.py): the folder bound read-only, and Steward's own account.
export type RestoreNewStatus = {
  people: boolean; state: 'none' | 'waiting' | 'done' | 'failed'; refused: string | null; folder: boolean; runs: number; newest: string | null;
  journal: boolean;            // a swap was cut off and its journal is there: what the manager's finish resumes
};
/** What a Steward that isn't running says of a restore, asked of a runner; null when it runs or can't be told. */
export type RestoreDown = { status: RestoreNewStatus | null };
export type RestoreFinish = { outcome: 'finished' | 'nothing' | 'refused'; refused: string | null };
export type RestoreFromView = {
  folder: string | null; suggested: string | null; kind: 'windows' | 'mac' | 'linux' | 'unknown'; can: boolean; why: string | null;
  status: RestoreNewStatus | null; running: boolean;
};
