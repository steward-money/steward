import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Closed } from './Closed';

describe('the setup window, closed', () => {
  it('says it closed itself and that Steward keeps running, then the three steps', () => {
    render(<Closed />);
    expect(screen.getByRole('heading', { level: 1, name: "Steward's setup window is closed" })).toBeInTheDocument();
    expect(screen.getByText('It closes itself after 15 minutes with nothing going. Steward keeps running.')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
    expect(screen.getByText('Started from a terminal? The address is the last thing it printed.')).toBeInTheDocument();
  });
});
