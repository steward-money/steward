import { describe, expect, it } from 'vitest';
import * as C from './copy';

describe("the window's words", () => {
  it('no sentence in the window names stewardmoney.app', () => {
    expect(JSON.stringify(C)).not.toMatch(/stewardmoney\.app/);
  });
});
