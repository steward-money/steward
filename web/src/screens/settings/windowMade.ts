import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';

/** Whether Steward's setup window made this install. It reads the same answer Get Steward ready does (one cache entry),
 *  without importing that lazy chunk, and only asks when a person who can see the section is looking. */
export const useWindowMade = (enabled: boolean) => useQuery({
  queryKey: ['ready'], enabled, refetchOnWindowFocus: true,
  queryFn: () => api<{ rows: { key: string; extra: Record<string, unknown> }[]; need: number }>(`/api/ready?origin=${encodeURIComponent(window.location.origin)}`),
  select: (r) => r.rows.some((x) => x.key === 'ask' && x.extra.setup_window === true),
});
