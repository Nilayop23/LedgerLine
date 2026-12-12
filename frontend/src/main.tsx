import React from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import '@fontsource/bricolage-grotesque/400.css';
import '@fontsource/bricolage-grotesque/700.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/600.css';
// styles.css still carries the old dark shell for the four screens that are
// being restyled next; tokens.css comes last so the new palette wins wherever
// both define a variable (the old file also defines --ink and --mint).
import './styles.css';
import './design/tokens.css';

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
