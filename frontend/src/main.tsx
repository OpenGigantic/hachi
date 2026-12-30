import { createRouter, RouterProvider } from '@tanstack/react-router';
import React from 'react';
import ReactDOM from 'react-dom/client';
import { PageError } from './components/shell/PageError';
import { watchTokenFromUrlHash } from './lib/data/client';
// Import the generated route tree
import { routeTree } from './routeTree.gen';

import './styles/index.css';

// `hachi serve` opens the UI with the gateway token in the URL fragment. Read it
// before the first request goes out, and again if an open tab navigates to a
// signed-in URL, so every call carries the bearer header.
watchTokenFromUrlHash();

// Create a new router instance
const router = createRouter({ routeTree, defaultErrorComponent: PageError });

// Register the router instance for type safety
declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>,
);
