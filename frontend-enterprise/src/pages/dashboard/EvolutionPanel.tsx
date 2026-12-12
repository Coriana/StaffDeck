import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, notify } from '@/components/ui';
import StaffdeckIcon from '@/components/StaffdeckIcon';
import { api, ApiError, TENANT_ID } from '@/api/client';

type EvolutionProposal = {
  id: string;
  resource_type: 'sop' | 'general_skill';
  resource_name: string;
  resource_key: string;
  base_version?: string | null;
  status: string;
  risk_level: string;
  hypothesis: string;
  rationale: string;
  expected_outcome: string;
  source_feedback_ids: string[];
  evidence: Array<Record<string, unknown>>;
  diff: Array<{ op?: string; path?: string; before?: unknown; after?: unknown }>;
  evaluation: Record<string, unknown>;
  created_at: string;
};

const STATUS_LABELS: Record<string, string> = {
  ready_for_review: 'Pending review',
  evaluation_failed: 'Validation failed',
  published: 'Approved',
  rejected: 'Rejected',
  rolled_back: 'Rolled back',
};

const RISK_LABELS: Record<string, string> = {
  low: 'Low risk',
  medium: 'Medium risk',
  high: 'High risk',
};

const EVOLUTION_ERROR_MESSAGES: Record<string, string> = {
  EVOLUTION_FEEDBACK_NOT_FOUND: 'No evolvable Skill or SOP feedback was found',
  EVOLUTION_SOP_FEEDBACK_NOT_FOUND: 'No feedback matching this SOP was found',
  EVOLUTION_PROPOSAL_NOT_FOUND: 'Evolution proposal not found',
  EVOLUTION_PROPOSAL_NOT_REVIEWABLE: 'This evolution proposal is not reviewable',
  EVOLUTION_PROPOSAL_VALIDATION_FAILED: 'The evolution proposal did not pass validation',
  EVOLUTION_SOP_NOT_FOUND: 'The referenced SOP was not found',
  EVOLUTION_GENERAL_SKILL_NOT_FOUND: 'The referenced general skill was not found',
  EVOLUTION_PUBLISHED_PROPOSAL_REQUIRES_ROLLBACK: 'An applied evolution proposal must be reverted with rollback',
  EVOLUTION_ROLLBACK_UNAVAILABLE: 'This proposal has no applied version to roll back',
  EVOLUTION_MODEL_NOT_CONFIGURED: 'No default model is available for evolution',
};

const LEGACY_EVOLUTION_ERRORS: Record<string, string> = {
  'No evolvable Skill or SOP feedback was found': EVOLUTION_ERROR_MESSAGES.EVOLUTION_FEEDBACK_NOT_FOUND,
  'No matching SOP feedback was found': EVOLUTION_ERROR_MESSAGES.EVOLUTION_SOP_FEEDBACK_NOT_FOUND,
  'Evolution proposal not found': EVOLUTION_ERROR_MESSAGES.EVOLUTION_PROPOSAL_NOT_FOUND,
  'Evolution proposal is not reviewable': EVOLUTION_ERROR_MESSAGES.EVOLUTION_PROPOSAL_NOT_REVIEWABLE,
  'Evolution proposal did not pass validation': EVOLUTION_ERROR_MESSAGES.EVOLUTION_PROPOSAL_VALIDATION_FAILED,
  'SOP not found': EVOLUTION_ERROR_MESSAGES.EVOLUTION_SOP_NOT_FOUND,
  'General skill not found': EVOLUTION_ERROR_MESSAGES.EVOLUTION_GENERAL_SKILL_NOT_FOUND,
  'Published proposal must be rolled back': EVOLUTION_ERROR_MESSAGES.EVOLUTION_PUBLISHED_PROPOSAL_REQUIRES_ROLLBACK,
  'Proposal has no published version to roll back': EVOLUTION_ERROR_MESSAGES.EVOLUTION_ROLLBACK_UNAVAILABLE,
};

