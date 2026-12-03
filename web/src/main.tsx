import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '@fontsource-variable/newsreader';
import '@fontsource/source-sans-3/400.css';
import '@fontsource/source-sans-3/600.css';
import App from './App';
import { captureInstall } from './lib/install';
import { registerServiceWorker } from './lib/serviceWorker';
import { followSky } from './lib/theme';
import './styles/fonts.css';
import './styles/tokens.css';
import './styles/sky.css';
import './styles/base.css';

followSky();
captureInstall();
// The built app only, so Vite's dev server never installs a worker in the developer's browser.
if (import.meta.env.PROD) addEventListener('load', registerServiceWorker);

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
