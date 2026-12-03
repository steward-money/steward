import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AskProgress } from '../api';
import { ASK_ERRORS, GATEWAY_GUIDE, KEY_ERRORS } from '../copy';
import { Ask } from './Ask';

afterEach(() => vi.unstubAllGlobals());

const KEY = 'test-key-' + 'A1b2'.repeat(12);
const CODE = 'K7M-4QX';
const view = (over: Partial<AskProgress> = {}): AskProgress => ({
  phase: 'off', error: null, download: [0, 0], kept: false, key: false, paired: false, code: null, code_seconds: null, key_note: null, memory_gb: 8, host: 'windows', ...over,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The manager's Ask routes: GET /api/ask answers `now`, which a test moves on; every write is noted with its body. */
function world(start: AskProgress) {
  const w = {
    now: start, writes: [] as [string, string, unknown][], after: {} as Record<string, AskProgress>,
    answers: {} as Record<string, [number, unknown]>,
  };
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (method === 'GET') return path === '/api/ask' ? json(w.now) : json({}, 404);
    w.writes.push([method, path, init?.body ? JSON.parse(init.body as string) : null]);
    const key = `${method} ${path}`;
    if (w.after[key]) w.now = w.after[key];
    const [status, body] = w.answers[key] ?? [method === 'POST' && path !== '/api/ask/key' && path !== '/api/ask/code' ? 202 : 200, {}];
    return json(body, status);
  });
  vi.stubGlobal('fetch', f);
  return { w, f };
}
const show = (props: Partial<React.ComponentProps<typeof Ask>> = {}) => render(<Ask pollMs={5} slowPollMs={5} onClose={() => {}} {...props} />);
const keyInput = () => screen.getByLabelText('Claude API key') as HTMLInputElement;

