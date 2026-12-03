import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ResetPassword } from './ResetPassword';

const PEOPLE = [{ username: 'alex', display_name: 'Alex', person: 'Person 1' }, { username: 'kit', display_name: 'Kit', person: 'Person 2' }];
const STRONG = 'a long and unusual phrase 42';
afterEach(() => vi.unstubAllGlobals());

/** The manager's answers by path; a reset answers `reset`. */
function world(reset: { status: number; body: object } = { status: 200, body: { done: true } }) {
  const f = vi.fn(async (path: string, _init?: RequestInit) => {
    if (path === '/api/members') return new Response(JSON.stringify(PEOPLE), { status: 200 });
    return new Response(JSON.stringify(reset.body), { status: reset.status });
  });
  vi.stubGlobal('fetch', f);
  return f;
}
const fields = () => [screen.getByLabelText('New password'), screen.getByLabelText('New password again')] as HTMLInputElement[];

async function fill(name: string, pw: string, again = pw) {
  fireEvent.change(await screen.findByLabelText('Whose password'), { target: { value: name } });
  const [a, b] = fields();
  fireEvent.change(a!, { target: { value: pw } });
  fireEvent.change(b!, { target: { value: again } });
}

describe('Reset a password', () => {
  it('lists the household and resets after the confirm, saying what it does first', async () => {
    const f = world();
    render(<ResetPassword onBack={() => {}} />);
    expect(screen.getByRole('heading', { level: 1, name: 'Reset a password' })).toBeInTheDocument();
    const select = await screen.findByLabelText('Whose password');
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual(['Alex (alex)', 'Kit (kit)']);
    expect(screen.getByText('This signs them out everywhere and removes their passkeys.')).toBeInTheDocument();

    await fill('kit', STRONG);
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText("Reset Kit's password? This can't be undone.")).toBeInTheDocument();
    expect(f.mock.calls.some((c) => c[0] === '/api/reset-password')).toBe(false);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Reset password' }));

    expect(await screen.findByText('Kit can sign in with the new password.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Steward' })).toHaveAttribute('href', 'http://localhost:8420');
    const sent = f.mock.calls.find((c) => c[0] === '/api/reset-password')!;
    expect(sent[1]).toEqual(expect.objectContaining({ method: 'POST', body: JSON.stringify({ username: 'kit', password: STRONG }) }));
    expect(f.mock.calls.map((c) => c[0])).toEqual(['/api/members', '/api/reset-password']);   // no list check asked of a Steward that isn't here
  });

  it("does not send two passwords that differ", async () => {
    const f = world();
    render(<ResetPassword onBack={() => {}} />);
    await fill('kit', STRONG, 'something else');
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(f.mock.calls.some((c) => c[0] === '/api/reset-password')).toBe(false);
  });

  it("shows Steward's sentence on the field for a weak password and keeps nothing after", async () => {
    world({ status: 422, body: { error: 'weak', message: 'That password is too easy to guess.' } });
    const { container } = render(<ResetPassword onBack={() => {}} />);
    await fill('kit', 'password123');
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reset password' }));
    const field = await screen.findByText('That password is too easy to guess.');
    expect(fields()[0]).toHaveAccessibleDescription(/too easy to guess/);
    expect(field).toBeInTheDocument();
    expect(fields().map((i) => i.value)).toEqual(['', '']);
    expect(container.textContent).not.toContain('password123');
  });

  it('says so when the person is gone, and when Steward could not do it', async () => {
    world({ status: 404, body: { error: 'no_user' } });
    const first = render(<ResetPassword onBack={() => {}} />);
    await fill('kit', STRONG);
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reset password' }));
    expect(await screen.findByText('That person is no longer in the household.')).toBeInTheDocument();
    expect(fields().map((i) => i.value)).toEqual(['', '']);
    first.unmount();

    world({ status: 502, body: { error: 'failed' } });
    render(<ResetPassword onBack={() => {}} />);
    await fill('kit', STRONG);
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reset password' }));
    expect(await screen.findByText("Steward couldn't reset that password. Nothing changed.")).toBeInTheDocument();
  });

  it('clears both fields when it is done and when the screen closes', async () => {
    world();
    const back = vi.fn();
    const { container } = render(<ResetPassword onBack={back} />);
    await fill('kit', STRONG);
    fireEvent.click(screen.getByRole('button', { name: 'Reset password' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reset password' }));
    await screen.findByText('Kit can sign in with the new password.');
    expect(fields().map((i) => i.value)).toEqual(['', '']);
    expect(container.textContent).not.toContain(STRONG);

    fireEvent.change(fields()[0]!, { target: { value: STRONG } });
    fireEvent.click(screen.getByRole('button', { name: 'Back to Steward' }));
    expect(back).toHaveBeenCalledTimes(1);
    expect(fields().map((i) => i.value)).toEqual(['', '']);
  });
});
