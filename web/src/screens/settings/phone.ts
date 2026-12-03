import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';

/** The https address a phone reaches Steward at, once phone access is on; null before, and while it is read. It reads
 *  the welcome's answer under the welcome's own key, so the two share one request. */
export const usePhoneAddress = (enabled: boolean): string | null =>
  useQuery({ queryKey: ['welcome'], queryFn: () => api<{ phone: { address: string | null } }>('/api/welcome'), enabled }).data?.phone.address ?? null;