describe('Ask, before anything downloads', () => {
  it('says what Ask takes, the one restart, and links Anthropic', async () => {
    const { w } = world(view());
    show();
    expect(await screen.findByRole('heading', { level: 1, name: 'Ask' })).toBeInTheDocument();
    expect(screen.getByText('On this computer')).toBeInTheDocument();
    expect(await screen.findByText(/A gateway on this computer hides names before anything is sent\./)).toBeInTheDocument();
    expect(screen.getByText('What it takes')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      "About 2 cents a question at Claude's prices, with a $10 a month cap you can change.",
      'Two downloads: the gateway, then its name check, about 1.5 GB.',
      '6 GB of memory for Docker.',
      'A Claude API key from Anthropic.',
    ]);
    expect(screen.getByRole('link', { name: 'Anthropic' })).toHaveAttribute('href', 'https://console.anthropic.com/settings/keys');
    expect(screen.getByText('Steward restarts once to find its gateway.')).toBeInTheDocument();
    expect(w.writes).toEqual([]);                                   // nothing starts until Add Ask
    fireEvent.click(screen.getByRole('button', { name: 'Add Ask' }));
    await vi.waitFor(() => expect(w.writes).toEqual([['POST', '/api/ask/on', null]]));
  });

  it('says how much memory Docker has, what Ask needs, and where to raise it on Windows', async () => {
    world(view({ error: 'needs_memory', memory_gb: 3.9, host: 'windows' }));
    show();
    expect(await screen.findByText('Docker has 3.9 GB here; Ask needs 6.')).toBeInTheDocument();
    expect(screen.getByText(/Docker gets half of this computer's memory unless that was changed/)).toHaveTextContent(
      "so a computer with less than 12 GB can't run Ask. With more, raise it in WSL Settings, under Memory and processor.");
    expect(screen.getByRole('link', { name: 'WSL Settings' })).toHaveAttribute('href', 'https://learn.microsoft.com/windows/wsl/wsl-config');
    expect(screen.queryByRole('button', { name: 'Add Ask' })).toBeNull();
  });

  it('says where to raise it on a Mac', async () => {
    world(view({ error: 'needs_memory', memory_gb: 4, host: 'mac' }));
    show();
    expect(await screen.findByText('Docker has 4 GB here; Ask needs 6.')).toBeInTheDocument();
    expect(screen.getByText("Raise it in Docker Desktop's Settings, under Resources.")).toBeInTheDocument();
  });

  it('says a computer on Linux does not have the memory, and offers nothing to download', async () => {
    world(view({ error: 'needs_memory', memory_gb: 2, host: 'linux' }));
    show();
    expect(await screen.findByText("This computer doesn't have the memory for Ask.")).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add Ask' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it('says how to get a key and credits before the key field', async () => {
    world(view({ phase: 'key', download: [1, 1] }));
    show();
    const link = await screen.findByRole('link', { name: 'add credits' });
    expect(link.parentElement).toHaveTextContent("New to Anthropic's API? Make a Console account and add credits before you make a key.");
    expect(link).toHaveAttribute('href', 'https://console.anthropic.com/settings/billing');
    expect(screen.getAllByText(/Paste it here/).length).toBeGreaterThan(0);
  });

  it('says a saved key has no credits yet, with where to add them', async () => {
    world(view({ phase: 'pair', key_note: 'billing', download: [1, 1] }));
    show();
    expect(await screen.findByText(/Saved\. Anthropic says this account has no credits yet\./)).toHaveTextContent(
      'Saved. Anthropic says this account has no credits yet. Add some, then Ask can answer.');
    expect(screen.getByRole('link', { name: 'Add some' })).toHaveAttribute('href', 'https://console.anthropic.com/settings/billing');
    expect(screen.queryByText(/didn't answer just now/)).toBeNull();
  });

  it.each(['disk_full', 'unchecked'] as const)('says the words for %s', async (error) => {
    world(view({ error }));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(ASK_ERRORS[error]);
  });

  it.each((Object.keys(ASK_ERRORS) as (keyof typeof ASK_ERRORS)[]).filter((e) => e !== 'not_own' && e !== 'needs_memory'))('says the words for %s, with Try again', async (error) => {
    const { w } = world(view({ error }));
    show();
    expect(await screen.findByText(ASK_ERRORS[error])).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await vi.waitFor(() => expect(w.writes).toEqual([['POST', '/api/ask/on', null]]));
  });

  it('an adopted install gets one line and the guide', async () => {
    world(view({ error: 'not_own' }));
    show();
    expect(await screen.findByText("This install's gateway is set in its own files.")).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'The gateway guide' })).toHaveAttribute('href', GATEWAY_GUIDE);
    expect(screen.queryByRole('button', { name: 'Add Ask' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(screen.queryByText('What it takes')).toBeNull();
  });
});

describe('Ask, turning on', () => {
  it('ticks no step on Add Ask before it is done: the first turn-on starts at the download', async () => {
    const { w, f } = world(view());
    w.answers['POST /api/ask/on'] = [202, { phase: 'downloading' }];
    show();
    const add = await screen.findByRole('button', { name: 'Add Ask' });
    const real = f.getMockImplementation()!;
    f.mockImplementation(async (path: string, init?: RequestInit) =>
      ((init?.method ?? 'GET') === 'GET' ? new Promise<Response>(() => {}) : real(path, init)));   // the next look hasn't landed
    fireEvent.click(add);
    expect(await screen.findByText(/^Downloading the gateway/)).toBeInTheDocument();
    expect(screen.queryByText(/^Downloaded the gateway/)).toBeNull();
    expect(screen.queryByText("Checked: signed by Steward's release build")).toBeNull();
  });

  it('keeps each line once done: downloaded, checked, started, the name check', async () => {
    world(view({ phase: 'key', download: [130_000_000, 130_000_000] }));
    show();
    expect(await screen.findByText('Downloaded the gateway, 130 MB')).toBeInTheDocument();
    expect(screen.getByText("Checked: signed by Steward's release build")).toBeInTheDocument();
    expect(screen.getByText('The gateway is running')).toBeInTheDocument();
    expect(screen.getByText('The name check is ready')).toBeInTheDocument();
    expect(screen.queryByText('What it takes')).toBeNull();
  });

  it('shows the download as it runs, then moves on as the manager does', async () => {
    const { w } = world(view({ phase: 'downloading', download: [40_000_000, 130_000_000] }));
    show();
    expect(await screen.findByText('Downloading the gateway, 40 of 130 MB')).toBeInTheDocument();
    w.now = view({ phase: 'starting' });
    expect(await screen.findByText('Starting the gateway')).toBeInTheDocument();
    w.now = view({ phase: 'name_check' });
    expect(await screen.findByText('Getting the name check ready. This download happens once.')).toBeInTheDocument();
    w.now = view({ phase: 'key' });
    expect(await screen.findByText('The name check is ready')).toBeInTheDocument();
  });
});

describe('Ask, the key', () => {
  /** A browser that masks a text field with -webkit-text-security (Chrome, Edge, Safari), or one that doesn't. */
  const masking = (yes: boolean) => vi.stubGlobal('CSS', { supports: (p: string, v?: string) => yes && p === '-webkit-text-security' && v === 'disc' });
  const ready = () => { masking(true); return world(view({ phase: 'key' })); };
  const save = (key = KEY) => {
    fireEvent.change(keyInput(), { target: { value: `  ${key}\n` } });
    fireEvent.click(screen.getByRole('button', { name: 'Save the key' }));
  };

  it('takes the key in a masked text field inside a form that never navigates, and clears it whether it was saved or refused', async () => {
    const { w } = ready();
    w.answers['POST /api/ask/key'] = [200, { saved: true, checked: true }];
    show();
    await screen.findByLabelText('Claude API key');
    // A browser offers to save a password field: this one is a text field, and no field here is a password or has a password autocomplete.
    expect(keyInput()).toHaveAttribute('type', 'text');
    expect(document.querySelector('input[type="password"]')).toBeNull();
    for (const token of ['current-password', 'new-password']) expect(keyInput().getAttribute('autocomplete') ?? '').not.toContain(token);
    const form = keyInput().closest('form')!;
    expect(form).not.toBeNull();
    expect(form).toHaveAttribute('autocomplete', 'off');
    expect(form).not.toHaveAttribute('action');
    expect(form).not.toHaveAttribute('method');
    for (const a of ['data-1p-ignore', 'data-lpignore', 'data-bwignore']) expect(keyInput()).toHaveAttribute(a);
    expect(keyInput()).toHaveClass('manager-masked');
    expect(keyInput()).toHaveAttribute('autocomplete', 'off');
    expect(keyInput()).toHaveAttribute('spellcheck', 'false');
    expect(keyInput()).toHaveAttribute('autocapitalize', 'off');
    expect(keyInput()).toHaveAttribute('autocorrect', 'off');
    expect(screen.getByText('Paste it here. It goes straight to the gateway on this computer. Steward and this window keep no copy.')).toBeInTheDocument();
    expect(screen.getByText('Saving it sends one empty request to Anthropic to check the key.')).toBeInTheDocument();
    fireEvent.change(keyInput(), { target: { value: `  ${KEY}\n` } });
    expect(fireEvent.submit(form)).toBe(false);      // preventDefault was called: the page doesn't navigate
    await vi.waitFor(() => expect(w.writes).toEqual([['POST', '/api/ask/key', { key: KEY }]]));      // trimmed
    await vi.waitFor(() => expect(keyInput().value).toBe(''));
    expect(document.body.innerHTML).not.toContain(KEY);

    w.answers['POST /api/ask/key'] = [422, { error: 'refused' }];
    save();
    expect(await screen.findByText("Anthropic refused that key, so it wasn't kept.")).toBeInTheDocument();
    await vi.waitFor(() => expect(keyInput().value).toBe(''));
    expect(document.body.innerHTML).not.toContain(KEY);
  });

  it('keeps keyboards and password managers from learning the key', async () => {
    ready();
    show();
    await screen.findByLabelText('Claude API key');
    expect(keyInput()).toHaveAttribute('data-form-type', 'other');
    expect(keyInput()).toHaveAttribute('data-1p-ignore');
    expect(keyInput()).toHaveAttribute('data-lpignore', 'true');
    expect(keyInput()).toHaveAttribute('data-bwignore');
    expect(keyInput()).toHaveAttribute('autocomplete', 'off');
    expect(keyInput()).toHaveAttribute('autocorrect', 'off');
    expect(keyInput()).toHaveAttribute('spellcheck', 'false');
  });

  it("where the browser can't mask the field, says the key shows, with no Show the key, and keeps it a text field", async () => {
    world(view({ phase: 'key' }));
    masking(false);
    show();
    await screen.findByLabelText('Claude API key');
    expect(keyInput()).not.toHaveClass('manager-masked');
    expect(screen.queryByRole('checkbox', { name: 'Show the key' })).toBeNull();
    const line = screen.getByText('Your key shows as you type.');
    expect(keyInput().getAttribute('aria-describedby')?.split(' ')).toContain(line.id);
    expect(keyInput()).toHaveAttribute('type', 'text');
    expect(keyInput().closest('form')).not.toBeNull();
    expect(keyInput()).toHaveAttribute('data-form-type', 'other');
    expect(keyInput()).toHaveAttribute('data-1p-ignore');
  });

  it('where the browser masks the field, offers Show the key and says nothing of it showing', async () => {
    ready();
    show();
    await screen.findByLabelText('Claude API key');
    expect(keyInput()).toHaveClass('manager-masked');
    expect(screen.getByRole('checkbox', { name: 'Show the key' })).toBeInTheDocument();
    expect(screen.queryByText('Your key shows as you type.')).toBeNull();
  });

  it('does not submit on an Enter that is composing text', async () => {
    const { w } = ready();
    show();
    await screen.findByLabelText('Claude API key');
    fireEvent.change(keyInput(), { target: { value: KEY } });
    const notPrevented = fireEvent.keyDown(keyInput(), { key: 'Enter', isComposing: true });
    expect(notPrevented).toBe(false);      // default stopped, so no implicit submit
    expect(fireEvent.keyDown(keyInput(), { key: 'Enter', keyCode: 229 })).toBe(false);   // Safari, just after composing
    expect(w.writes).toEqual([]);
  });

  it('clears the key when the field leaves the page', async () => {
    ready();
    const { unmount } = show();
    await screen.findByLabelText('Claude API key');
    const field = keyInput();
    fireEvent.change(field, { target: { value: KEY } });
    unmount();
    expect(field.value).toBe('');
  });

  it('saves the key when the form is submitted', async () => {
    const { w } = ready();
    w.answers['POST /api/ask/key'] = [200, { saved: true, checked: true }];
    show();
    await screen.findByLabelText('Claude API key');
    fireEvent.change(keyInput(), { target: { value: KEY } });
    fireEvent.submit(keyInput().closest('form')!);
    await vi.waitFor(() => expect(w.writes).toEqual([['POST', '/api/ask/key', { key: KEY }]]));
    await vi.waitFor(() => expect(keyInput().value).toBe(''));
  });

  it('shows the key while Show the key is ticked, and masks it again', async () => {
    ready();
    show();
    await screen.findByLabelText('Claude API key');
    const showIt = screen.getByRole('checkbox', { name: 'Show the key' });
    expect(showIt).not.toBeChecked();
    fireEvent.click(showIt);
    expect(keyInput()).not.toHaveClass('manager-masked');
    expect(keyInput()).toHaveAttribute('type', 'text');
    fireEvent.click(showIt);
    expect(keyInput()).toHaveClass('manager-masked');
  });

  it('never puts the key in browser storage', async () => {
    const { w } = ready();
    w.answers['POST /api/ask/key'] = [200, { saved: true, checked: true }];
    show();
    await screen.findByLabelText('Claude API key');
    fireEvent.change(keyInput(), { target: { value: KEY } });
    const held = () => [localStorage, sessionStorage].flatMap((s) => Object.keys(s).map((k) => `${k}=${s.getItem(k)}`)).join('\n');
    expect(held()).not.toContain(KEY);
    fireEvent.click(screen.getByRole('button', { name: 'Save the key' }));
    await vi.waitFor(() => expect(w.writes).toHaveLength(1));
    expect(held()).not.toContain(KEY);
  });

  it('clears the key when the screen closes', async () => {
    ready();
    const { unmount } = show();
    await screen.findByLabelText('Claude API key');
    const field = keyInput();
    fireEvent.change(field, { target: { value: KEY } });
    expect(field.value).toBe(KEY);
    unmount();
    expect(field.value).toBe('');
  });

  it.each(Object.entries({ bad_key: [422, 'bad_key'], refused: [422, 'refused'], not_ready: [409, 'not_ready'], failed: [502, 'failed'] } as const))(
    'says the words for %s on the field', async (name, [status, code]) => {
      const { w } = ready();
      w.answers['POST /api/ask/key'] = [status, { error: code }];
      show();
      await screen.findByLabelText('Claude API key');
      save();
      const words = KEY_ERRORS[name as keyof typeof KEY_ERRORS];
      expect(await screen.findByText(words)).toBeInTheDocument();
      expect(keyInput()).toHaveAccessibleDescription(expect.stringContaining(words));
      expect(keyInput()).toHaveAttribute('aria-invalid', 'true');
    });

  it('says a refused key the gateway kept, stays on the key step, and offers to remove it', async () => {
    const { w } = ready();
    w.answers['POST /api/ask/key'] = [502, { error: 'refused_kept' }];
    w.after['POST /api/ask/key'] = view({ phase: 'key', key: true, key_note: 'refused_kept' });
    show();
    await screen.findByLabelText('Claude API key');
    save();
    const words = "Anthropic refused that key, and the gateway couldn't remove it. Paste a key that works, or remove it.";
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Remove the Claude key' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show the code' })).toBeNull();
  });

  it('says a key saved while the month is spent is not checked yet', async () => {
    world(view({ phase: 'pair', key_note: 'cap_spent', download: [1, 1] }));
    show();
    expect(await screen.findByText("Saved. This month's cap is spent, so the key isn't checked yet.")).toBeInTheDocument();
    expect(screen.queryByText('The Claude key works')).toBeNull();
  });

  it('says an unchecked key was saved', async () => {
    world(view({ phase: 'pair', key_note: 'unchecked', download: [1, 1] }));
    show();
    expect(await screen.findByText("Saved. Anthropic didn't answer just now, so the key isn't checked yet.")).toBeInTheDocument();
    expect(screen.queryByText('The Claude key works')).toBeNull();
  });

  it('says the key works once it is checked', async () => {
    world(view({ phase: 'pair', key: true }));
    show();
    expect(await screen.findByText('The Claude key works')).toBeInTheDocument();
  });

  it("says a key saved while the gateway couldn't read its settings is not checked yet", async () => {
    world(view({ phase: 'pair', key: true, key_note: 'config', download: [1, 1] }));
    show();
    expect(await screen.findByText("Saved. The gateway's settings couldn't be read, so the key isn't checked yet.")).toBeInTheDocument();
    expect(screen.queryByText('The Claude key works')).toBeNull();
  });

  it('says a key found refused after a restart, stays on the key step, and offers to remove it', async () => {
    world(view({ phase: 'key', key: true, key_note: 'refused_held', download: [1, 1] }));
    show();
    expect(await screen.findByText('Anthropic refuses the key the gateway holds. Paste a key that works, or remove it.')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Remove the Claude key' })).toBeInTheDocument();
  });

  it("says when it isn't known whether the gateway took the key", async () => {
    const { w } = world(view({ phase: 'key', key: true, key_note: 'refused_kept', download: [1, 1] }));
    w.answers['POST /api/ask/key'] = [502, { error: 'unsure' }];
    show();
    await screen.findByLabelText('Claude API key');
    save();
    expect(await screen.findByText("The gateway's answer was cut off, so it isn't known whether it took this key. Paste it again.")).toBeInTheDocument();
  });
});

