import { InfoCircleOutlined } from '@/icons';
import { Switch } from '@/components/ui/switch';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';
import type { CapabilityScope } from '@/types';

export type CapabilityScopeResourceType = 'tool' | 'skill' | 'sop' | 'knowledge_base';

const SOP_SPECIFIC_SCOPE_DESCRIPTIONS: Record<CapabilityScopeResourceType, string> = {
  tool: 'SOP Only: the tool can be invoked only when specified in an SOP step.',
  skill: 'SOP Only: the skill can be invoked only when specified in an SOP step.',
  sop: 'SOP-only: excluded from general intent matching and slash-command discovery, and callable only when explicitly referenced by another SOP node.',
  knowledge_base: 'SOP Only: the knowledge base can be invoked only when specified in an SOP step.',
};

const SOP_SPECIFIC_INLINE_DESCRIPTIONS: Record<CapabilityScopeResourceType, string> = {
  tool: 'Available only when the relevant tool is specified in an SOP step.',
  skill: 'Available only when the relevant skill is specified in an SOP step.',
  sop: 'Can only be called explicitly as a nested SOP and will not trigger automatically.',
  knowledge_base: 'Available only when the relevant knowledge base is specified in an SOP step.',
};

export function normalizeCapabilityScope(value: unknown): CapabilityScope {
  return value === 'sop_specific' || value === 'sop-specific' ? 'sop_specific' : 'general';
}

export function capabilityScopeLabel(value: unknown): string {
  return normalizeCapabilityScope(value) === 'sop_specific' ? 'SOP Only' : 'General';
}

export function CapabilityScopeBadge({
  value,
  className,
}: {
  value: unknown;
  className?: string;
}) {
  const scope = normalizeCapabilityScope(value);
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-[10px] py-[4px] text-[10px] leading-none whitespace-nowrap',
        scope === 'sop_specific'
          ? 'bg-[#fff2e5] text-[#c65f00]'
          : 'bg-[#edf4ff] text-[#1a71ff]',
        className,
      )}
    >
      {capabilityScopeLabel(scope)}
    </span>
  );
}

export function CapabilityScopeControl({
  value,
  onChange,
  disabled = false,
  className,
  compact = false,
  resourceType,
}: {
  value: CapabilityScope;
  onChange: (value: CapabilityScope) => void;
  disabled?: boolean;
  className?: string;
  compact?: boolean;
  resourceType: CapabilityScopeResourceType;
}) {
  const isSopSpecific = normalizeCapabilityScope(value) === 'sop_specific';
  return (
    <div
      className={cn(
        'flex items-center justify-between gap-[16px] rounded-[12px] border border-[#eceef1] bg-[#fafbfc]',
        compact ? 'px-[12px] py-[10px]' : 'px-[14px] py-[12px]',
        className,
      )}
    >
      <div className="min-w-0">
        <div className="flex items-center gap-[6px]">
          <span className="text-[13px] font-medium text-[#18181a]">Capability Scope</span>
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label="View SOP-only scope details"
                className="inline-flex size-[18px] shrink-0 items-center justify-center rounded-full text-[#8b93a7] outline-none transition-colors hover:text-[#18181a] focus-visible:ring-2 focus-visible:ring-[#1a71ff]/40"
              >
                <InfoCircleOutlined className="size-[14px]" />
              </button>
            </TooltipTrigger>
            <TooltipContent side="top" align="start" className="max-w-[360px] leading-[1.55]">
              {SOP_SPECIFIC_SCOPE_DESCRIPTIONS[resourceType]}
            </TooltipContent>
          </Tooltip>
        </div>
        {!compact && (
          <p className="mt-[2px] text-[12px] leading-[1.55] text-[#858b9c]">
            {isSopSpecific ? SOP_SPECIFIC_INLINE_DESCRIPTIONS[resourceType] : 'Available for autonomous use in chat and SOP execution.'}
          </p>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-[8px]">
        <span className={cn('text-[12px]', !isSopSpecific ? 'font-medium text-[#18181a]' : 'text-[#858b9c]')}>
          General
        </span>
        <Switch
          checked={isSopSpecific}
          disabled={disabled}
          aria-label="Toggle capability scope"
          onCheckedChange={(checked) => onChange(checked ? 'sop_specific' : 'general')}
        />
        <span className={cn('text-[12px]', isSopSpecific ? 'font-medium text-[#18181a]' : 'text-[#858b9c]')}>
          SOP Only
        </span>
      </div>
    </div>
  );
}
