import { useInstall } from '../../lib/install';
import { Button } from '../../ui/Button';
import * as C from './copy';

const coarse = () => typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches;

/** Keep Steward on your taskbar: the browser's install, offered only where it can. After it, the line that stays. */
export function KeepOnTaskbar() {
  const { can, installed, install } = useInstall();
  if (!can && !installed) return null;
  const phone = coarse();
  if (installed) {
    return (
      <p className="welcome__kept muted" data-testid="kept">
        {phone ? C.ON_HOME_SCREEN : C.ON_TASKBAR} {phone ? C.UNINSTALL_PHONE : C.UNINSTALL_DESKTOP}
      </p>
    );
  }
  return <Button variant="quiet" onClick={() => void install()}>{phone ? C.HOME_SCREEN : C.TASKBAR}</Button>;
}
