import { useCallback, useEffect, useReducer, useRef } from 'react';
import { api, subscribe, type RunForm, type StreamHandlers } from '../api';
import type { BioResponse, ContextsResponse, FalsificationResponse, MatrixResponse, PrismaResponse, RunData, RunSummary, UsageTotals, WaveFrame } from '../types';

export type Phase = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'offline' | 'failed' | 'completed' | 'cancelled';

/** What the follow-up zoom is doing; a failed zoom never fakes a new matrix. */
export type ZoomState = 'idle' | 'running' | 'failed';

interface State {
  phase: Phase;
  runId: string | null;
  status: string;
  events: WaveFrame[];
  summary: RunSummary | null;
  data: RunData | null;
  error: string | null;
  evidence: 'all' | 'full_text';
  //: The matrix was loaded on Wave 1 and the deep read is still running.
  partial: boolean;
  zoom: ZoomState;
  zoomError: string | null;
  usage: UsageTotals;
}

type Action =
  | { type: 'phase'; phase: Phase }
  | { type: 'start'; runId: string }
  | { type: 'event'; frame: WaveFrame }
  | { type: 'usage'; usage: UsageTotals }
  | { type: 'status'; status: string }
  | { type: 'data'; data: RunData; partial: boolean }
  | { type: 'matrix'; matrix: MatrixResponse }
  | { type: 'error'; message: string }
  | { type: 'cancelled' }
  | { type: 'evidence'; evidence: 'all' | 'full_text' }
  | { type: 'zoom'; zoom: ZoomState }
  | { type: 'zoomFailed'; message: string }
  | { type: 'reset' };

const noUsage: UsageTotals = { prompt_tokens: 0, completion_tokens: 0, extractor_calls: 0 };

const initial: State = {
  phase: 'idle', runId: null, status: 'idle', events: [], summary: null,
  data: null, error: null, evidence: 'all', partial: false,
  zoom: 'idle', zoomError: null, usage: noUsage,
};

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'phase': return { ...state, phase: action.phase };
    case 'start': return { ...initial, runId: action.runId, status: 'running', evidence: state.evidence };
    case 'event': return { ...state, events: [...state.events, action.frame] };
    case 'usage': return { ...state, usage: action.usage };
    case 'status': return { ...state, status: action.status };
    case 'data': return {
      ...state, data: action.data, summary: action.data.summary,
      status: action.data.summary.status, partial: action.partial,
    };
    case 'matrix': return state.data ? { ...state, data: { ...state.data, matrix: action.matrix } } : state;
    case 'error': return { ...state, error: action.message, phase: 'failed' };
    case 'cancelled': return { ...state, phase: 'cancelled', status: 'cancelled', zoom: 'idle' };
    case 'evidence': return { ...state, evidence: action.evidence };
    case 'zoom': return { ...state, zoom: action.zoom, zoomError: action.zoom === 'running' ? null : state.zoomError };
    case 'zoomFailed': return { ...state, zoom: 'failed', zoomError: action.message };
    case 'reset': return { ...initial, evidence: state.evidence };
  }
}

const emptyBio: BioResponse = { enabled: false, target_organism: '', curies: [], facts: [], flags: [] };
const emptyFalsification: FalsificationResponse = { available: false };
const emptyMatrix: MatrixResponse = {
  run_id: '', evidence: 'all',
  tiers: { full_text: 0, table: 0, supplement: 0, abstract: 0 }, summary: {}, pairs: [],
};
const emptyContexts: ContextsResponse = { contexts: [] };
const emptyPrisma: PrismaResponse = { summary: {}, rows: [] };

const ZOOM_FAILED_MESSAGE = 'Уточнение не удалось: сервер вернул ошибку. Матрица оставлена прежней.';
const ZOOM_UNKNOWN_MESSAGE = 'Не удалось получить статус уточнения. Матрица не выдаётся за новую.';

