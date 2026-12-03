// How to open Steward's setup window again, for every place Steward names it. The steps are the window's own
// (manager/copy.ts REOPEN_STEPS): tests/test_setup_window_words.py holds the two lists equal.
export const HOW_TO_OPEN = 'How to open it';
export const OPEN_HEAD = "Open Steward's setup window";
export const OPEN_WHERE = 'On the computer Steward runs on:';
export const OPEN_STEPS = ['Open Docker Desktop.', 'Under Containers, press the play button beside steward-manager.',
  'Open its Logs and open the address at the bottom.'] as const;
export const OPEN_CLOSES = 'It closes itself after 15 minutes with nothing going.';
export const OPEN_GUIDE_LINK = 'More in the guide';
export const OPEN_GUIDE = 'https://github.com/steward-money/steward/blob/main/docs/guides/setup-window.md';
