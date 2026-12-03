import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Refused } from './Refused';

const found = [{ kind: 'container' as const, name: 'steward-steward-1', why: 'project' as const }];
const adoptable = { name: 'steward-steward-1', running: true, data_shown: 'C:\\Users\\alex\\steward\\data' };
afterEach(() => vi.unstubAllGlobals());

describe('an earlier install, found', () => {
  it('offers to manage an earlier install as it is, or to leave it alone', async () => {
    const f = vi.fn(async (..._a: [string, RequestInit]) => new Response(JSON.stringify({ name: 'steward-steward-1' }), { status: 200 }));
    vi.stubGlobal('fetch', f);
    const adopted = vi.fn();
    render(<Refused found={found} adoptable={adoptable} blocked={null} onAdopted={adopted} />);
    expect(screen.getByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeInTheDocument();
    expect(screen.getByText('steward-steward-1')).toBeInTheDocument();
    expect(screen.getByText('You can manage it from here as it is. Its folder, its key and its settings stay the same.')).toBeInTheDocument();
    expect(screen.getByText('Its books are in C:\\Users\\alex\\steward\\data.')).toBeInTheDocument();
    expect(screen.queryByText(/Open it as you did before/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Leave it alone' }));
    expect(screen.getByText('Open it as you did before, at http://localhost:8420.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Manage it here' })).toBeNull();
    expect(f).not.toHaveBeenCalled();
  });

  it('adopts the install it showed, by name', async () => {
    const f = vi.fn(async (..._a: [string, RequestInit]) => new Response(JSON.stringify({ name: 'steward-steward-1' }), { status: 200 }));
    vi.stubGlobal('fetch', f);
    const adopted = vi.fn();
    render(<Refused found={found} adoptable={adoptable} blocked={null} onAdopted={adopted} />);
    fireEvent.click(screen.getByRole('button', { name: 'Manage it here' }));
    await vi.waitFor(() => expect(adopted).toHaveBeenCalledTimes(1));
    expect(f).toHaveBeenCalledWith('/api/adopt', expect.objectContaining({ method: 'POST', body: JSON.stringify({ name: 'steward-steward-1' }) }));
  });

  it('says what went wrong when it is not taken on', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'changed' }), { status: 409 })));
    const adopted = vi.fn();
    render(<Refused found={found} adoptable={adoptable} blocked={null} onAdopted={adopted} />);
    fireEvent.click(screen.getByRole('button', { name: 'Manage it here' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Steward couldn't take that install on. Nothing changed.");
    expect(adopted).not.toHaveBeenCalled();
  });

  it('says to start it first when nothing of it is running', () => {
    render(<Refused found={found} adoptable={null} blocked="none_running" onAdopted={() => {}} />);
    expect(screen.getByText('Start it the way you did before, then open this window again.')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it("says it won't choose between two installs", () => {
    render(<Refused found={found} adoptable={null} blocked="several" onAdopted={() => {}} />);
    expect(screen.getByText("Steward found more than one install, so it won't choose between them.")).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('offers nothing when it is not adoptable and not blocked', () => {
    render(<Refused found={found} adoptable={null} blocked={null} onAdopted={() => {}} />);
    expect(screen.getByText('Open it as you did before, at http://localhost:8420.')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });
});
