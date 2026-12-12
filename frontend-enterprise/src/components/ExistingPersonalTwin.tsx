import { ArrowUpRight } from 'lucide-react';

import { Button } from '@/components/ui';
import EmployeeAvatar from '@/components/EmployeeAvatar';
import { employeeDisplayName } from '@/employee';
import type { AgentProfileRead } from '@/types';
import './personal-twin.css';

export default function ExistingPersonalTwin({
  agent, onOpen, onCancel,
}: {
  agent: AgentProfileRead;
  onOpen: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="grid min-w-0 gap-4">
      <div className="personal-twin-intro">
        <EmployeeAvatar
          agent={agent} size={54} radius={14}
          className="personal-twin-existing-avatar"
        />
        <div className="min-w-0">
          <h3 className="break-words">{employeeDisplayName(agent)}</h3>
          <p>Each account can create one personal twin.</p>
        </div>
      </div>
      <div className="personal-twin-actions">
        <Button variant="outline" onClick={onCancel}>Close</Button>
        <Button className="personal-twin-primary" onClick={onOpen}>
          {agent.status === 'active' ? 'Open my twin' : 'Manage existing twin'}
          <ArrowUpRight size={16} aria-hidden="true" />
        </Button>
      </div>
    </div>
  );
}
