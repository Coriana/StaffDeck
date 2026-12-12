// @vitest-environment jsdom

import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';


import EvolutionPanel from './EvolutionPanel';

type DeferredResponse = {
  promise: Promise<Response>;
  resolve: (body: unknown) => void;
};

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body),
  } as Response;
}

function deferredResponse(): DeferredResponse {
  let resolvePromise: (response: Response) => void = () => {};
  const promise = new Promise<Response>((resolve) => {
    resolvePromise = resolve;
  });
  return {
    promise,
    resolve: (body) => resolvePromise(jsonResponse(body)),
  };
}

function proposal(id: string, resourceName: string) {
  return {
    id,
    resource_type: 'sop',
    resource_name: resourceName,
    resource_key: `sop:${id}`,
    status: 'ready_for_review',
    risk_level: 'low',
    hypothesis: `${resourceName} improvement hypothesis`,
    rationale: 'From real feedback',
    expected_outcome: 'Improve execution quality',
    source_feedback_ids: ['feedback-1'],
    evidence: [],
    diff: [],
    evaluation: {},
    created_at: '2026-08-20T00:00:00Z',
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('EvolutionPanel employee switching', () => {
  it('hides the previous employee proposals while the next employee is loading', async () => {
    const agentBResponse = deferredResponse();
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/agents/agent-a/')) {
        return Promise.resolve(jsonResponse([proposal('proposal-a', 'Employee A proposal')]));
      }
      if (url.includes('/agents/agent-b/')) return agentBResponse.promise;
      return Promise.resolve(jsonResponse([]));
    }));

    const { rerender } = render(
      <>
        <EvolutionPanel agentId="agent-a" />
      </>,
    );
    expect(await screen.findByText('Employee A proposal')).toBeTruthy();

    rerender(
      <>
        <EvolutionPanel agentId="agent-b" />
      </>,
    );

    expect(screen.queryByText('Employee A proposal')).toBeNull();
  });

  it('ignores a previous employee response that arrives after the current employee response', async () => {
    const agentAResponse = deferredResponse();
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/agents/agent-a/')) return agentAResponse.promise;
      if (url.includes('/agents/agent-b/')) {
        return Promise.resolve(jsonResponse([proposal('proposal-b', 'Employee B proposal')]));
      }
      return Promise.resolve(jsonResponse([]));
    }));

    const { rerender } = render(
      <>
        <EvolutionPanel agentId="agent-a" />
      </>,
    );
    rerender(
      <>
        <EvolutionPanel agentId="agent-b" />
      </>,
    );
    expect(await screen.findByText('Employee B proposal')).toBeTruthy();

    await act(async () => {
      agentAResponse.resolve([proposal('proposal-a', 'Employee A proposal')]);
      await Promise.resolve();
    });

    expect(screen.queryByText('Employee A proposal')).toBeNull();
    expect(screen.getByText('Employee B proposal')).toBeTruthy();
  });
});