export default function EvolutionPanel({ agentId }: { agentId: string }) {
  const [proposalState, setProposalState] = useState<{ agentId: string; rows: EvolutionProposal[] }>({
    agentId,
    rows: [],
  });
  const [instruction, setInstruction] = useState('');
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState('');
  const currentAgentIdRef = useRef(agentId);
  const loadSequenceRef = useRef(0);
  currentAgentIdRef.current = agentId;

  // Do not render proposals belonging to the previous employee.
  const rows = proposalState.agentId === agentId ? proposalState.rows : [];

  const load = useCallback(async () => {
    const requestedAgentId = agentId;
    if (currentAgentIdRef.current !== requestedAgentId) return;
    const loadSequence = ++loadSequenceRef.current;
    setLoading(true);
    try {
      const result = await api.get<EvolutionProposal[]>(
        `/api/enterprise/agents/${encodeURIComponent(requestedAgentId)}/evolution/proposals?tenant_id=${encodeURIComponent(TENANT_ID)}`,
      );
      if (loadSequence !== loadSequenceRef.current || currentAgentIdRef.current !== requestedAgentId) return;
      setProposalState({ agentId: requestedAgentId, rows: result });
    } catch (error) {
      if (loadSequence !== loadSequenceRef.current || currentAgentIdRef.current !== requestedAgentId) return;
      notify.error(localizeEvolutionError(error, 'Failed to load evolution proposals'));
    } finally {
      if (loadSequence === loadSequenceRef.current && currentAgentIdRef.current === requestedAgentId) {
        setLoading(false);
      }
    }
  }, [agentId]);

  useEffect(() => {
    void load();
    return () => {
      // Invalidate pending requests on unmount or employee change.
      loadSequenceRef.current += 1;
    };
  }, [load]);

  const activeCount = useMemo(
    () => rows.filter((item) => ['ready_for_review', 'evaluation_failed'].includes(item.status)).length,
    [rows],
  );

  async function analyze() {
    setBusyAction('analyze');
    try {
      await api.post(
        `/api/enterprise/agents/${encodeURIComponent(agentId)}/evolution:analyze`,
        { tenant_id: TENANT_ID, instruction: instruction.trim() || undefined },
      );
      setInstruction('');
      notify.success('Generated a draft proposal from real feedback');
      await load();
    } catch (error) {
      notify.error(localizeEvolutionError(error, 'Failed to generate an evolution proposal'));
    } finally {
      setBusyAction('');
    }
  }

  async function act(proposal: EvolutionProposal, action: 'evaluate' | 'approve' | 'reject' | 'rollback') {
    const key = `${proposal.id}:${action}`;
    setBusyAction(key);
    try {
      const body = action === 'reject'
        ? { tenant_id: TENANT_ID, reason: 'Administrator rejected this proposal in the employee profile' }
        : { tenant_id: TENANT_ID };
      await api.post(`/api/enterprise/evolution/proposals/${encodeURIComponent(proposal.id)}:${action}`, body);
      notify.success({
        evaluate: 'Proposal validation completed',
        approve: 'Proposal approved and applied to the employee\'s private version',
        reject: 'Proposal rejected',
        rollback: 'Rolled back this evolution change',
      }[action]);
      await load();
    } catch (error) {
      notify.error(localizeEvolutionError(error, 'Operation failed'));
    } finally {
      setBusyAction('');
    }
  }

  return (
    <section className="mt-[20px] rounded-[22px] border border-[#e5e9f2] bg-white p-[20px] shadow-[0_10px_30px_rgba(31,42,68,0.04)]">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="flex size-8 items-center justify-center rounded-xl bg-[#ecfbf5] text-[#168760]">
              <StaffdeckIcon name="spark" />
            </span>
            <h3 className="m-0 text-[16px] font-semibold text-[#202226]">Feedback-driven evolution</h3>
            {activeCount > 0 && (
              <span className="rounded-full bg-[#fff4da] px-2 py-0.5 text-[11px] text-[#9a6a08]">
                {activeCount}  pending review
              </span>
            )}
          </div>
          <p className="mt-2 mb-0 max-w-[760px] text-[13px] leading-5 text-[#7b8499]">
            Generate minimal change proposals from negative-feedback reasons and execution traces. Proposals never enter the runtime automatically and are written to the employee's private Skill/SOP version only after administrator approval.
          </p>
        </div>
        <Button disabled={busyAction !== ''} onClick={() => void analyze()}>
          {busyAction === 'analyze' ? 'Analyzing feedback…' : 'Scan feedback and generate proposal'}
        </Button>
      </div>

      <textarea
        value={instruction}
        onChange={(event) => setInstruction(event.target.value)}
        placeholder="Optional: add a goal for this improvement, such as “Only fix the confirmation node; do not change tool bindings”"
        className="mt-4 min-h-[66px] w-full resize-y rounded-xl border border-[#e4e8f0] bg-[#fafbfc] px-3 py-2 text-[13px] leading-5 text-[#313642] outline-none focus:border-[#8fd6bb]"
      />

      <div className="mt-4 grid gap-3">
        {!loading && rows.length === 0 && (
          <div className="rounded-xl border border-dashed border-[#dfe4ec] px-4 py-5 text-center text-[13px] text-[#8b94a8]">
            No proposals yet. Generate one after real feedback is available; use the goal above to constrain the change scope.
          </div>
        )}
        {rows.map((proposal) => {
          const passed = proposal.evaluation?.passed === true;
          return (
            <article key={proposal.id} className="rounded-2xl border border-[#e7eaf0] bg-[#fcfcfd] p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong className="text-[14px] text-[#202226]">{proposal.resource_name}</strong>
                    <span className="rounded-full bg-[#eef2f8] px-2 py-0.5 text-[11px] text-[#657087]">
                      {proposal.resource_type === 'sop' ? 'SOP' : 'Skill'}
                    </span>
                    <span className={`rounded-full px-2 py-0.5 text-[11px] ${riskClass(proposal.risk_level)}`}>
                      {RISK_LABELS[proposal.risk_level] || proposal.risk_level}
                    </span>
                    <span className="rounded-full bg-white px-2 py-0.5 text-[11px] text-[#657087] ring-1 ring-[#e1e5ec]">
                      {STATUS_LABELS[proposal.status] || proposal.status}
                    </span>
                  </div>
                  <p className="mt-2 mb-0 text-[13px] font-medium text-[#444b59]">{proposal.hypothesis}</p>
                  <p className="mt-1 mb-0 text-[12px] leading-5 text-[#7b8499]">
                    {(proposal.source_feedback_ids ?? []).length}  feedback items · {(proposal.diff ?? []).length}  changes ·
                    {passed ? ' Static validation passed' : ' Pending validation or validation failed'}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {['ready_for_review', 'evaluation_failed'].includes(proposal.status) && (
                    <>
                      <Button
                        variant="outline"
                        disabled={busyAction !== ''}
                        onClick={() => void act(proposal, 'evaluate')}
                      >
                        Validate again
                      </Button>
                      <Button
                        disabled={busyAction !== ''}
                        onClick={() => void act(proposal, 'approve')}
                      >
                        Approve and apply
                      </Button>
                      <Button
                        variant="outline"
                        disabled={busyAction !== ''}
                        onClick={() => void act(proposal, 'reject')}
                      >
                        Reject
                      </Button>
                    </>
                  )}
                  {proposal.status === 'published' && (
                    <Button
                      variant="outline"
                      disabled={busyAction !== ''}
                      onClick={() => void act(proposal, 'rollback')}
                    >
                      Roll Back
                    </Button>
                  )}
                </div>
              </div>
              <details className="mt-3 rounded-xl bg-white px-3 py-2 ring-1 ring-[#edf0f4]">
                <summary className="cursor-pointer text-[12px] text-[#5f6b80]">
                  View evidence and change details
                </summary>
                <div className="mt-3 grid gap-3 text-[12px] leading-5 text-[#667085]">
                  <div>
                    <strong className="text-[#394150]">Improvement rationale</strong>
                    <p className="mt-1 mb-0 whitespace-pre-wrap">{proposal.rationale || 'None'}</p>
                  </div>
                  <div>
                    <strong className="text-[#394150]">Expected outcome</strong>
                    <p className="mt-1 mb-0">{proposal.expected_outcome || 'None'}</p>
                  </div>
                  <div>
                    <strong className="text-[#394150]">Structured diff</strong>
                    <div className="mt-1 max-h-[240px] overflow-auto rounded-lg bg-[#f7f8fa] p-2 font-mono text-[11px]">
                      {(proposal.diff ?? []).length === 0 ? 'No changes' : (proposal.diff ?? []).map((item, index) => (
                        <div key={`${item.path}-${index}`} className="border-b border-[#e9edf3] py-1 last:border-0">
                          <span className="mr-2 text-[#12805c]">{item.op || 'change'}</span>
                          <span>{item.path || '/'}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </details>
            </article>
          );
        })}
      </div>
    </section>
  );
}

function riskClass(risk: string): string {
  if (risk === 'high') return 'bg-[#ffe8e8] text-[#c13d3d]';
  if (risk === 'medium') return 'bg-[#fff4da] text-[#9a6a08]';
  return 'bg-[#e8f8f0] text-[#168760]';
}

function localizeEvolutionError(
  error: unknown,
  fallback: string,
): string {
  if (error instanceof ApiError && error.code && EVOLUTION_ERROR_MESSAGES[error.code]) {
    return EVOLUTION_ERROR_MESSAGES[error.code];
  }
  if (error instanceof Error) {
    return LEGACY_EVOLUTION_ERRORS[error.message] || error.message;
  }
  return fallback;
}