describe('Ask, the pairing code', () => {
  it('asks for a code, then shows it large with how long it lasts and where to type it, and its link carries no code', async () => {
    const { w } = world(view({ phase: 'pair', key: true }));
    w.after['POST /api/ask/code'] = view({ phase: 'pair', key: true, code: CODE, code_seconds: 540 });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Show the code' }));
    // Shown as it is typed, read out a character at a time: the shown code is hidden from screen readers and the
    // spoken form is text beside it, so the paragraph needs no aria-label (prohibited on a paragraph).
    const code = await screen.findByText(CODE);
    expect(code).toHaveAttribute('aria-hidden', 'true');
    const said = screen.getByText('K 7 M, 4 Q X');
    expect(said).toHaveClass('sr-only');
    const line = code.closest('p')!;
    expect(line).toContainElement(said);
    expect(line).not.toHaveAttribute('aria-label');
    expect(line.textContent).toBe(`${CODE}K 7 M, 4 Q X`);
    expect(screen.getByText('Type this code in Steward')).toBeInTheDocument();
    expect(screen.getByText('It works for 9 more minutes.')).toBeInTheDocument();
    expect(screen.getByText('In Steward, open Settings, then Get Steward ready, and type it under Ask.')).toBeInTheDocument();
    const open = screen.getByRole('link', { name: 'Open Steward' });
    expect(open).toHaveAttribute('href', 'http://localhost:8420');
    expect(open.getAttribute('href')).not.toContain('K7M');
    expect(w.writes).toEqual([['POST', '/api/ask/code', null]]);
    expect(screen.queryByRole('button', { name: 'Show the code' })).toBeNull();
  });

  it.each([[61, 'It works for 2 more minutes.'], [60, 'It works for 1 more minute.'], [1, 'It works for 1 more minute.']])(
    'rounds %i seconds up to whole minutes', async (seconds, line) => {
      world(view({ phase: 'pair', key: true, code: CODE, code_seconds: seconds }));
      show();
      expect(await screen.findByText(line)).toBeInTheDocument();
    });

  it('offers a new code when the old one stopped working', async () => {
    const { w } = world(view({ phase: 'pair', key: true, code: null, code_gone: true }));
    w.after['POST /api/ask/code'] = view({ phase: 'pair', key: true, code: 'M2P-9RT', code_seconds: 600 });
    show();
    expect(await screen.findByText('That code stopped working.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Get a new code' }));
    expect(await screen.findByText('M2P-9RT')).toBeInTheDocument();
    expect(screen.queryByText('That code stopped working.')).toBeNull();
    expect(w.writes).toEqual([['POST', '/api/ask/code', null]]);
  });
});

