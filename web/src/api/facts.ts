import { api, json } from './client';

/** POST /api/facts: one dated fact (facts keep their history). Every fact write goes through here, so a fact's name
 * meets the body's `key` field only as a variable. Written as a literal, the minified bundle would print the fact's
 * name right after `key:`, and gitleaks' generic-api-key rule reads a name with a digit in it there as an API key (CI
 * scans web/dist with it). For the same reason, shapes the web app builds for itself name a fact `fact`, not `key`. */
export const postFact = <T = { undo: string | null }>(key: string, value: string, note?: string | null) =>
  api<T>('/api/facts', json(note === undefined ? { key, value } : { key, value, note }));
