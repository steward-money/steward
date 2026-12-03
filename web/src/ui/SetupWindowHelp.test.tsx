import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SetupWindowHelp } from './SetupWindowHelp';
import { OPEN_STEPS } from './setupWindowCopy';

afterEach(() => vi.unstubAllGlobals());

describe('SetupWindowHelp', () => {
  it('gives the three steps, where to do them, and that the window closes itself', () => {
    const { container } = render(<SetupWindowHelp />);
    expect(screen.getByText('On the computer Steward runs on:')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem', { hidden: true }).map((li) => li.textContent)).toEqual([...OPEN_STEPS]);
    expect(screen.getByText(/It closes itself after 15 minutes with nothing going\./)).toBeInTheDocument();
    expect(container.querySelector('details')).not.toBeNull();
  });

  it('is closed until asked for beside a sentence, and open in Settings', () => {
    const beside = render(<SetupWindowHelp />);
    expect(beside.container.querySelector('details')).not.toHaveAttribute('open');
    expect(screen.getByText('How to open it').tagName).toBe('SUMMARY');
    beside.unmount();
    const settings = render(<SetupWindowHelp open />);
    expect(settings.container.querySelector('details')).toBeNull();
    expect(screen.getByRole('heading', { name: "Open Steward's setup window" })).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
  });

  it('links the guide in a new tab and asks the server nothing', () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    render(<SetupWindowHelp open />);
    const a = screen.getByRole('link', { name: 'More in the guide' });
    expect(a).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/setup-window.md');
    expect(a).toHaveAttribute('target', '_blank');
    expect(a).toHaveAttribute('rel', expect.stringContaining('noreferrer'));
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
