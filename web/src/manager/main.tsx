import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '@fontsource-variable/newsreader';
import '@fontsource/source-sans-3/400.css';
import '@fontsource/source-sans-3/600.css';
import { followSky } from '../lib/theme';
import '../styles/fonts.css';
import '../styles/tokens.css';
import '../styles/sky.css';
import '../styles/base.css';
import { ManagerApp } from './ManagerApp';
import { takeToken } from './token';

followSky();

// No service worker and no manifest: this page is open for a few minutes, on this computer only.
let store: Storage | null = null;
try { store = sessionStorage; } catch { /* blocked */ }

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ManagerApp token={takeToken(location, history, store)} />
  </StrictMode>,
);
