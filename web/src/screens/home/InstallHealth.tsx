import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { api, put } from '../../api/client';
import { Link } from '../../book/links';
import { Button } from '../../ui/Button';
import { Notice } from '../../ui/Notice';
import { SetupWindowHelp } from '../../ui/SetupWindowHelp';
import { UndoToast } from '../../ui/UndoToast';
import { GOT_IT, HEAD, LATER, PUT_OFF, SAVE_KEY, SAVE_KEY_THERE } from './installHealthCopy';
import './installHealth.css';

type Waits = keyof typeof PUT_OFF;
type Key = 'phone' | 'backups_inside' | Waits;
type HealthLine = { key: Key; text: string; action: 'window' | 'spare_key' | null; link: string | null; link_text: string | null; can_wait: boolean };
type Health = { managed: boolean; here: boolean; lines: HealthLine[] };

const QUERY = ['install-health'];

/** The link goes on its own words when the sentence has them, so the phrase is read once; otherwise it follows the sentence. */
function LineText({ line }: { line: HealthLine }) {
  if (!line.link || !line.link_text) return <>{line.text}</>;
  const a = <a className="link" href={line.link} target="_blank" rel="noopener noreferrer">{line.link_text}</a>;
  const at = line.text.indexOf(line.link_text);
  if (at < 0) return <>{line.text} {a}</>;
  return <>{line.text.slice(0, at)}{a}{line.text.slice(at + line.link_text.length)}</>;
}

/** The card on Home for whoever looks after Steward (project 8): what needs them and nothing else. It says nothing while
 *  it loads, when the person doesn't manage the install, or when there is nothing to say. A line that can wait has a
 *  quiet button that puts it off, with an Undo that brings it back. */
export function InstallHealth() {
  const qc = useQueryClient();
  const health = useQuery({ queryKey: QUERY, queryFn: () => api<Health>('/api/install-health'), retry: false });
  const [toast, setToast] = useState<{ n: number; key: Waits } | null>(null);
  const send = useMutation({
    mutationFn: (v: { key: Key; later: boolean }) => api<Health>('/api/install-health/later', put(v)),
    onSuccess: (data) => qc.setQueryData(QUERY, data),
  });
  const lines = health.data?.lines ?? [];
  const putOff = (key: Waits) => send.mutate({ key, later: true }, { onSuccess: () => setToast((t) => ({ n: (t?.n ?? 0) + 1, key })) });
  const undo = () => {
    if (toast) send.mutate({ key: toast.key, later: false });
    setToast(null);
  };
  return (
    <>
      {lines.length > 0 && (
        <section aria-labelledby="install-health-h">
          <Notice>
            <div className="install-health">
              <h2 id="install-health-h">{HEAD}</h2>
              {lines.map((line) => (
                <div key={line.key} className="install-health__line" data-testid={`install-health-${line.key}`}>
                  <p>
                    <LineText line={line} />
                  </p>
                  {line.action === 'window' && <SetupWindowHelp />}
                  <span className="install-health__actions">
                    {line.action === 'spare_key' && (health.data?.here
                      ? <Link className="btn btn--quiet" to="/settings/spare-key">{SAVE_KEY}</Link>
                      : <span>{SAVE_KEY_THERE}</span>)}
                    {line.can_wait && (
                      <Button variant="quiet" busy={send.isPending} onClick={() => putOff(line.key as Waits)}>
                        {line.key === 'spare_key' ? LATER : GOT_IT}
                      </Button>
                    )}
                  </span>
                </div>
              ))}
              {send.isError && <p role="alert" className="muted">{send.error.message}</p>}
            </div>
          </Notice>
        </section>
      )}
      {toast && <UndoToast key={toast.n} text={PUT_OFF[toast.key]} onUndo={undo} onClose={() => setToast(null)} />}
    </>
  );
}