export function useRun() {
  const [state, dispatch] = useReducer(reducer, initial);
  const generationRef = useRef(0);
  const disconnectRef = useRef<(() => void) | null>(null);
  const timerRef = useRef<number | null>(null);
  const retriesRef = useRef(0);
  const seenRef = useRef(new Set<string>());
  const lastIdRef = useRef('');
  const runIdRef = useRef<string | null>(null);
  const evidenceRef = useRef<'all' | 'full_text'>('all');
  evidenceRef.current = state.evidence;

  const disconnect = useCallback(() => {
    disconnectRef.current?.();
    disconnectRef.current = null;
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const loadData = useCallback(async (
    runId: string, generation: number, evidence: 'all' | 'full_text', partial = false,
  ) => {
    const [summary, matrix, contexts, falsification, prisma, bio] = await Promise.all([
      api.summary(runId).catch(() => null),
      api.matrix(runId, evidence).catch(() => emptyMatrix),
      api.contexts(runId).catch(() => emptyContexts),
      api.falsification(runId).catch(() => emptyFalsification),
      api.prisma(runId).catch(() => emptyPrisma),
      api.bio(runId).catch(() => emptyBio),
    ]);
    if (generation !== generationRef.current || !summary) return;
    dispatch({ type: 'data', data: { summary, matrix, contexts, falsification, prisma, bio }, partial });
  }, []);

  const connect = useCallback((runId: string, generation: number, retrying = false) => {
    disconnect();
    runIdRef.current = runId;
    dispatch({ type: 'phase', phase: retrying ? 'reconnecting' : 'connecting' });

    const scheduleRetry = () => {
      if (generation !== generationRef.current) return;
      disconnect();
      if (retriesRef.current >= 4) {
        dispatch({ type: 'phase', phase: 'offline' });
        return;
      }
      const delay = Math.min(8000, 500 * 2 ** retriesRef.current++);
      dispatch({ type: 'phase', phase: 'reconnecting' });
      timerRef.current = window.setTimeout(() => connect(runId, generation, true), delay);
    };

    const handlers: StreamHandlers = {
      onWave(frame, id) {
        if (generation !== generationRef.current) return;
        if (id && seenRef.current.has(id)) return;
        if (id) seenRef.current.add(id);
        lastIdRef.current = id;
        retriesRef.current = 0;
        dispatch({ type: 'event', frame });
        dispatch({ type: 'phase', phase: 'live' });
        if (frame.stage === 'wave_1_abstract_map') {
          // The abstract map is evidence already: show it while the deep read
          // runs instead of an empty screen, and say that Wave 2 is pending.
          void loadData(runId, generation, evidenceRef.current, true);
        } else if (frame.stage === 'section_zoom') {
          dispatch({ type: 'zoom', zoom: 'idle' });
          void loadData(runId, generation, evidenceRef.current, false);
        }
      },
      onUsage(usage) {
        if (generation !== generationRef.current) return;
        dispatch({ type: 'usage', usage });
      },
      onDone(frame) {
        if (generation !== generationRef.current) return;
        disconnect();
        dispatch({ type: 'status', status: frame.status });
        if (frame.status === 'cancelled') dispatch({ type: 'cancelled' });
        else dispatch({ type: 'phase', phase: 'completed' });
        void loadData(runId, generation, evidenceRef.current, false);
      },
      onErrorFrame(detail) {
        if (generation !== generationRef.current) return;
        disconnect();
        dispatch({ type: 'error', message: detail || 'Запуск завершился ошибкой. Начните новый запуск.' });
      },
      onTransportError: scheduleRetry,
    };
    disconnectRef.current = subscribe(runId, handlers, lastIdRef.current);
  }, [disconnect, loadData]);

  const pollZoom = useCallback(async (runId: string, generation: number): Promise<boolean> => {
    // The zoom runs on the server after the 202 and the run's SSE stream is
    // already closed, so its frames cannot reach this page. The summary is the
    // one authority: polling it tells success, failure and staleness apart.
    let misses = 0;
    for (let attempt = 0; attempt < 60; attempt += 1) {
      await new Promise(resolve => window.setTimeout(resolve, 700));
      if (generation !== generationRef.current) return false;
      const summary = await api.summary(runId).catch(() => null);
      // The await above may have outlived the run this poll belongs to.
      if (generation !== generationRef.current) return false;
      if (!summary) {
        misses += 1;
        if (misses >= 5) break;
        continue;
      }
      misses = 0;
      if (summary.zoom_status === 'running') continue;
      if (summary.zoom_status === 'failed') {
        dispatch({ type: 'zoomFailed', message: ZOOM_FAILED_MESSAGE });
        return false;
      }
      await loadData(runId, generation, evidenceRef.current, false);
      dispatch({ type: 'zoom', zoom: 'idle' });
      return true;
    }
    dispatch({ type: 'zoomFailed', message: ZOOM_UNKNOWN_MESSAGE });
    return false;
  }, [loadData]);

  const startRun = useCallback(async (form: RunForm) => {
    const generation = ++generationRef.current;
    disconnect();
    seenRef.current.clear();
    lastIdRef.current = '';
    retriesRef.current = 0;
    dispatch({ type: 'reset' });
    dispatch({ type: 'phase', phase: 'connecting' });
    try {
      const created = await api.createRun(form);
      if (generation !== generationRef.current) return;
      dispatch({ type: 'start', runId: created.run_id });
      connect(created.run_id, generation);
    } catch (error) {
      if (generation !== generationRef.current) return;
      dispatch({ type: 'error', message: error instanceof Error ? error.message : 'Не удалось начать запуск.' });
    }
  }, [connect, disconnect]);

  const openRun = useCallback(async (runId: string) => {
    const generation = ++generationRef.current;
    disconnect();
    seenRef.current.clear();
    lastIdRef.current = '';
    retriesRef.current = 0;
    dispatch({ type: 'start', runId });
    try {
      const summary = await api.summary(runId);
      if (generation !== generationRef.current) return;
      dispatch({ type: 'status', status: summary.status });
      if (summary.status === 'completed') {
        dispatch({ type: 'phase', phase: 'completed' });
        void loadData(runId, generation, evidenceRef.current);
        // A zoom may still be running from another tab; its status is the
        // server's, so keep polling instead of showing an idle button.
        if (summary.zoom_status === 'running') {
          dispatch({ type: 'zoom', zoom: 'running' });
          void pollZoom(runId, generation);
        }
      } else if (summary.status === 'cancelled') {
        dispatch({ type: 'cancelled' });
        void loadData(runId, generation, evidenceRef.current);
      } else if (summary.status === 'failed') {
        dispatch({ type: 'error', message: summary.error_message || summary.error || 'Запуск завершился ошибкой. Начните новый запуск.' });
        // A failed run still has a pool, a PRISMA log and its bibliography:
        // the tabs and the export stay available next to the error.
        void loadData(runId, generation, evidenceRef.current);
      } else {
        connect(runId, generation);
      }
    } catch (error) {
      if (generation !== generationRef.current) return;
      dispatch({ type: 'error', message: error instanceof Error ? error.message : 'Не удалось загрузить запуск.' });
    }
  }, [connect, disconnect, loadData, pollZoom]);

  const setEvidence = useCallback((evidence: 'all' | 'full_text') => {
    dispatch({ type: 'evidence', evidence });
    const runId = runIdRef.current;
    if (runId && state.data) {
      const generation = generationRef.current;
      void api.matrix(runId, evidence).then(matrix => {
        if (generation === generationRef.current) dispatch({ type: 'matrix', matrix });
      }).catch(() => { /* keep the last known matrix visible */ });
    }
  }, [state.data]);

  const zoom = useCallback(async (focusQuery: string) => {
    const runId = runIdRef.current;
    const focused = focusQuery.trim();
    if (!runId || !focused) return false;
    const generation = generationRef.current;
    dispatch({ type: 'zoom', zoom: 'running' });
    try {
      await api.zoom(runId, focused);
    } catch (error) {
      if (generation !== generationRef.current) return false;
      dispatch({ type: 'zoomFailed', message: error instanceof Error ? error.message : ZOOM_FAILED_MESSAGE });
      return false;
    }
    return pollZoom(runId, generation);
  }, [pollZoom]);

  const cancel = useCallback(async () => {
    const runId = runIdRef.current;
    if (!runId) return;
    const generation = generationRef.current;
    let answer: { status: string; stopped?: string } | null;
    try {
      answer = await api.cancelRun(runId);
    } catch (error) {
      if (generation !== generationRef.current) return;
      dispatch({ type: 'error', message: error instanceof Error ? error.message : 'Не удалось остановить запуск.' });
      return;
    }
    if (generation !== generationRef.current) return;
    // A 204 means nothing was running (the run finished first); a 202 can also
    // report a finished run whose zoom was stopped. The summary is the one
    // authority for the phase, so a finished run never becomes "cancelled".
    const status = answer?.status ?? (await api.summary(runId).catch(() => null))?.status ?? '';
    if (generation !== generationRef.current) return;
    if (status === 'cancelled') dispatch({ type: 'cancelled' });
    else if (status === 'completed') dispatch({ type: 'phase', phase: 'completed' });
    else if (status === 'failed') dispatch({ type: 'error', message: 'Запуск завершился ошибкой.' });
    void loadData(runId, generation, evidenceRef.current, false);
  }, [loadData]);

  const retry = useCallback(() => {
    const runId = runIdRef.current;
    if (!runId) return;
    retriesRef.current = 0;
    connect(runId, generationRef.current, true);
  }, [connect]);

  const stop = useCallback(() => {
    generationRef.current++;
    disconnect();
    dispatch({ type: 'reset' });
  }, [disconnect]);

  useEffect(() => () => {
    generationRef.current++;
    disconnect();
  }, [disconnect]);

  return { state, startRun, openRun, setEvidence, zoom, cancel, retry, stop };
}
