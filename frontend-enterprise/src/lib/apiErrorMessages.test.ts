import { describe, expect, it } from 'vitest';

import { apiErrorMessage } from './apiErrorMessages';

describe('apiErrorMessage', () => {
  it('localizes a known stable error code passed as a raw string', () => {
    expect(apiErrorMessage('MODEL_PROTOCOL_OPTIONS_INVALID', 'Failed to Save')).toBe(
      'Invalid model protocol options. Check the API protocol and its options.',
    );
  });

  it('wraps an unknown stable error code without rewriting normal diagnostics', () => {
    expect(apiErrorMessage('SOME_NEW_BACKEND_FAILURE', 'Operation failed')).toBe(
      'Operation failed (error code: SOME_NEW_BACKEND_FAILURE)',
    );
    expect(apiErrorMessage('upstream request failed: timeout', 'Operation failed')).toBe(
      'upstream request failed: timeout',
    );
  });
});
