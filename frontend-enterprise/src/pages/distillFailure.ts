export type DistillFailure = {
  code?: string;
  detail: string;
  stage: string;
  summary: string;
};

const GENERIC_FAILURE_DETAILS = new Set([
  '',
  'Generation Failed',
  'Generation failed. The current draft is unchanged.',
  'Rewrite Failed',
  'Rewrite failed. The current draft is unchanged.',
]);

export function buildDistillFailure(
  error: unknown,
  kind: 'distill' | 'rewrite',
): DistillFailure {
  const rawDetail = error instanceof Error ? error.message : String(error || '').trim();
  const stage = kind === 'distill' ? 'SOP draft generation' : 'SOP partial rewrite';
  const summary = kind === 'distill' ? 'Generation Failed' : 'Rewrite Failed';
  const detail = GENERIC_FAILURE_DETAILS.has(rawDetail)
    ? 'The upstream service did not return error details. Check the selected model configuration and service logs.'
    : rawDetail;

  return {
    code: extractFailureCode(detail),
    detail,
    stage,
    summary,
  };
}

function extractFailureCode(detail: string): string | undefined {
  const explicit = detail.match(/(?:error[_ ]?code|provider_code|code)\s*[=:]\s*['"]?([\w.-]+)/i);
  if (explicit?.[1]) return explicit[1];

  const parenthesized = detail.match(/(?:request|provider)\s+failed\s+\(([^)]+)\)/i);
  if (parenthesized?.[1]) return parenthesized[1].trim();

  const stableCode = detail.match(/\b([A-Z][A-Z0-9_]{3,})\b/);
  return stableCode?.[1];
}
