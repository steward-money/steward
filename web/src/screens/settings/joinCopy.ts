// Inviting by a link (project 5): the invite sheet's words and the lines Who's in it and Book members share.
import { clockTime, dayOf, today, daysBetween } from '../../lib/today';
import { dateLabel } from '../../lib/format';

export const TAILSCALE_URL = 'https://tailscale.com';
export const SHARING_URL = 'https://tailscale.com/kb/1084/sharing';
export const ADMIN_URL = 'https://login.tailscale.com/admin/machines';

export const SHARE_FIRST = 'First, share Steward in Tailscale';
export const SHARE_LINE = "Their phone needs to reach Steward. Share this device with them, or add them to your Tailscale network.";
export const shareSteps = (device: string) => [
  `In Tailscale's admin console, open Machines and find ${device}.`,
  'Choose ⋯, then Share, and send them the invite.',
  'They install Tailscale on their phone and accept it.',
];
export const NEXT = 'Next';
export const THEIR_NAME = 'Their name';
export const MAKE_LINK = 'Make the link';
export const inviteAgainTitle = (name: string) => `Invite ${name} again?`;
export const againBody = (name: string) =>
  `${name}'s passkeys stop working and ${name} is signed out everywhere, now. This can't be undone. The link adds a passkey on their new phone.`;
export const KEEP_AS_IS = 'Keep things as they are';
export const inviteName = (name: string) => `Invite ${name}`;
export const linkLine = (name: string) => `${name} opens it on their phone, picks a name and adds a passkey. No password needed.`;
export const INVITE_QR = 'QR code for the invite link';
export const COPY_LINK = 'Copy link';
export const LINK_BOX = 'Invite link';
export const worksUntil = (when: string) => `Works once, until ${when}.`;
export const NOT_OPENING = "If it doesn't open on their phone, the Tailscale share isn't finished yet.";
export const DONE = 'Done';
export const linkMade = (name: string) => `${name}'s link is ready.`;
export const invitedAgain = (name: string) => `${name} is invited again.`;

// Open links, in Who's in it and Book members.
export const invitedUntil = (when: string) => `Invited · works until ${when}`;
export const NEW_LINK = 'New link';
export const CANCEL_LINK = 'Cancel link';
export const linkCancelled = (name: string) => `${name}'s link is cancelled. Make a new one any time.`;

/** "today at 3:10 PM", "tomorrow at 9:00 AM", or "Dec 3 at 9:00 AM": a moment in the household's day, for a link's end. */
export function whenLabel(iso: string): string {
  const day = dayOf(iso);
  if (!day) return '';
  const n = daysBetween(today(), day);
  const word = n === 0 ? 'today' : n === 1 ? 'tomorrow' : dateLabel(day, today());
  return `${word} at ${clockTime(iso)}`;
}

/** The first label of the address's host: https://steward-1.tail1234.ts.net -> steward-1. */
export function deviceOf(address: string): string {
  try { return new URL(address).hostname.split('.')[0]; } catch { return address; }
}
