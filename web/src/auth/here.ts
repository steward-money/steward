import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';

/** Simple install project 5: a passkey binds to Steward's address (STEWARD_BASE_URL), so this page makes and uses
 *  passkeys only when it is open there. The PC at localhost, once the address is the phone's, signs in with its
 *  password. `address` is where passkeys work. */
export type Here = { here: boolean; address: string };

export const usePasskeysHere = () =>
  useQuery({ queryKey: ['passkeys-here'], queryFn: () => api<Here>('/api/auth/passkeys/here'), staleTime: Infinity });
