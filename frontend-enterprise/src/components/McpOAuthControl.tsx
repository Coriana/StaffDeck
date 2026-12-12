import { useEffect, useState } from 'react';
import { api, TENANT_ID } from '../api/client';
import { Button } from './ui/button';

export function McpOAuthControl({ serverId, agentId }: { serverId: string; agentId?: string }) {
  const [available, setAvailable] = useState(false);
  const [pending, setPending] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const endpoint = `/api/enterprise/mcp-oauth/${encodeURIComponent(serverId)}`;
  const query = new URLSearchParams({ tenant_id: TENANT_ID, ...(agentId ? { agent_id: agentId } : {}) }).toString();
  useEffect(() => {
    let active = true;
    const refresh = async () => {
      try {
        const result = await api.get<{ authorized: boolean; pending: boolean }>(`${endpoint}/status?${query}`);
        if (!active) return;
        setAvailable(true);
        setAuthorized(result.authorized);
        setPending(result.pending);
        if (!result.pending) setUrl('');
      } catch { /* Keep the last known status; explicit actions show failures. */ }
    };
    void refresh();
    const timer = pending ? window.setInterval(() => void refresh(), 3000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [endpoint, query, pending]);
  async function start() {
    setBusy(true); setMessage(''); setUrl('');
    try {
      const result = await api.post<{ authorization_url: string }>(`${endpoint}/start?${query}`, {});
      setUrl(result.authorization_url);
      setPending(true);
    } catch { setMessage('Unable to prepare authorization. Check the server OAuth configuration and retry.'); }
    finally { setBusy(false); }
  }
  async function disconnect() {
    setBusy(true);
    try {
      const result = await api.delete<{ remote_revocation_confirmed: boolean }>(`${endpoint}?${query}`);
      setAuthorized(false); setPending(false); setUrl('');
      setMessage(result.remote_revocation_confirmed ? 'Disconnected and authorization revoked.' : 'Local credentials removed. Remote revocation is unconfirmed; revoke access at the provider.');
    } catch { setMessage('Disconnect failed. Please retry.'); }
    finally { setBusy(false); }
  }
  if (!available) return null;
  return <div className="flex flex-col gap-2 text-sm">
    <span>{authorized ? 'OAuth authorized' : 'OAuth authorization required'}</span>
    <Button variant="outline" size="sm" disabled={busy} onClick={() => void start()}>
      {busy ? 'Processing…' : 'Prepare OAuth authorization'}
    </Button>
    {url && <>
      <a href={url} target="_blank" rel="noreferrer" className="font-semibold underline">Open authorization in system browser</a>
      <p>Use your system browser to authorize. If no window opens, copy the link into your browser and return here after authorization.</p>
      <Button variant="outline" size="sm" onClick={() => {
        void navigator.clipboard.writeText(url).then(() => setMessage('Authorization link copied.'),
          () => setMessage('Copy failed. Right-click the authorization link above to copy it.'));
      }}>Copy authorization link</Button>
    </>}
    {(authorized || pending) && <Button variant="outline" size="sm" disabled={busy}
      onClick={() => void disconnect()}>Disconnect / cancel authorization</Button>}
    {message && <p role="status">{message}</p>}
  </div>;
}
