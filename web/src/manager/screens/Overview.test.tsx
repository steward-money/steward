import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Overview } from './Overview';

afterEach(() => vi.unstubAllGlobals());

const rows = () => screen.getAllByRole('listitem').map((li) => [li.querySelector('b')?.textContent, li.querySelector('.manager-tl__pill')?.textContent ?? null]);

describe("Here's what happens", () => {
  it('lists six steps with phone access optional and Tailscale linked', () => {
    render(<Overview downloadBytes={130_400_000} onStarted={() => {}} />);
    expect(screen.getByText('Before you start')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: "Here's what happens" })).toBeInTheDocument();
    expect(screen.getByText('All on this computer.')).toBeInTheDocument();
    expect(rows()).toEqual([
      ['Download Steward', '130 MB'], ['Check this computer', null], ['Create your account', null],
      ['Save your spare key', null], ['Reach it from your phone', 'Optional'], ['Look around', 'Your pace'],
    ]);
    const small = screen.getByText(/^Steward runs here, not in the cloud\. Phone access uses/);
    expect(small).toHaveTextContent('Steward runs here, not in the cloud. Phone access uses Tailscale, free for personal use. Stop or skip at any point.');
    const link = screen.getByRole('link', { name: 'Tailscale' });
    expect(link).toHaveAttribute('href', 'https://tailscale.com');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('promises no minutes: no step shows a time, and the lead names none', () => {
    render(<Overview downloadBytes={130_400_000} onStarted={() => {}} />);
    expect(document.body.textContent).not.toMatch(/\bmin\b|minutes/);
  });

  it('says gigabytes from one up', () => {
    render(<Overview downloadBytes={1_240_000_000} onStarted={() => {}} />);
    expect(rows()[0]).toEqual(['Download Steward', '1.2 GB']);
  });

  it('leaves the size off when it is unknown', () => {
    render(<Overview downloadBytes={null} onStarted={() => {}} />);
    expect(rows()[0]).toEqual(['Download Steward', null]);
  });

  it('Start posts once and moves on', async () => {
    const f = vi.fn(async (..._args: [string, RequestInit]) => new Response('{}', { status: 202 }));
    vi.stubGlobal('fetch', f);
    const started = vi.fn();
    render(<Overview downloadBytes={null} onStarted={started} />);
    const start = screen.getByRole('button', { name: 'Start' });
    fireEvent.click(start);
    fireEvent.click(start);
    await vi.waitFor(() => expect(started).toHaveBeenCalledTimes(1));
    expect(f).toHaveBeenCalledTimes(1);
    expect(f.mock.calls[0]![0]).toBe('/api/start');
    expect(f.mock.calls[0]![1].method).toBe('POST');
  });

  it('stays on the page, ready to try Start again, when the post fails', async () => {
    const f = vi.fn(async () => new Response('{}', { status: 500 }));
    vi.stubGlobal('fetch', f);
    const started = vi.fn();
    render(<Overview downloadBytes={null} onStarted={started} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Start' })).not.toHaveAttribute('aria-busy', 'true'));
    expect(started).not.toHaveBeenCalled();
  });
});
