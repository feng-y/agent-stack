import { createRoot } from 'react-dom/client';
import { API_BASE } from '../api/http.ts';
import '../primary-nav.css';
import './host.css';
import './workbench.css';
import { StandaloneHost } from './StandaloneHost.tsx';

async function main() {
  const capability = new URLSearchParams(location.hash.slice(1)).get('cap');
  if (capability) {
    history.replaceState(null, '', location.pathname + location.search);
    try {
      await fetch(`${API_BASE}/session`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ capability }),
      });
    } catch {
      // The catalog reports an unavailable connection.
    }
  }
  createRoot(document.getElementById('root')!).render(<StandaloneHost />);
}

void main();
