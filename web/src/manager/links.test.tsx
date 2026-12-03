import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { NoToken } from './screens/NoToken';
import * as C from './copy';

// D22: a link that leaves the setup window opens in a new tab with rel="noopener noreferrer". Read from the source of
// every screen, so a new link can't miss it; and the same for the two places Steward's own pages point at the window.
const sources = {
  ...import.meta.glob<string>('/src/manager/**/*.tsx', { query: '?raw', import: 'default', eager: true }),
  ...import.meta.glob<string>(['/src/ui/SetupWindowHelp.tsx', '/src/screens/home/InstallHealth.tsx'], { query: '?raw', import: 'default', eager: true }),
};
const files = Object.entries(sources).filter(([path]) => !path.includes('.test.'));
const ANCHOR = /<a\b[^>]*>/g;

describe('links out of the setup window', () => {
  it('reads every screen', () => {
    const names = files.map(([path]) => path);
    expect(names).toContain('/src/manager/screens/NoToken.tsx');
    expect(names).toContain('/src/manager/screens/NoDocker.tsx');
    expect(names).toContain('/src/ui/SetupWindowHelp.tsx');
    expect(names.length).toBeGreaterThan(20);
  });

  it.each(files)('%s opens each one in a new tab with noopener and noreferrer', (_path, text) => {
    for (const tag of text.match(ANCHOR) ?? []) {
      if (!tag.includes('target="_blank"')) continue;
      expect(tag).toContain('rel="noopener noreferrer"');
    }
    expect(text).not.toMatch(/rel="noreferrer"|rel="noopener"/);
  });

  it('the page with no code links Docker Desktop that way', () => {
    render(<NoToken />);
    const link = screen.getByRole('link', { name: C.NO_DOCKER_LINK });
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
