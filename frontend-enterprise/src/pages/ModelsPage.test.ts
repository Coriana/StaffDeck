import { describe, expect, it } from 'vitest';

import { ApiError } from '../api/client';
import { modelActionError, modelProviderErrorMessage } from './ModelsPage';

describe('model provider diagnostics', () => {
  it('renders upstream status, provider code, body and request id', () => {
    expect(modelProviderErrorMessage({
      code: 'MODEL_UPSTREAM_ERROR',
      message: 'provider failed',
      upstream_status: 422,
      provider_code: 'invalid_model',
      provider_message: 'model does not exist',
      upstream_body: '{"error":{"code":"invalid_model"}}',
      request_id: 'req_123',
    }, 'Test Failed')).toBe(
      'MODEL_UPSTREAM_ERROR; HTTP 422; Upstream error code: invalid_model; '
      + 'Upstream message: model does not exist; Upstream response: {"error":{"code":"invalid_model"}}; '
      + 'Request ID: req_123',
    );
  });

  it('reads structured provider diagnostics from a failed save response', () => {
    const error = new ApiError(502, JSON.stringify({
      detail: {
        code: 'MODEL_UPSTREAM_ERROR',
        message: 'provider failed',
        upstream_status: 400,
        provider_code: 'invalid_request',
        upstream_body: '{"error":"bad request"}',
      },
    }), 'Bad Gateway');

    expect(modelActionError(error, 'Failed to Save')).toContain(
      'MODEL_UPSTREAM_ERROR; HTTP 400; Upstream error code: invalid_request',
    );
    expect(modelActionError(error, 'Failed to Save')).toContain('Upstream response: {"error":"bad request"}');
  });

  it('localizes a stable model configuration error code', () => {
    const error = new ApiError(422, JSON.stringify({
      detail: 'MODEL_PROTOCOL_OPTIONS_INVALID',
    }), 'Unprocessable Entity');

    expect(modelActionError(error, 'Failed to Save')).toBe(
      'Invalid model protocol options. Check the API protocol and its options.',
    );
  });

  it('wraps an unknown stable error code instead of exposing a bare token', () => {
    const error = new ApiError(422, JSON.stringify({ detail: 'MODEL_NEW_FAILURE' }), '');

    expect(modelActionError(error, 'Failed to Save')).toBe('Operation failed (error code: MODEL_NEW_FAILURE)');
  });
});