describe('Ask, on', () => {
  const on = () => view({ phase: 'on', key: true, paired: true, download: [1, 1] });

  it('says Ask is on, what to do next in Steward, and starts the chimney', async () => {
    world(on());
    const { container } = show();
    expect(await screen.findByText('Ask is on.')).toBeInTheDocument();
    expect(screen.getByText('Paired with Steward')).toBeInTheDocument();
    expect(screen.getByText("In Steward, turn on chat for your book under Settings, then Chat. It shows what Claude will and won't see first.")).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Steward' })).toHaveAttribute('href', 'http://localhost:8420');
    expect(container.querySelectorAll('.scene__puff')).toHaveLength(3);
  });

  it('has no smoke before Ask is on', async () => {
    world(view());
    const { container } = show();
    await screen.findByRole('button', { name: 'Add Ask' });
    expect(container.querySelector('.scene__chimney')).not.toBeNull();
    expect(container.querySelector('.scene__puff')).toBeNull();
  });

  it('opens the model screen from a button, once that screen is given', async () => {
    world(on());
    const model = vi.fn();
    show({ onModel: model });
    fireEvent.click(await screen.findByRole('button', { name: 'A model on this computer' }));
    expect(model).toHaveBeenCalledTimes(1);
  });

  it('turning off asks first, says what is kept, and offers to turn it on again', async () => {
    const { w } = world(on());
    w.after['POST /api/ask/off'] = view({ phase: 'turning_off', key: true, paired: true });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn Ask off' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText('Turn Ask off?')).toBeInTheDocument();
    expect(within(sheet).getByText('The gateway stops and Steward restarts once. The Claude key, the pairing and any model stay on this computer, so turning Ask on again needs no key or code. It downloads the gateway again only after an update, or if Docker removed it.')).toBeInTheDocument();
    expect(w.writes).toEqual([]);                                                // nothing is sent until the confirm
    fireEvent.click(within(sheet).getByRole('button', { name: 'Turn Ask off' }));
    await vi.waitFor(() => expect(w.writes).toEqual([['POST', '/api/ask/off', null]]));
    w.now = view({ phase: 'off', kept: true });
    expect(await screen.findByText('Ask is off. The Claude key, the pairing and any model are kept on this computer.')).toBeInTheDocument();
    expect(screen.queryByText('What it takes')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Turn it on again' }));
    await vi.waitFor(() => expect(w.writes.at(-1)).toEqual(['POST', '/api/ask/on', null]));
  });

  it('keeping it on closes the question and sends nothing', async () => {
    const { w } = world(on());
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn Ask off' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Keep it on' }));
    await vi.waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(w.writes).toEqual([]);
  });

  it.each(['name_check', 'key', 'pair'] as const)('offers to turn Ask off while it waits in %s, but not while it downloads', async (phase) => {
    const { w } = world(view({ phase }));
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn Ask off' }));
    expect(within(await screen.findByRole('dialog')).getByText('Turn Ask off?')).toBeInTheDocument();
    expect(w.writes).toEqual([]);
  });

  it('has no way to turn Ask off while it downloads', async () => {
    world(view({ phase: 'downloading', download: [1, 2] }));
    show();
    await screen.findByText(/Downloading the gateway/);
    expect(screen.queryByRole('button', { name: 'Turn Ask off' })).toBeNull();
  });

  it('drops the question about turning it off when it opens where Ask cannot turn off, so it never pops up later', async () => {
    const { w } = world(view({ phase: 'starting' }));
    show({ openOff: true });
    expect(await screen.findByText('Starting the gateway')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    w.now = view({ phase: 'pair', key: true });
    expect(await screen.findByRole('button', { name: 'Show the code' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    w.now = on();
    expect(await screen.findByText('Ask is on.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(w.writes).toEqual([]);
  });

  it('opens on the question about turning it off when asked to', async () => {
    world(on());
    show({ openOff: true });
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('removing the key asks first and says it cannot be undone here', async () => {
    const { w } = world(on());
    w.after['DELETE /api/ask/key'] = view({ phase: 'key', key: false, paired: true, download: [1, 1] });
    w.answers['DELETE /api/ask/key'] = [200, { removed: true }];
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove the Claude key' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText('Remove the Claude key?')).toBeInTheDocument();
    expect(within(sheet).getByText(/This can't be undone here\./)).toBeInTheDocument();
    expect(w.writes).toEqual([]);                                                // nothing is sent until the confirm
    fireEvent.click(within(sheet).getByRole('button', { name: 'Remove the Claude key' }));
    await vi.waitFor(() => expect(w.writes).toEqual([['DELETE', '/api/ask/key', null]]));
    expect(await screen.findByText('The Claude key is removed from this computer.')).toBeInTheDocument();
    expect(await screen.findByLabelText('Claude API key')).toBeInTheDocument();     // Ask waits for a key again
  });

  it('says the removal failed and leaves the key when the gateway could not do it', async () => {
    const { w } = world(on());
    w.answers['DELETE /api/ask/key'] = [502, { error: 'bad_answer' }];
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove the Claude key' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove the Claude key' }));
    await vi.waitFor(() => expect(w.writes).toHaveLength(1));
    expect(screen.queryByText('The Claude key is removed from this computer.')).toBeNull();
  });
});

describe('Ask, leaving', () => {
  it('has Back, which closes', async () => {
    world(view());
    const close = vi.fn();
    show({ onClose: close });
    fireEvent.click(await screen.findByRole('button', { name: 'Back' }));
    expect(close).toHaveBeenCalledTimes(1);
  });
});
