/**
 * sendQuery stream reader — parses the SSE answer stream with a stubbed
 * fetch (no network): stage events, the final result, error events, and
 * non-2xx quota bodies.
 */
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../lib/http'
import { normalizePipelineOutput } from '../types'
import { sendQuery } from './chat'

function sseResponse(frames: string[]): Response {
  const text = frames.map((frame) => `data: ${frame}\n\n`).join('')
  const bytes = new TextEncoder().encode(text)
  let sent = false
  const body = {
    getReader: () => ({
      read: async () => {
        if (sent) return { done: true, value: undefined }
        sent = true
        return { done: false, value: bytes }
      },
      cancel: async () => undefined,
    }),
  }
  return { ok: true, status: 200, body } as unknown as Response
}

const OUTPUT = {
  answer: 'Streamed answer.',
  visuals: [],
  insights: [],
  summary: '',
  root_causes: [],
  recommendations: [],
  news_context: [],
  anomalies: [],
  confidence: 0.7,
  clarification: null,
  sql_query: null,
  data_preview: null,
  query_log_id: 'log-9',
}

describe('sendQuery stream', () => {
  it('keeps valid visuals and drops malformed visual data', () => {
    const output = normalizePipelineOutput({
      ...OUTPUT,
      visuals: [
        {
          visual_type: 'graph',
          title: 'Revenue',
          props: {
            chart_type: 'bar',
            labels: ['Jan', 'Feb'],
            datasets: [{ name: 'Revenue', values: [10, 12] }],
          },
        },
        {
          visual_type: 'graph',
          title: 'Broken',
          props: { chart_type: 'line', labels: [], datasets: [] },
        },
        { visual_type: 'unknown', title: 'Unsupported', props: {} },
      ],
    })

    expect(output?.visuals).toHaveLength(1)
    expect(output?.visuals[0].props).toEqual({
      chart_type: 'bar',
      labels: ['Jan', 'Feb'],
      datasets: [{ name: 'Revenue', values: [10, 12] }],
    })
  })

  it('emits stages in order and resolves the final result', async () => {
    const stages: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        sseResponse([
          JSON.stringify({ stage: 'evidence' }),
          JSON.stringify({ stage: 'judging' }),
          JSON.stringify({ stage: 'narrating' }),
          JSON.stringify({ result: OUTPUT }),
        ]),
      ),
    )
    try {
      const output = await sendQuery(
        { query: 'how is revenue?' },
        (stage) => stages.push(stage),
      )
      expect(stages).toEqual(['evidence', 'judging', 'narrating'])
      expect(output).toEqual(OUTPUT)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('throws the stream error event as a plain error', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        sseResponse([JSON.stringify({ error: 'Boom.' })]),
      ),
    )
    try {
      await expect(sendQuery({ query: 'q' })).rejects.toThrow('Boom.')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('throws quota 429s as ApiError like the unary endpoint', async () => {
    const body = { detail: 'Window exhausted.', contact_form: false }
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 429,
        json: async () => body,
      }),
    )
    try {
      await expect(sendQuery({ query: 'q' })).rejects.toMatchObject({
        status: 429,
      })
      await sendQuery({ query: 'q' }).catch((error: unknown) => {
        expect(error).toBeInstanceOf(ApiError)
      })
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('rejects when the stream ends with no result', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(sseResponse([JSON.stringify({ stage: 'x' })])),
    )
    try {
      await expect(sendQuery({ query: 'q' })).rejects.toThrow(
        'ended before a result',
      )
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('forwards text deltas to onText in order, then resolves the result', async () => {
    const deltas: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        sseResponse([
          JSON.stringify({ stage: 'narrating' }),
          JSON.stringify({ text: 'Streamed ' }),
          JSON.stringify({ text: 'answer.' }),
          JSON.stringify({ result: OUTPUT }),
        ]),
      ),
    )
    try {
      const output = await sendQuery(
        { query: 'how is revenue?' },
        undefined,
        (delta) => deltas.push(delta),
      )
      expect(deltas).toEqual(['Streamed ', 'answer.'])
      expect(output).toEqual(OUTPUT)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('ignores text events when no onText handler is given', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        sseResponse([
          JSON.stringify({ text: 'unseen' }),
          JSON.stringify({ result: OUTPUT }),
        ]),
      ),
    )
    try {
      const output = await sendQuery({ query: 'q' })
      expect(output).toEqual(OUTPUT)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

it('keeps the average metric when the provider has no trend direction', () => {
  const output = normalizePipelineOutput({
    ...OUTPUT,
    visuals: [{
      title: 'Average commits', visual_type: 'metric',
      props: { label: 'Average commits', value: 4.68, direction: null, change_pct: null },
    }],
  })
  expect(output?.visuals[0].props).toMatchObject({ value: 4.68, direction: 'flat', change_pct: null })
})

it('preserves aligned gaps and rejects malformed or mismatched series', () => {
  const output = normalizePipelineOutput({
    ...OUTPUT,
    visuals: [{
      title: 'Sales', visual_type: 'graph',
      props: {
        chart_type: 'line', labels: ['Jan', 'Feb', 'Mar'],
        datasets: [
          { name: 'Store', values: ['₹1,200', null, 0] },
          { name: 'Invalid', values: [1, 'unknown', 2] },
          { name: 'Short', values: [1, 2] },
        ],
      },
    }],
  })
  expect(output?.visuals[0].props).toMatchObject({
    datasets: [{ name: 'Store', values: [1200, null, 0] }],
  })
})

it.each(['same', 'different'])('only retries a rejected guest query for the same user (%s)', async id => {
  const { useAuthStore } = await import('../features/auth/auth-store')
  const { getOrCreateDeviceId } = await import('../features/auth/device-id')
  const device = getOrCreateDeviceId()
  const user = {id:'same', plan:'guest' as const, name:null, email:null}
  useAuthStore.getState().setSession({user, access_token:'expired',refresh_token:null,token_type:'bearer'})
  const mocked = vi.fn().mockResolvedValueOnce(new Response('{}',{status:401}))
    .mockResolvedValueOnce(Response.json({user:{...user,id}, access_token:'renewed',refresh_token:null}))
    .mockResolvedValueOnce(sseResponse([JSON.stringify({result:OUTPUT})]))
  vi.stubGlobal('fetch', mocked)
  try {
    const pending = sendQuery({query:'compare'})
    if (id === 'same') {
      await expect(pending).resolves.toMatchObject({answer:OUTPUT.answer})
      expect(mocked.mock.calls[2][1].headers.get('Authorization')).toBe('Bearer renewed')
    } else {
      await expect(pending).rejects.toMatchObject({status:401})
      expect(mocked).toHaveBeenCalledTimes(2)
    }
    expect(JSON.parse(mocked.mock.calls[1][1].body)).toEqual({device_id:device})
  } finally {
    vi.unstubAllGlobals()
    useAuthStore.getState().signOut()
  }
})

it('ends a stalled answer without automatically submitting another request', async () => {
  vi.useFakeTimers()
  const post = vi.fn((_url: string, options: RequestInit) =>
    new Promise<Response>((_, reject) => {
      options.signal?.addEventListener('abort', () => reject(new Error('aborted')))
    }))
  vi.stubGlobal('fetch', post)
  try {
    const result = expect(sendQuery({ query: 'q' })).rejects.toMatchObject({ status: 408 })
    await vi.advanceTimersByTimeAsync(120_000)
    await result
    expect(post).toHaveBeenCalledTimes(1)
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})

it('streams validated visuals and text before the final result across split SSE frames', async () => {
  const visual = { visual_type:'graph', title:'Sales', props:{
    chart_type:'bar', labels:['A','B'], datasets:[{name:'Sales', values:[12,20]}],
  }}
  const events = [{text:'Sales'}, {visual:{...visual,props:{}}}, {visual}, {result:{...OUTPUT, visuals:[visual]}}]
  const bytes = new TextEncoder().encode(events.map(e => 'data: ' + JSON.stringify(e) + '\r\n\r\n').join(''))
  const body = new ReadableStream({start(controller) {
    for (let i = 0; i < bytes.length; i += 9) controller.enqueue(bytes.slice(i,i+9))
    controller.close()
  }})
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
  try {
    const calls: string[] = []
    const result = await sendQuery({query:'chart'}, undefined, t => calls.push(t), v => calls.push(v.title))
    expect(calls).toEqual(['Sales','Sales'])
    expect(result.visuals).toHaveLength(1)
  } finally { vi.unstubAllGlobals() }
})
