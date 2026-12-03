import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { WelcomeState } from './api';
import { PhonePointer } from './PhonePointer';

const state = (address: string | null): WelcomeState => ({
  kind: 'first_run', seen: false, inviter: null, money: { in: false, linked: false, accounts: 0, rows: 0 }, waiting: 0, zone_needed: false,
  spare_key: { can_save: true, shown_at: null }, step: 'money', phone: { address }, pdf: { reads: true },
});
const mount = (address: string | null, onNext = () => {}) => {
  const qc = new QueryClient();
  const invalidate = vi.spyOn(qc, 'invalidateQueries');
  return { invalidate, ...render(<QueryClientProvider client={qc}><PhonePointer state={state(address)} onNext={onNext} /></QueryClientProvider>) };
};

describe('the phone step of the first run', () => {
  it('points back to the setup window, then shows the address once phone access is on', () => {
    const off = mount(null);
    expect(screen.getByText('Step 5 of 6 · Optional')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'Reach it from your phone' })).toBeInTheDocument();
    expect(screen.getByText("Steward's setup window turns this on. Switch back to it, or skip this for now.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Skip for now' })).toBeInTheDocument();
    off.unmount();
    mount('https://steward.tail1234.ts.net');
    expect(screen.getByText('Your phone reaches Steward at https://steward.tail1234.ts.net.')).toBeInTheDocument();
    expect(screen.queryByText(/setup window turns this on/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Skip for now' })).toBeNull();
  });

  it('says how to open the setup window under the pointer, until the address shows', () => {
    const off = mount(null);
    expect(screen.getByText('How to open it')).toBeInTheDocument();
    off.unmount();
    mount('https://steward.tail1234.ts.net');
    expect(screen.queryByText('How to open it')).toBeNull();
  });

  it('Next and Skip for now both go on', () => {
    const next = vi.fn();
    mount(null, next);
    fireEvent.click(screen.getByRole('button', { name: 'Skip for now' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(next).toHaveBeenCalledTimes(2);
  });

  it('asks the welcome again when the tab regains focus', () => {
    const { invalidate } = mount(null);
    expect(invalidate).not.toHaveBeenCalled();
    fireEvent.focus(window);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['welcome'] });
  });
});
