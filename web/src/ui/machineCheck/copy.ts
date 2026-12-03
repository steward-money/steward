import type { Pace } from './contract';

export const TIMED = 'We timed a few small jobs. Nothing left this computer.';
export const NOT_MEASURED = 'Not measured on a computer like this yet.';
export const WORDS: Record<Exclude<Pace, 'cannot'>, string> = {
  swift: 'Swift', brisk: 'Brisk', steady: 'Steady', unhurried: 'Unhurried', later: "When you're ready" };
export const ESTIMATE = 'Estimate';
export const ROW_NOT_MEASURED = 'Not measured yet.';

export const memoryLine = (gb: string, cpus: number) => `Docker has ${gb} GB of memory and ${cpus} processor${cpus === 1 ? '' : 's'}.`;
export const diskLine = (gb: string) => `${gb} GB of disk free.`;
export const LAPTOP = 'This is a laptop, so Steward sleeps when it does. It catches up when it wakes.';
export const DESKTOP = 'A desktop can keep Steward running all day.';
export const gpuLine = (name: string, gb: string) => `Graphics card: ${name}, ${gb} GB.`;
