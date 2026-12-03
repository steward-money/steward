import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { api, del } from '../../api/client';
import type { JoinRow } from '../../api/types';
import { Button } from '../../ui/Button';
import * as J from './joinCopy';
import { failure } from './shared';

/** An open invite link, as a line in Who's in it and Book members: who it is for and when it stops working, with a new
 *  link (which closes this one) and cancel. A cancelled link leaves its line through `say`; an error comes through
 *  `fail`. A link made to let someone in again has no new link here: that is the person's own Invite again. */
export function OpenLink({ slug, row, canEdit, onNew, say, fail }: {
  slug: string; row: JoinRow; canEdit: boolean; onNew: (row: JoinRow) => void; say: (line: string) => void; fail: (message: string) => void;
}) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function cancel() {
    setBusy(true);
    try {
      await api(`/api/books/${encodeURIComponent(slug)}/join-links/${encodeURIComponent(row.join_id)}`, del());
      await qc.invalidateQueries({ queryKey: ['members'] });
      say(J.linkCancelled(row.display_name));
    } catch (e) { fail(failure(e)); }
    setBusy(false);
  }
  return (
    <div className="line">
      <div className="line__main"><span>{row.display_name}</span><span className="small muted">{J.invitedUntil(J.whenLabel(row.expires_at))}</span></div>
      {canEdit && (
        <div className="member-actions">
          {!row.again && <Button variant="quiet" aria-label={`${J.NEW_LINK}, ${row.display_name}`} onClick={() => onNew(row)}>{J.NEW_LINK}</Button>}
          <Button variant="quiet" aria-label={`${J.CANCEL_LINK}, ${row.display_name}`} busy={busy} onClick={() => void cancel()}>{J.CANCEL_LINK}</Button>
        </div>
      )}
    </div>
  );
}
