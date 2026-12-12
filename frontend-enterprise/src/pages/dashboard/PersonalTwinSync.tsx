import { RefreshCw, UserRoundPen } from 'lucide-react';
import { useState } from 'react';

import { api } from '@/api/client';
import PersonalTwinLearning, {
  twinLearningError, twinLearningState, type TwinLearningDraft,
} from '@/components/PersonalTwinLearning';
import { Button, Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger, notify } from '@/components/ui';
import type { AgentProfileRead } from '@/types';
import PersonalTwinSharing from './PersonalTwinSharing';

export default function PersonalTwinSync({
  agent, onSaved,
}: {
  agent: AgentProfileRead;
  onSaved: (agent: AgentProfileRead) => void;
}) {
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const { syncedAt, autoSyncCloud, discoversFeishu } = twinLearningState(agent);

  async function synchronize(draft: TwinLearningDraft) {
    if (saving) return;
    setSaving(true);
    try {
      const updated = await api.put<AgentProfileRead>(
        `/api/enterprise/agents/${encodeURIComponent(agent.id)}/personal-twin/sync`,
        { tenant_id: agent.tenant_id, draft },
      );
      onSaved(updated);
      setOpen(false);
      notify.success('Personal twin synced');
    } catch (error) {
      notify.error(twinLearningError(error, 'Could not sync the twin. Try again.'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!saving) setOpen(next); }}>
      <section className="personal-twin-dashboard my-5" aria-label="Personal Twin">
        <div className="flex min-w-0 items-center gap-3">
          <span className="personal-twin-dashboard-mark">
            <UserRoundPen size={20} aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <h3 className="m-0 text-base font-semibold text-[#173b34]">Personal Twin</h3>
            <p className="m-0 mt-1 text-sm text-[#46665e]">
              {syncedAt ? (
                <>Last synced <time dateTime={syncedAt}>{new Date(syncedAt).toLocaleString('en-US')}</time></>
              ) : 'Sync your work materials to update how your twin works.'}
            </p>
            {autoSyncCloud && (
              <p className="m-0 mt-1 text-xs text-[#285e48]">
                {discoversFeishu ? 'Feishu automatic learning is on' : 'Cloud document sync is on'}
              </p>
            )}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <PersonalTwinSharing agent={agent} onSaved={onSaved} />
          <DialogTrigger asChild>
            <Button className="personal-twin-primary">
              <RefreshCw size={15} aria-hidden="true" />
              Sync my twin
            </Button>
          </DialogTrigger>
        </div>
      </section>
      {open && (
        <DialogContent
          className="personal-twin-creation max-h-[calc(100dvh-2rem)] gap-4 overflow-y-auto p-5 sm:max-w-[712px] sm:p-6"
          showCloseButton={!saving}
          onInteractOutside={(event) => event.preventDefault()}
          onEscapeKeyDown={() => { if (!saving) setOpen(false); }}
        >
          <DialogTitle className="text-lg font-semibold">Sync my twin</DialogTitle>
          <DialogDescription>{discoversFeishu
            ? 'Review automatic updates or run learning again now.'
            : 'Read the selected Feishu documents again or choose updated local files.'}</DialogDescription>
          <PersonalTwinLearning
            agent={agent}
            saving={saving}
            onCancel={() => setOpen(false)}
            onConfirm={(_, draft) => void synchronize(draft)}
          />
        </DialogContent>
      )}
    </Dialog>
  );
}
