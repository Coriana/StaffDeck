import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import { api, TENANT_ID } from '../api/client';
import { EnterpriseRoute } from '../enums/routes';

/** Backward-compatible entry that opens the team's single persistent group chat. */
export default function TeamChatPage() {
  const { teamId = '' } = useParams<{ teamId: string }>();
  const navigate = useNavigate();
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    if (!teamId) {
      setError('Team not found');
      return undefined;
    }
    api
      .post<{ session_id: string }>(`/api/enterprise/teams/${teamId}/tl/session`, {
        tenant_id: TENANT_ID,
      })
      .then((result) => {
        if (cancelled) return;
        if (!result.session_id) throw new Error('No team group chat was returned');
        navigate(`${EnterpriseRoute.Chat}/${result.session_id}`, { replace: true });
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Failed to open team group chat');
      });
    return () => {
      cancelled = true;
    };
  }, [navigate, teamId]);

  return (
    <div className="grid min-h-[60vh] place-items-center px-[24px] text-center">
      <p className="text-[14px] text-[#646b7c]">{error || 'Opening team group chat…'}</p>
    </div>
  );
}
