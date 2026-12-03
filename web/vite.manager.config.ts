import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { preloadFonts } from './scripts/preload-fonts';

// The setup window (src/steward_manager serves dist-manager/). A second entry in this package, so it shares the scene,
// the meter and the machine check with Steward without a second lockfile; src/entryGraph.test.ts keeps the two
// bundles' contents apart.
export default defineConfig({
  plugins: [react(), preloadFonts()],
  build: {
    outDir: 'dist-manager', target: 'es2022', sourcemap: false,
    rolldownOptions: { input: 'manager.html' },
  },
});
