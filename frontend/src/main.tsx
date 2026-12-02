import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import './index.css';
import { applyTheme, resolveInitialTheme } from './utils/theme';

// Apply resolved theme synchronously before React mounts to avoid flash of unstyled mode
// without using inline HTML scripts that would violate strict Content-Security-Policy.
applyTheme(resolveInitialTheme(), false);

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Root mount element #root was not found.');
}

createRoot(rootElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
