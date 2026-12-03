import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Installed } from './Installed';

const noUpdate = () => {};
/** The paths and methods asked of the manager, leaving out the update poll every Installed makes. */
const asked = (f: { mock: { calls: unknown[][] } }) => f.mock.calls.filter((c) => c[0] !== '/api/update').map((c) => c[0]);

afterEach(() => vi.unstubAllGlobals());

describe('Steward, found on a later paste', () => {
  it('offers Open Steward, Check this computer, and Stop or Start again', async () => {
    const f = vi.fn(async (..._args: [string, RequestInit]) => new Response('{}', { status: 202 }));
    vi.stubGlobal('fetch', f);
    const check = vi.fn();
    const start = vi.fn();
    render(<Installed running onCheck={check} onStart={start} onUpdate={noUpdate} />);
    expect(screen.getByText('On this computer')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
    expect(screen.getByText('Steward is running.')).toBeInTheDocument();
    const open = screen.getByRole('link', { name: 'Open Steward' });
    expect(open).toHaveAttribute('href', 'http://localhost:8420');
    expect(open).toHaveAttribute('target', '_blank');
    fireEvent.click(screen.getByRole('button', { name: 'Check this computer' }));
    expect(check).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Stop Steward' }));
    expect(await screen.findByText('Steward is stopped.')).toBeInTheDocument();
    expect(f).toHaveBeenCalledWith('/api/stop', expect.objectContaining({ method: 'POST' }));
    expect(screen.queryByRole('link', { name: 'Open Steward' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Start again' }));
    await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(1));
    expect(asked(f)).toEqual(['/api/stop', '/api/start']);
  });

  it('opens stopped when Steward is not running', () => {
    render(<Installed running={false} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.getByText('Steward is stopped.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start again' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open Steward' })).toBeNull();
  });

  // A restore on a new computer that Steward's own start left half done keeps Steward down (private #219).
  const down = (status: unknown) => {
    const f = vi.fn(async (path: string, _init?: RequestInit) => new Response(JSON.stringify(path === '/api/restore-from/down' ? { status } : {}), { status: 200 }));
    vi.stubGlobal('fetch', f);
    return f;
  };
  const HALTED = { people: true, state: 'failed', refused: 'stuck', folder: false, runs: 0, newest: null, journal: true };

  it('opened on a stopped Steward whose restore stopped partway, it says so and leads to Restore from a backup', async () => {
    const f = down(HALTED);
    const restore = vi.fn();
    render(<Installed running={false} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onRestore={restore} />);
    expect(await screen.findByText("A restore from a backup stopped partway, so Steward can't start.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Restore from a backup' }));
    expect(restore).toHaveBeenCalledTimes(1);
    expect(asked(f)).toEqual(['/api/restore-from/down']);
  });

  it('opened on a Steward that keeps stopping with a folder of backups bound, it says so and leads to Restore from a backup', async () => {
    down({ ...HALTED, refused: 'restarting' });
    const restore = vi.fn();
    render(<Installed running={false} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onRestore={restore} />);
    expect(await screen.findByText('Steward keeps stopping to finish a restore.')).toBeInTheDocument();
    expect(screen.queryByText(/stopped partway/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Restore from a backup' }));
    expect(restore).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['stopped with no restore half done', { ...HALTED, people: false, state: 'none', refused: null }],
    ['stopped after a restore that was only refused', { ...HALTED, people: false, refused: 'wrong_key' }],
    ['stopped with nothing a runner could say', null],
  ])('says nothing of a restore when %s', async (_name, status) => {
    const f = down(status);
    render(<Installed running={false} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onRestore={() => {}} />);
    await vi.waitFor(() => expect(asked(f)).toEqual(['/api/restore-from/down']));
    expect(screen.queryByRole('button', { name: 'Restore from a backup' })).toBeNull();
    expect(screen.queryByText(/stopped partway/)).toBeNull();
  });

  it('asks no runner while Steward runs, after Stop was pressed here, or for an install it only manages', async () => {
    const f = down(HALTED);
    const { unmount } = render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onRestore={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Stop Steward' }));
    expect(await screen.findByText('Steward is stopped.')).toBeInTheDocument();
    unmount();
    render(<Installed running={false} adopted adoptedName="steward-steward-1" onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onRestore={() => {}} />);
    // Each Installed asks for the update state as it mounts, in the same pass a runner would be asked in.
    await vi.waitFor(() => expect(f.mock.calls.filter((c) => c[0] === '/api/update')).toHaveLength(2));
    expect(asked(f)).toEqual(['/api/stop']);
  });

  it('names both releases when this window is from another one, and still offers Stop and Start again', async () => {
    const f = vi.fn(async (..._args: [string, RequestInit]) => new Response('{}', { status: 202 }));
    vi.stubGlobal('fetch', f);
    const start = vi.fn();
    render(<Installed running tag="v0.2.1" ownTag="v0.2.0" onCheck={() => {}} onStart={start} onUpdate={noUpdate} />);
    expect(screen.getByText('Steward 0.2.0 is installed. This window is from 0.2.1.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop Steward' }));
    expect(await screen.findByText('Steward is stopped.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Start again' }));
    await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(1));
    expect(asked(f)).toEqual(['/api/stop', '/api/start']);
  });

  it('says nothing of releases when they match', () => {
    render(<Installed running={false} tag="v0.2.0" ownTag="v0.2.0" onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByText(/is installed\. This window is from/)).toBeNull();
  });

  it('turns the check off and on, and says what it sends', async () => {
    const state = { enabled: true, checking: false, by_hand: false, notice: null };
    const f = vi.fn(async (path: string, _init?: RequestInit) => new Response(JSON.stringify(path === '/api/update' ? state : {}), { status: 200 }));
    vi.stubGlobal('fetch', f);
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    const box = await screen.findByRole('switch', { name: 'Check for new versions' });
    expect(box).toBeChecked();
    expect(screen.getByText(/Once a day, ask/)).toHaveTextContent('Once a day, ask ghcr.io whether a newer Steward is out. Nothing about you or this computer is sent.');
    expect(screen.getByRole('link', { name: 'ghcr.io' })).toHaveAttribute('href', 'https://github.com/features/packages');
    fireEvent.click(box);
    await vi.waitFor(() => expect(box).not.toBeChecked());
    expect(f).toHaveBeenCalledWith('/api/settings', expect.objectContaining({ method: 'PUT', body: JSON.stringify({ update_check: false }) }));
    fireEvent.click(box);
    await vi.waitFor(() => expect(box).toBeChecked());
    expect(f).toHaveBeenLastCalledWith('/api/settings', expect.objectContaining({ body: JSON.stringify({ update_check: true }) }));
  });

  it('offers Backups and Reset a password only when the install can do them', () => {
    const { rerender } = render(<Installed running caps={[]} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onBackups={() => {}} onReset={() => {}} />);
    expect(screen.queryByRole('button', { name: 'Backups' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reset a password' })).toBeNull();
    expect(screen.getByText("This install's version doesn't have these buttons yet. Updating it brings them.")).toBeInTheDocument();
    const caps = ['paths', 'backups', 'restore', 'remove-kept', 'reset-password-stdin', 'people-json'];
    rerender(<Installed running caps={caps} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onBackups={() => {}} onReset={() => {}} />);
    expect(screen.getByRole('button', { name: 'Backups' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reset a password' })).toBeInTheDocument();
    expect(screen.queryByText(/doesn't have these buttons yet/)).toBeNull();
  });

  it('an adopted install offers Stop managing it here, with Undo, and no Stop or Start', async () => {
    const f = vi.fn(async (..._a: [string, RequestInit?]) => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', f);
    render(<Installed running adopted adoptedName="steward-steward-1" onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.getByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
    expect(screen.getByText('Managed here as it is.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop Steward' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Start again' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Stop managing it here' }));
    expect(await screen.findByText('This window no longer manages it. Nothing about it changed.')).toBeInTheDocument();
    expect(f).toHaveBeenCalledWith('/api/adopt', expect.objectContaining({ method: 'DELETE' }));
    expect(screen.queryByText('Managed here as it is.')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText('Managed here as it is.')).toBeInTheDocument();
    expect(f).toHaveBeenCalledWith('/api/adopt', expect.objectContaining({ method: 'POST', body: JSON.stringify({ name: 'steward-steward-1' }) }));
  });

  it('an install of its own has no Stop managing', () => {
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByRole('button', { name: 'Stop managing it here' })).toBeNull();
    expect(screen.queryByText('Managed here as it is.')).toBeNull();
  });

  it('does not call a stopped install old: its buttons are unknown, not missing', () => {
    render(<Installed running={false} caps={[]} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} onBackups={() => {}} onReset={() => {}} />);
    expect(screen.queryByText(/doesn't have these buttons yet/)).toBeNull();
  });

  it('puts the notice first, and updates to the version it names', async () => {
    const state = { enabled: true, checking: false, by_hand: false, notice: { version: '0.3.0', notes_url: 'https://example.test/notes' } };
    const f = vi.fn(async (_path: string, _init?: RequestInit) => new Response(JSON.stringify(state), { status: 200 }));
    vi.stubGlobal('fetch', f);
    const update = vi.fn();
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={update} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Update' }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledWith('0.3.0'));
    expect(f).toHaveBeenCalledWith('/api/update', expect.objectContaining({ method: 'POST', body: JSON.stringify({ version: '0.3.0' }) }));
    const order = [screen.getByText('Steward 0.3.0 is out.'), screen.getByRole('link', { name: 'Open Steward' })];
    expect(order[0]!.compareDocumentPosition(order[1]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('has a phone row: off, a button to the Phone screen; on, the address, the code and Turn phone access off', () => {
    const phone = vi.fn();
    const off = render(<Installed running phone={{ on: false, address: null }} onPhone={phone} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    fireEvent.click(screen.getByRole('button', { name: 'Reach it from your phone' }));
    expect(phone).toHaveBeenLastCalledWith(false);
    off.unmount();
    render(<Installed running phone={{ on: true, address: 'https://steward.tail1234.ts.net' }} onPhone={phone} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.getByText('https://steward.tail1234.ts.net')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show the code' }));
    expect(phone).toHaveBeenLastCalledWith(false);
    fireEvent.click(screen.getByRole('button', { name: 'Turn phone access off' }));
    expect(phone).toHaveBeenLastCalledWith(true);
  });

  it('shows the Ask row for an install the window made, and none for an adopted one', () => {
    const ask = vi.fn();
    const props = { running: true, onAsk: ask, onCheck: () => {}, onStart: () => {}, onUpdate: noUpdate };
    const off = render(<Installed {...props} ask={{ on: false, kept: false, ready: false }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    expect(ask).toHaveBeenLastCalledWith(false);
    off.unmount();
    const on = render(<Installed {...props} ask={{ on: true, kept: false, ready: true }} />);
    expect(screen.getByText('Ask is on.')).toBeInTheDocument();
    expect(on.container.querySelectorAll('.scene__puff')).toHaveLength(3);
    expect(screen.queryByRole('button', { name: 'Ask' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Open Ask' }));
    expect(ask).toHaveBeenLastCalledWith(false);
    fireEvent.click(screen.getByRole('button', { name: 'Turn Ask off' }));
    expect(ask).toHaveBeenLastCalledWith(true);
    on.unmount();
    const kept = render(<Installed {...props} ask={{ on: false, kept: true, ready: false }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Turn it on again' }));
    expect(ask).toHaveBeenLastCalledWith(false);
    kept.unmount();
    render(<Installed {...props} adopted adoptedName="steward-steward-1" ask={{ on: false, kept: false, ready: false }} />);
    expect(screen.queryByRole('button', { name: 'Ask' })).toBeNull();
    expect(screen.queryByText('Ask is on.')).toBeNull();
    expect(screen.getByText(/This install's gateway is set in its own files\./)).toBeInTheDocument();      // its one line, and the guide
    expect(screen.getByRole('link', { name: 'The gateway guide' })).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/gateway.md');
  });

  it('opens Ask on the step that is next while it is turned on but not ready, with no smoke and no claim that it is on', () => {
    const ask = vi.fn();
    const { container } = render(<Installed running onAsk={ask} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} ask={{ on: true, kept: false, ready: false }} />);
    expect(screen.getByText("Ask isn't ready yet.")).toBeInTheDocument();
    expect(screen.queryByText('Ask is on.')).toBeNull();
    expect(container.querySelector('.scene__puff')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Open Ask' }));
    expect(ask).toHaveBeenLastCalledWith(false);
    fireEvent.click(screen.getByRole('button', { name: 'Turn Ask off' }));
    expect(ask).toHaveBeenLastCalledWith(true);
  });

  it('has no Ask row from a window that does not know about it', () => {
    render(<Installed running onAsk={() => {}} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByRole('button', { name: 'Ask' })).toBeNull();
  });

  it('has no phone row on an install this window only manages, or from a window that does not know about it', () => {
    const adopted = render(<Installed running adopted adoptedName="steward-steward-1" phone={{ on: false, address: null }} onPhone={() => {}} onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByRole('button', { name: 'Reach it from your phone' })).toBeNull();
    adopted.unmount();
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByRole('button', { name: 'Reach it from your phone' })).toBeNull();
  });

  it('on Docker Desktop it says where the sign-in setting is, with Docker Desktop linked in a new tab', () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200 })));
    render(<Installed running desktop onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.getByText(/Steward runs while/).textContent).toBe('Steward runs while Docker Desktop does. To start it with your computer, turn on Start Docker Desktop when you sign in to your computer, in its Settings, under General.');
    const link = screen.getByRole('link', { name: 'Docker Desktop' });
    expect(link).toHaveAttribute('href', 'https://docs.docker.com/desktop/settings-and-maintenance/settings/');
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('on a Linux engine it says nothing about Docker Desktop', () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200 })));
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByText(/Steward runs while/)).toBeNull();
  });

  it('says the books are inside Docker Desktop and links what to do before resetting it', () => {
    render(<Installed running desktop onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.getByText(/^Steward keeps your books inside Docker Desktop\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Before you reset or remove Docker Desktop' }))
      .toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/remove.md');
  });

  it('says nothing about Docker Desktop on an install that does not run on it', () => {
    render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(screen.queryByText(/inside Docker Desktop/)).toBeNull();
    expect(screen.queryByRole('link', { name: 'Before you reset or remove Docker Desktop' })).toBeNull();
  });

  it('says Steward runs while you are signed in, on Windows only', async () => {
    const ua = vi.spyOn(navigator, 'userAgent', 'get');
    ua.mockReturnValue('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)');
    const mac = render(<Installed running desktop onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    await vi.waitFor(() => expect(ua).toHaveBeenCalled());
    expect(screen.queryByText(/signed in to this computer/)).toBeNull();
    mac.unmount();
    ua.mockReturnValue('Mozilla/5.0 (Windows NT 10.0; Win64; x64)');
    render(<Installed running desktop onCheck={() => {}} onStart={() => {}} onUpdate={noUpdate} />);
    expect(await screen.findByText(/^Steward runs while you are signed in to this computer\./)).toBeInTheDocument();
    ua.mockRestore();
  });
});
