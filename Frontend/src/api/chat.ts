/**
 * Chat API — live backend (`app/routes/chat.py`). `sendQuery` is the single
 * entry point for the message stream; `flagAnswer` feeds the trust footer
 * (specs/10 §2). Swap seam: components never know the endpoint shape.
 *
 * `sendQuery` reads the SSE answer stream (`POST /chat/stream`) so callers
 * get live stage callbacks plus incremental answer-text deltas while
 * waiting; the resolved value is the same `PipelineOutput` as the unary
 * endpoint, and quota 429s surface as the same `ApiError` the composer
 * already handles.
 */
import { normalizeVisual, type VisualOutput } from '../types/chat';
import { sessionGuard } from '../lib/account-storage';
import { storedDeviceId } from '../features/auth/device-id';
import { useAuthStore } from '../features/auth/auth-store';
import { guest } from './auth';
import { ApiError, apiUrl, authHeaders, http } from '../lib/http';
import {
  normalizePipelineOutput,
  type ChatRequest,
  type FlagRequest,
  type FlagResponse,
  type PipelineOutput,
} from '../types';

export type QueryStageHandler = (stage: string) => void;
export type QueryTextHandler = (delta: string) => void;

export type QueryVisualHandler = (visual: VisualOutput) => void;

interface StreamEvent {
  visual?: unknown;
  stage?: string;
  text?: string;
  result?: PipelineOutput;
  error?: string;
}

async function readStream(
  response: Response,
  onStage?: QueryStageHandler,
  onText?: QueryTextHandler,
  onVisual?: QueryVisualHandler,
): Promise<PipelineOutput> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error('Streaming is not supported in this browser.');
  const decoder = new TextDecoder();
  let buffer = '';

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() ?? '';
    for (const frame of frames) {
      const line = frame.split('\n').find((part) => part.startsWith('data: '));
      if (!line) continue;
      let event: StreamEvent;
      try {
        event = JSON.parse(line.slice('data: '.length)) as StreamEvent;
      } catch {
        continue;
      }
      if (event.stage && onStage) onStage(event.stage);
      if (typeof event.text === 'string' && event.text && onText) onText(event.text);
      if (event.visual && onVisual) {
        const visual = normalizeVisual(event.visual);
        if (visual) onVisual(visual);
      }
      if (event.error) throw new Error(event.error);
      if (event.result) {
        await reader.cancel().catch(() => undefined);
        const result = normalizePipelineOutput(event.result);
        if (!result) throw new Error('The answer contained an invalid visual payload.');
        return result;
      }
    }
  }
  throw new Error('The answer stream ended before a result arrived.');
}

export async function sendQuery(
  body: ChatRequest,
  onStage?: QueryStageHandler,
  onText?: QueryTextHandler,
  onVisual?: QueryVisualHandler,
): Promise<PipelineOutput> {
  const controller = new AbortController();
  const deadline = setTimeout(() => controller.abort(), 120_000);
  try {
    return await requestAnswer(body, controller.signal, onStage, onText, onVisual);
  } catch (error) {
    if (controller.signal.aborted) {
      throw new ApiError(408, { detail: 'The answer took over two minutes. Try again or narrow your question.' });
    }
    throw error;
  } finally {
    clearTimeout(deadline);
  }
}

async function requestAnswer(
  body: ChatRequest,
  signal: AbortSignal,
  onStage?: QueryStageHandler,
  onText?: QueryTextHandler,
  onVisual?: QueryVisualHandler,
): Promise<PipelineOutput> {
  const active = sessionGuard();
  const { user } = useAuthStore.getState();
  const post = () => {
    const headers = authHeaders();
    headers.set('Content-Type', 'application/json');
    return fetch(apiUrl('/chat/stream'), {
      method: 'POST',
      signal,
      headers,
      body: JSON.stringify(body),
    });
  };
  let response = await post();
  // Only retry a rejected request, and only for the original guest identity.
  if (response.status === 401 && user?.plan === 'guest' && active()) {
    const device = storedDeviceId();
    if (device) {
      const restored = await guest({ device_id: device });
      if (active() && restored.user.plan === 'guest' && restored.user.id === user.id) {
        useAuthStore.getState().setSession(restored);
        response = await post();
      }
    }
  }

  if (!response.ok) {
    let errorBody: unknown = null;
    try {
      errorBody = await response.json();
    } catch {
      // Non-JSON error body — leave null.
    }
    throw new ApiError(response.status, errorBody);
  }

  return readStream(response, onStage, onText, onVisual);
}

export function flagAnswer(body: FlagRequest): Promise<FlagResponse> {
  return http.post<FlagResponse>('/chat/flag', body);
}
