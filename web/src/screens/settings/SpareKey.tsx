import { S_SPARE_KEY } from '../../lib/copy';
import { Card } from '../../ui/Card';
import { SpareKeyPanel } from '../sparekey/SpareKeyPanel';

/** Settings, Spare key: the same panel the first run shows. */
export default function SpareKey() {
  return (
    <section className="spage" aria-labelledby="spare-key-h">
      <h2 id="spare-key-h">{S_SPARE_KEY}</h2>
      <Card><SpareKeyPanel /></Card>
    </section>
  );
}
