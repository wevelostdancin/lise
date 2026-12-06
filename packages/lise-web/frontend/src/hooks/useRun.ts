import { useCallback, useEffect, useReducer, useRef } from 'react';
import { api, subscribe, type RunForm, type StreamHandlers } from '../api';
import type { BioResponse, ContextsResponse, FalsificationResponse, MatrixResponse, PrismaResponse, RunData, RunSummary, WaveFrame } from '../types';

export type Phase = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'offline' | 'failed' | 'completed';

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
  zoom: 'idle' | 'running';
}

type Action =
  | { type: 'phase'; phase: Phase }
  | { type: 'start'; runId: string }
  | { type: 'event'; frame: WaveFrame }
  | { type: 'status'; status: string }
  | { type: 'data'; data: RunData; partial: boolean }
  | { type: 'matrix'; matrix: MatrixResponse }
  | { type: 'error'; message: string }
  | { type: 'evidence'; evidence: 'all' | 'full_text' }
  | { type: 'zoom'; zoom: 'idle' | 'running' }
  | { type: 'reset' };

const initial: State = {
  phase: 'idle', runId: null, status: 'idle', events: [], summary: null,
  data: null, error: null, evidence: 'all', partial: false, zoom: 'idle',
};

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'phase': return { ...state, phase: action.phase };
    case 'start': return { ...initial, runId: action.runId, status: 'running', evidence: state.evidence };
    case 'event': return { ...state, events: [...state.events, action.frame] };
    case 'status': return { ...state, status: action.status };
    case 'data': return {
      ...state, data: action.data, summary: action.data.summary,
      status: action.data.summary.status, partial: action.partial,
    };
    case 'matrix': return state.data ? { ...state, data: { ...state.data, matrix: action.matrix } } : state;
    case 'error': return { ...state, error: action.message, phase: 'failed' };
    case 'evidence': return { ...state, evidence: action.evidence };
    case 'zoom': return { ...state, zoom: action.zoom };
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

export function useRun() {
  const [state, dispatch] = useReducer(reducer, initial);
  const generationRef = useRef(0);
  const disconnectRef = useRef<(() => void) | null>(null);
  const timerRef = useRef<number | null>(null);
  const retriesRef = useRef(0);
  const seenRef = useRef(new Set<string>());
  const lastIdRef = useRef('');
  const runIdRef = useRef<string | null>(null);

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
          void loadData(runId, generation, state.evidence, true);
        } else if (frame.stage === 'section_zoom') {
          dispatch({ type: 'zoom', zoom: 'idle' });
          void loadData(runId, generation, state.evidence, false);
        }
      },
      onDone(frame) {
        if (generation !== generationRef.current) return;
        disconnect();
        dispatch({ type: 'status', status: frame.status });
        dispatch({ type: 'phase', phase: 'completed' });
        void loadData(runId, generation, state.evidence, false);
      },
      onErrorFrame(detail) {
        if (generation !== generationRef.current) return;
        disconnect();
        dispatch({ type: 'error', message: detail || 'Запуск завершился ошибкой. Начните новый запуск.' });
      },
      onTransportError: scheduleRetry,
    };
    disconnectRef.current = subscribe(runId, handlers, lastIdRef.current);
  }, [disconnect, loadData, state.evidence]);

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
        void loadData(runId, generation, state.evidence);
      } else if (summary.status === 'failed') {
        dispatch({ type: 'error', message: summary.error || 'Запуск завершился ошибкой до волны абстрактов. Начните новый запуск.' });
      } else {
        connect(runId, generation);
      }
    } catch (error) {
      if (generation !== generationRef.current) return;
      dispatch({ type: 'error', message: error instanceof Error ? error.message : 'Не удалось загрузить запуск.' });
    }
  }, [connect, disconnect, loadData, state.evidence]);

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
    const baseline = state.data?.matrix.pairs.length ?? 0;
    dispatch({ type: 'zoom', zoom: 'running' });
    try {
      await api.zoom(runId, focused);
    } catch {
      if (generation === generationRef.current) dispatch({ type: 'zoom', zoom: 'idle' });
      return false;
    }
    // The zoom runs on the server after the 202, and the run's SSE stream is
    // already closed (the run completed), so its frame cannot reach this page.
    // Poll the matrix until it grows, then stop: the user sees the new fact
    // without waiting for a stream event that will never arrive.
    for (let attempt = 0; attempt < 20; attempt += 1) {
      await new Promise(resolve => window.setTimeout(resolve, 700));
      if (generation !== generationRef.current) return false;
      const next = await api.matrix(runId, state.evidence).catch(() => null);
      if (!next) continue;
      if (next.pairs.length !== baseline || attempt === 19) {
        dispatch({ type: 'matrix', matrix: next });
        break;
      }
    }
    if (generation === generationRef.current) dispatch({ type: 'zoom', zoom: 'idle' });
    return true;
  }, [state.data, state.evidence]);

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

  return { state, startRun, openRun, setEvidence, zoom, retry, stop };
}
