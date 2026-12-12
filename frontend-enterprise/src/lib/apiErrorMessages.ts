import { ApiError } from '@/api/client';

const STABLE_ERROR_CODE_PATTERN = /^[A-Z][A-Z0-9_]+$/;

const API_ERROR_MESSAGES: Record<string, string> = {
  MODEL_API_KEY_REQUIRED: 'Enter the model API key',
  MODEL_CONFIG_DISABLED: 'Enable this model before setting it as default',
  MODEL_CONFIG_VERIFICATION_REQUIRED: 'Test this model before enabling it or setting it as default',
  MODEL_DEFAULT_CONFLICT: 'The default model state has changed. Refresh and try again.',
  MODEL_EXTRA_BODY_UNSUPPORTED: 'The current API protocol does not support extra request parameters',
  MODEL_MAX_OUTPUT_TOKENS_INVALID: 'Max Tokens must be greater than 0',
  MODEL_PROTOCOL_OPTIONS_CONFLICT: 'Model protocol options conflict with extra request parameters. Configure them separately.',
  MODEL_PROTOCOL_OPTIONS_INVALID: 'Invalid model protocol options. Check the API protocol and its options.',
  MODEL_PROTOCOL_UNSUPPORTED: 'The current API protocol is not supported',
  MODEL_TEMPERATURE_INVALID: 'Temperature is outside the range allowed by the current protocol',
  MODEL_VERIFICATION_STALE: 'The model test state has changed. Test the model again.',
};

function stableErrorCode(value: unknown): string | undefined {
  return typeof value === 'string' && STABLE_ERROR_CODE_PATTERN.test(value)
    ? value
    : undefined;
}

function errorMessage(error: unknown): string {
  if (typeof error === 'string') return error;
  return error instanceof Error ? error.message : '';
}

export function apiErrorCode(error: unknown): string | undefined {
  if (error instanceof ApiError && error.code) return stableErrorCode(error.code);
  return stableErrorCode(errorMessage(error));
}

export function apiErrorMessage(error: unknown, fallback: string): string {
  const code = apiErrorCode(error);
  if (code && API_ERROR_MESSAGES[code]) return API_ERROR_MESSAGES[code];

  const message = errorMessage(error);
  if (code && message === code) return `Operation failed (error code: ${code})`;
  return message || fallback;
}
