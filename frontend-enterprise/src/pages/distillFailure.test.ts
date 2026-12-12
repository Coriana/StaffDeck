import { describe, expect, it } from 'vitest';

import { buildDistillFailure } from './distillFailure';

describe('distill failure details', () => {
  it('preserves the provider error and extracts its code', () => {
    const failure = buildDistillFailure(
      'LLM provider request failed (APIConnectionError); message=Connection error; provider_code=upstream_timeout',
      'distill',
    );

    expect(failure).toEqual({
      code: 'upstream_timeout',
      detail:
        'LLM provider request failed (APIConnectionError); message=Connection error; provider_code=upstream_timeout',
      stage: 'SOP draft generation',
      summary: 'Generation Failed',
    });
  });

  it('provides an actionable fallback without inventing an error code', () => {
    expect(buildDistillFailure('Rewrite failed. The current draft is unchanged.', 'rewrite')).toEqual({
      code: undefined,
      detail: 'The upstream service did not return error details. Check the selected model configuration and service logs.',
      stage: 'SOP partial rewrite',
      summary: 'Rewrite Failed',
    });
  });
});
