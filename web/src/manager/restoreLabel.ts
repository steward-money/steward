import { addDays, dayOf, daysBetween, hourMinute } from '../lib/today';

// Days and times through lib/today, as everywhere else. The setup window never sets a household zone (it runs on the
// person's own computer, before and beside any household), so they are the computer's own: the clock in view.
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

const time = (at: Date) => { const { hour, minute } = hourMinute(at); return `${hour}:${String(minute).padStart(2, '0')}`; };
const weekday = (ymd: string) => { const [y, m, d] = ymd.split('-').map(Number); return WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()]; };
const monthDay = (ymd: string) => `${MONTHS[Number(ymd.slice(5, 7)) - 1]} ${Number(ymd.slice(8, 10))}`;

/** Last night: from 18:00 the day before `now` to 06:00 on its day. */
export function isLastNight(madeAt: Date, now: Date): boolean {
  const made = dayOf(madeAt);
  const day = dayOf(now);
  const { hour } = hourMinute(madeAt);
  return (made === addDays(day, -1) && hour >= 18) || (made === day && hour < 6);
}

/** When a copy was made, for the lines below the button: `last night`, `Wednesday at 3:00` within six days, else
 *  `November 1 at 3:00`. `now` is passed in so a test needs no clock. */
export function when(madeAt: Date, now: Date): string {
  if (isLastNight(madeAt, now)) return 'last night';
  const made = dayOf(madeAt);
  const days = daysBetween(made, dayOf(now));
  return `${days >= 0 && days <= 6 ? weekday(made) : monthDay(made)} at ${time(madeAt)}`;
}

/** The restore button's words for a copy. */
export function restoreLabel(madeAt: Date, now: Date): string {
  return isLastNight(madeAt, now) ? "Restore last night's copy" : `Restore the copy from ${when(madeAt, now)}`;
}
