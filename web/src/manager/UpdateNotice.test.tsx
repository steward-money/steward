import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { UpdateState } from './api';
import { UpdateNotice } from './UpdateNotice';

const out: UpdateState = { enabled: true, checking: false, by_hand: false, notice: { version: '0.3.0', notes_url: 'https://github.com/steward-money/steward/releases/tag/v0.3.0' } };

describe('the update notice', () => {
  it("says the version is out, links what's new in a new tab, and offers Update", () => {
    const update = vi.fn();
    render(<UpdateNotice update={out} onUpdate={update} />);
    expect(screen.getByText('Steward 0.3.0 is out.')).toBeInTheDocument();
    const notes = screen.getByRole('link', { name: "What's new" });
    expect(notes).toHaveAttribute('href', out.notice!.notes_url);
    expect(notes).toHaveAttribute('target', '_blank');
    expect(notes).toHaveAttribute('rel', expect.stringContaining('noopener'));
    fireEvent.click(screen.getByRole('button', { name: 'Update' }));
    expect(update).toHaveBeenCalledWith('0.3.0');
  });

  it('tells an adopted install how to update by hand, with no Update button', () => {
    render(<UpdateNotice update={{ ...out, by_hand: true }} onUpdate={() => {}} />);
    expect(screen.getByText('Steward 0.3.0 is out.')).toBeInTheDocument();
    const how = screen.getByRole('link', { name: 'How to update this install' });
    expect(how).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/upgrade.md');
    expect(how).toHaveAttribute('target', '_blank');
    expect(screen.queryByRole('button', { name: 'Update' })).toBeNull();
  });

  it.each([
    ['not asked yet', null],
    ['checking', { ...out, checking: true }],
    ['switched off', { ...out, enabled: false }],
    ['nothing newer', { ...out, notice: null }],
  ])('shows nothing while %s', (_n, update) => {
    const { container } = render(<UpdateNotice update={update} onUpdate={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
