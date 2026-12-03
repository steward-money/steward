// The welcome's server calls (guided setup spec 2, 8). Lazy: only the welcome chunk imports this file.
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import type { BookSummary } from '../../api/types';
import { queryClient } from '../../queryClient';

/** GET /api/b/{slug}/welcome: what this person's welcome plays and where its steps stand, read live. */
export type WelcomeState = {
  kind: 'first_run' | 'partner' | null;
  seen: boolean;
  inviter: string | null;
  money: { in: boolean; linked: boolean; accounts: number; rows: number };
  waiting: number;
  zone_needed: boolean;
  /** can_save: this person manages the household and is on the computer Steward runs on (the spare key, spec 8.3). */
  spare_key: { can_save: boolean; shown_at: string | null };
  step: 'money' | 'sort' | 'extras';
  /** The https address a phone reaches Steward at, once phone access is on; null before. Inviting needs it. */
  phone: { address: string | null };
  /** Whether this computer (or its paired gateway) can read PDF statements; the Import card says so when not. */
  pdf: { reads: boolean };
};

export const useWelcome = () => useQuery({ queryKey: ['welcome'], queryFn: () => api<WelcomeState>('/api/welcome') });

/** Finish or skip: mark this person's welcome in this book, once, then let /me say it is seen. */
export async function markWelcome(slug: string): Promise<void> {
  await api(`/api/books/${encodeURIComponent(slug)}/welcome`, { method: 'POST' });
  await queryClient.invalidateQueries({ queryKey: ['me'] });
}

/** Look around with a sample household (spec 8): the one this person has, made now if there is none. */
export async function makeSample(): Promise<BookSummary> {
  const r = await api<{ book: BookSummary }>('/api/books/sample', { method: 'POST' });
  return r.book;
}
