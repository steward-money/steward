// The spare key's server calls (src/steward/api/spare_key.py). The key is never put in the query cache: it comes back
// from one POST and lives in the panel's state until Done or the panel unmounts.
import { useQuery } from '@tanstack/react-query';
import { api, json } from '../../api/client';

export type SpareKeyStatus = { can_save: boolean; here: boolean; shown_at: string | null };
export type ShownKey = { groups: string[]; file_name: string; file_text: string; shown_at: string };

export const useSpareKeyStatus = () => useQuery({ queryKey: ['spare-key'], queryFn: () => api<SpareKeyStatus>('/api/spare-key') });

/** The key, after the password and a confirm. A wrong password comes back as an ApiError naming the `password` field. */
export const showSpareKey = (password: string) => api<ShownKey>('/api/spare-key', json({ password, confirm: true }));
