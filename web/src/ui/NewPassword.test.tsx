import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MATCHES, NO_MATCH, PASSWORD, PASSWORD_AGAIN, TOO_COMMON } from '../lib/copy';
import { callsTo, stubFetch } from '../test-utils';
import { NewPassword, newPasswordProblem } from './NewPassword';

afterEach(() => vi.unstubAllGlobals());

function Harness({ error, start = '', startAgain = '' }: { error?: string; start?: string; startAgain?: string }) {
  const [v, setV] = useState(start);
  const [a, setA] = useState(startAgain);
  return (
    <form onSubmit={(e) => e.preventDefault()}>
      <NewPassword value={v} again={a} onChange={setV} onAgainChange={setA} error={error} />
      <button type="submit">Go</button>
    </form>
  );
}

describe('NewPassword', () => {
  it('shows and hides each field on its own', () => {
    stubFetch({ 'POST /api/password-check': { common: false } });
    render(<Harness start="abc" startAgain="abc" />);
    const first = screen.getByLabelText(PASSWORD);
    const second = screen.getByLabelText(PASSWORD_AGAIN);
    expect(first).toHaveAttribute('type', 'password');
    const show = screen.getByRole('button', { name: 'Show password' });
    const showAgain = screen.getByRole('button', { name: 'Show password again' });
    expect(show).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(show);
    expect(first).toHaveAttribute('type', 'text');
    expect(second).toHaveAttribute('type', 'password');
    expect(show).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(showAgain);
    expect(second).toHaveAttribute('type', 'text');
    fireEvent.click(show);
    expect(first).toHaveAttribute('type', 'password');
  });

  it('says Matches only when both are the same and not empty', () => {
    stubFetch({ 'POST /api/password-check': { common: false } });
    render(<Harness />);
    expect(screen.queryByText(MATCHES)).toBeNull();
    fireEvent.change(screen.getByLabelText(PASSWORD), { target: { value: 'abc' } });
    expect(screen.queryByText(MATCHES)).toBeNull();
    fireEvent.change(screen.getByLabelText(PASSWORD_AGAIN), { target: { value: 'abd' } });
    expect(screen.queryByText(MATCHES)).toBeNull();
    fireEvent.change(screen.getByLabelText(PASSWORD_AGAIN), { target: { value: 'abc' } });
    expect(screen.getByText(MATCHES)).toBeInTheDocument();
  });

  it("shows the server's words on the first field when the password is common, and empties the meter", async () => {
    const f = stubFetch({ 'POST /api/password-check': { common: true } });
    const { container } = render(<Harness />);
    fireEvent.change(screen.getByLabelText(PASSWORD), { target: { value: 'a'.repeat(20) } });
    expect(container.querySelectorAll('.pace-meter i.on')).toHaveLength(3);
    expect(await screen.findByText(TOO_COMMON)).toBeInTheDocument();
    expect(container.querySelectorAll('.pace-meter i.on')).toHaveLength(0);
    expect(callsTo(f, 'POST', '/api/password-check')[0].body).toEqual({ password: 'a'.repeat(20) });
  });

  it('does not ask the server about a password under 12 characters', () => {
    const f = stubFetch({ 'POST /api/password-check': { common: false } });
    render(<Harness start="short" />);
    expect(callsTo(f, 'POST', '/api/password-check')).toHaveLength(0);
  });

  it('says the two do not match after a submit, and ties each error to its field', async () => {
    stubFetch({ 'POST /api/password-check': { common: false } });
    render(<Harness error="Server says no." start="a-long-enough-one" startAgain="a-long-enough-two" />);
    expect(screen.queryByText(NO_MATCH)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Go' }));
    const again = screen.getByLabelText(PASSWORD_AGAIN);
    expect(await screen.findByText(NO_MATCH)).toBeInTheDocument();
    expect(again).toHaveAttribute('aria-invalid', 'true');
    expect(document.getElementById(again.getAttribute('aria-describedby')!.split(' ').pop()!)).toHaveTextContent(NO_MATCH);
    const first = screen.getByLabelText(PASSWORD);
    expect(first).toHaveAttribute('aria-invalid', 'true');
    expect(first.getAttribute('aria-describedby')).toContain('-err');
    expect(screen.getByText('Server says no.')).toBeInTheDocument();
  });
});

describe('newPasswordProblem', () => {
  it('is mismatch only when the two differ', () => {
    expect(newPasswordProblem('abc', 'abd')).toBe('mismatch');
    expect(newPasswordProblem('abc', 'abc')).toBeNull();
    expect(newPasswordProblem('', '')).toBeNull();
  });
});
