import type {
  BioResponse, ClaimRef, ContextsResponse, DemoInfo, ExcerptResponse, FalsificationResponse,
  AnswerResponse, FeedbackList, FeedbackRecord, FeedbackVerdict, Health, ImportReport, MatrixPair, MatrixResponse,
  PrismaResponse, RunCreated, RunListItem, RunSummary, SearchKind, SearchResponse, Settings, SettingsPatch,
  SettingsTest, SetupStatus, UsageTotals, WaveFrame, RunData, PaperRef, ProofRef,
} from '../types';

export const health: Health = { status: 'ok', version: '0.1.0', demo: true };

export const healthDeep: Health = {
  ...health,
  model: 'demo',
  checks: { database: 'ok', artifacts: 'ok', frontend: 'ok', model_key: 'demo', lake: 'missing' },
};

export const demoInfo: DemoInfo = {
  question: 'Переносится ли угнетение MDM2 с мышиной модели на человеческие клетки при той же дозе?',
  topic_id: 'topic-mdm2-transfer',
  paper_ids: ['demo-nutlin-01', 'demo-nutlin-02', 'demo-nutlin-03', 'demo-nutlin-04', 'demo-nutlin-05', 'demo-nutlin-06', 'demo-nutlin-07', 'demo-nutlin-08'],
  bio_curies: ['UniProt:P23804', 'UniProt:Q00987', 'CHEMBL:CHEMBL191334'],
  target_organism: 'NCBITaxon:9606',
};

export const runId = 'run-demo-01';
export const plan: RunSummary['plan'] = {
  domain: 'biomed', year_from: 2018, year_to: 2026, max_abstracts: 300,
  max_fulltexts: 40, token_budget: 500000,
};
export const runCreated: RunCreated = { run_id: runId, status: 'running', plan };

const prismaSummary = { identified: 8, screened: 8, eligible: 5, included: 4, excluded: 4 };

export const summary: RunSummary = {
  run_id: runId,
  status: 'completed',
  question: demoInfo.question,
  plan,
  created_at: '2026-12-06T02:00:00Z',
  finished_at: '2026-12-06T02:01:12Z',
  error: null,
  prisma: { ...prismaSummary, stages: prismaSummary, summary: prismaSummary },
  spend: { prompt_tokens: 184000, completion_tokens: 200, extractor_calls: 96, resumed_papers: 2, rejected_claims: 34 },
  spend_live: { prompt_tokens: 184000, completion_tokens: 200, extractor_calls: 96 },
  counters: { waves: 3 },
  topic_id: demoInfo.topic_id,
  manifest_sha256: '6f2a9d1c4b8e7305a2f6c9d0e4b7183f5a2c9d6e8b1f4307c5a9d2e6f8b0c134',
  error_message: null,
  zoom_status: 'idle',
  zoom_error: null,
  warnings: [],
  restored: false,
};

//: The stand mutates its one summary when a test cancels it; these are the
//: pristine numbers resetDemo puts back between tests.
const baseSpend = { ...summary.spend };
const baseSpendLive: UsageTotals = {
  ...(summary.spend_live ?? { prompt_tokens: 0, completion_tokens: 0, extractor_calls: 0 }),
};

export const runs: RunListItem[] = [
  { run_id: runId, question: demoInfo.question, status: 'completed', created_at: summary.created_at },
  { run_id: 'run-demo-00', question: 'Какие ингибиторы ROCK селективны в первичных RPE?', status: 'completed', created_at: '2026-12-05T18:20:00Z' },
];

export const events: WaveFrame[] = [
  { kind: 'wave', id: '1', stage: 'wave_0_pool', message: 'Волна 0 · пул', counters: { pool: 8 } },
  { kind: 'usage', prompt_tokens: 61000, completion_tokens: 60, extractor_calls: 30 },
  { kind: 'wave', id: '2', stage: 'wave_1_abstract_map', message: 'Волна 1 · абстракты', counters: { papers: 8, claims: 7 } },
  { kind: 'usage', prompt_tokens: 184000, completion_tokens: 200, extractor_calls: 96 },
  { kind: 'wave', id: '3', stage: 'wave_2_deep_delta', message: 'Волна 2 · полные тексты', counters: { papers: 8, claims: 14, contexts: 2, zoom_claims: 3 } },
  { kind: 'done', status: 'completed', run_id: runId },
];

const paper1: PaperRef = { paper_id: 'demo-nutlin-01', title: 'подавление MDM2-зависимого роста опухоли у мышей', year: 2024, doi: '10.1000/lise.demo.01', pmid: '38000001', pmcid: 'PMC9000001', is_retracted: false };
const paper2: PaperRef = { paper_id: 'demo-nutlin-02', title: 'связь мишени без ответа p21 у людей', year: 2025, doi: null, pmid: null, pmcid: null, is_retracted: false };
const paper3: PaperRef = { paper_id: 'demo-nutlin-03', title: 'межвидовое масштабирование дозы (тезисы)', year: 2023, doi: null, pmid: null, pmcid: null, is_retracted: false };
const paper4: PaperRef = { paper_id: 'demo-nutlin-04', title: 'мета-анализ ингибиторов MDM2', year: 2026, doi: null, pmid: null, pmcid: null, is_retracted: false };
const paper7: PaperRef = { paper_id: 'demo-nutlin-07', title: 'отозванная статья о ксенографтной модели', year: 2021, doi: null, pmid: null, pmcid: null, is_retracted: true };

export const mouseQuote = 'the human samples retained baseline p21 levels despite comparable target occupancy';
const humanQuote = 'No dose-dependent increase in p21 was observed at concentrations up to 2 µM';
const metaQuote = 'Across nine studies the pooled standardised mean difference was 0.41 (95% CI 0.12 to 0.70)';
const abstractQuote = 'Murine doses did not predict human target engagement in this abstract-only dataset';

const sources: Record<string, string> = {
  'demo-nutlin-01': 'Male C57BL/6 mice received 10 mg/kg Nutlin-3a by oral gavage for 14 days. Tumour volume was measured twice weekly and p53 target induction was confirmed in peripheral blood. In parallel, primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h. Quantitative immunoblotting showed a 2.4-fold increase in MDM2 protein only in the murine samples, while the human samples retained baseline p21 levels despite comparable target occupancy. These results indicate that the dose–response is not transferable across species.',
  'demo-nutlin-02': 'Primary human fibroblasts were treated with 0.5 µM Nutlin-3a for 24 h. p21 induction was measured by quantitative immunoblotting in six independent donors. No dose-dependent increase in p21 was observed at concentrations up to 2 µM, and MDM2 target engagement was confirmed by nanoBRET. The authors note limited statistical power at the lowest dose.',
  'demo-nutlin-03': 'Conference abstract only. Murine doses did not predict human target engagement in this abstract-only dataset. Full methods and characterisation tables were not available.',
  'demo-nutlin-04': 'Nine preclinical studies were pooled using a random-effects model. Across nine studies the pooled standardised mean difference was 0.41 (95% CI 0.12 to 0.70). Heterogeneity was moderate and was partly explained by species.',
  'demo-nutlin-07': 'This article was retracted after the image analysis could not be reproduced. The editors noted that the reported tumour volumes could not be verified against the raw data.',
};

function offsets(paperId: string, quote: string): [number, number] {
  const start = sources[paperId].indexOf(quote);
  if (start < 0) throw new Error('demo fixture quote not found in artifact');
  return [start, start + quote.length];
}

function cite(id: string, token: string, quote: string, offsetsValue: [number, number], text: string, paper: PaperRef, tier: string, facets: ClaimRef['facets'], contextId: string | null): ClaimRef {
  return { claim_id: id, citation_token: token, quote, quote_offsets: offsetsValue, text, locator: 'Results, ¶ 4', evidence_tier: tier, facets, context_id: contextId, paper };
}

const claimA = cite('claim-a', 'demo-a1b2', mouseQuote, offsets('demo-nutlin-01', mouseQuote), 'Human cells retain baseline p21 despite MDM2 target occupancy', paper1, 'full_text', { system: 'Mus musculus → Homo sapiens', outcome: 'p21 induction', study_type: 'in vivo + ex vivo', dosage: '10 mg/kg / 0.5 µM' }, 'ctx-1');
const claimB = cite('claim-b', 'demo-d4e5', humanQuote, offsets('demo-nutlin-02', humanQuote), 'No p21 response in human fibroblasts at the working concentration', paper2, 'full_text', { system: 'Homo sapiens', outcome: 'p21 induction', study_type: 'in vitro', dosage: '0.5–2 µM' }, 'ctx-2');
const claimC = cite('claim-c', 'demo-7a8b', metaQuote, offsets('demo-nutlin-04', metaQuote), 'Pooled effect of MDM2 inhibition is positive but heterogeneous', paper4, 'full_text', { system: 'mixed models', outcome: 'tumour response', study_type: 'meta-analysis', dosage: 'varied' }, null);
const claimD = cite('claim-d', 'demo-1d2e', abstractQuote, offsets('demo-nutlin-03', abstractQuote), 'Murine doses did not predict human engagement', paper3, 'abstract', { system: 'cross-species', outcome: 'target engagement', study_type: 'conference abstract', dosage: 'not reported' }, null);
const retractedQuote = 'the reported tumour volumes could not be verified against the raw data';
const claimRetracted = cite('claim-r', 'demo-9f8e', retractedQuote, offsets('demo-nutlin-07', retractedQuote), 'Tumour volumes unsupported', paper7, 'full_text', { system: 'Mus musculus', outcome: 'tumour volume', study_type: 'xenograft', dosage: '10 mg/kg' }, null);

function proof(a: ClaimRef, b: ClaimRef, verdict: string, axes: Record<string, string>, chain: [string, string, string][]): ProofRef {
  return { a_citation: a.citation_token, b_citation: b.citation_token, verdict, axes, chain, evidence_tiers: [a.evidence_tier, b.evidence_tier] };
}

const allPairs: MatrixPair[] = [
  {
    verdict: 'contradiction', axes: ['dosage', 'population'],
    reason: 'Одинаковая занятость мишени, но разные исходы p21 в человеческой группе.',
    a: claimA, b: claimB,
    proof: proof(claimA, claimB, 'contradiction', { dosage: '10 mg/kg | 0.5 µM', population: 'Mus musculus | Homo sapiens' }, [
      ['a', 'entity', 'UniProt:P23804'], ['b', 'entity', 'UniProt:Q00987'], ['b', 'context', 'NCBITaxon:9606'],
    ]),
    group: 'Mus musculus → Homo sapiens · p21 · in vivo + ex vivo',
  },
  {
    verdict: 'conditional_divergence', axes: ['population'],
    reason: 'Объединённый эффект не воспроизводится в человеческих фибробластах.',
    a: claimC, b: claimB,
    proof: proof(claimC, claimB, 'conditional_divergence', { population: 'mixed models | Homo sapiens' }, [
      ['a', 'entity', 'UniProt:Q00987'], ['b', 'context', 'NCBITaxon:9606'],
    ]),
    group: 'mixed models · p21 · meta-analysis',
  },
  {
    verdict: 'contradiction', axes: ['study_type'],
    reason: 'Утверждение уровня абстракта нельзя сверить без методики.',
    a: claimA, b: claimD, proof: null,
    group: 'cross-species · target engagement · conference abstract',
  },
  {
    verdict: 'conditional_divergence', axes: ['dosage'],
    reason: 'Отозванная статья не может служить независимым подтверждением; пара оставлена для аудита.',
    a: claimC, b: claimRetracted,
    proof: proof(claimC, claimRetracted, 'conditional_divergence', { dosage: 'varied | 10 mg/kg' }, [
      ['a', 'entity', 'UniProt:Q00987'], ['b', 'paper', 'demo-nutlin-07'],
    ]),
    group: 'Mus musculus · tumour volume · xenograft',
  },
];

const tableQuote = 'No dose-dependent increase in p21 was observed at concentrations up to 2 µM';
const claimTable = cite(
  'claim-t', 'demo-table1', tableQuote, offsets('demo-nutlin-02', tableQuote),
  'The table reports the measured p21 panel at 2 µM',
  paper2, 'table',
  { system: 'Homo sapiens', outcome: 'p21 induction', study_type: 'in vitro', dosage: '2 µM' }, null,
);

let zoomed = false;

export function enableZoom(): void {
  zoomed = true;
}

export function zoom(_focusQuery: string): { run_id: string; status: string } {
  enableZoom();
  return { run_id: runId, status: 'running' };
}

/** The stand is one deterministic run; a cancel makes its summary truthful. */
export function cancelRun(): { run_id: string; status: string; stopped: string } {
  summary.status = 'cancelled';
  summary.error = 'cancelled';
  summary.finished_at = '2026-12-06T02:01:30Z';
  // A cancelled run has no manifest, so the manifest spend is empty and the
  // live counter is the only number the UI can honestly show.
  summary.spend = {};
  summary.spend_live = { prompt_tokens: 61000, completion_tokens: 60, extractor_calls: 30 };
  return { run_id: runId, status: 'cancelled', stopped: 'run' };
}

//: Append-only verdicts of this one stand. The run id is inherited from the
//: claim, exactly as the backend record_feedback does.
let feedbackRows: FeedbackRecord[] = [];
const feedbackClaims = [claimA, claimB, claimC, claimD, claimRetracted, claimTable];
const feedbackVerdicts: FeedbackVerdict[] = ['wrong', 'quote_mismatch', 'ok'];

export function sendFeedback(claimId: string, verdict: FeedbackVerdict, note?: string): FeedbackRecord {
  if (!feedbackVerdicts.includes(verdict)) {
    throw new Error('verdict must be one of wrong, quote_mismatch, ok');
  }
  if (note !== undefined && (typeof note !== 'string' || note.length > 2000)) {
    throw new Error('note must be a string of at most 2000 characters');
  }
  if (!feedbackClaims.some(claim => claim.claim_id === claimId)) throw new Error('unknown claim ' + claimId);
  const row: FeedbackRecord = {
    id: 'feedback-' + String(feedbackRows.length + 1),
    claim_id: claimId,
    verdict,
    note: note ?? null,
    run_id: runId,
    created_at: '2026-12-06T03:00:00Z',
  };
  feedbackRows = [...feedbackRows, row];
  return row;
}

export function runFeedback(runIdValue: string): FeedbackList {
  return { feedback: feedbackRows.filter(row => row.run_id === runIdValue) };
}

/** Reset the mutable stand state between E2E tests. */
export function resetDemo(): void {
  summary.status = 'completed';
  summary.error = null;
  summary.finished_at = '2026-12-06T02:01:12Z';
  summary.spend = { ...baseSpend };
  summary.spend_live = { ...baseSpendLive };
  for (const item of runs) item.status = 'completed';
  zoomed = false;
  feedbackRows = [];
}

export function matrix(evidence: 'all' | 'full_text'): MatrixResponse {
  const tablePair: MatrixPair = {
    verdict: 'contradiction', axes: ['dosage'],
    reason: 'Табличный факт: панель p21 при 2 µM подтверждает отсутствие ответа.',
    a: claimA, b: claimTable,
    proof: proof(claimA, claimTable, 'contradiction', { dosage: '10 mg/kg | 2 µM' }, [
      ['dosage:a', 'text:10 mg/kg', ''], ['dosage:b', 'text:2 µM', ''],
    ]),
    group: 'Homo sapiens · p21 induction · in vitro',
  };
  const pairs = zoomed ? [...allPairs, tablePair] : allPairs;
  const tiers = {
    full_text: pairs.filter(p => p.a.evidence_tier === 'full_text').length + pairs.filter(p => p.b.evidence_tier === 'full_text').length,
    table: zoomed ? 1 : 0,
    supplement: 0,
    abstract: pairs.filter(p => p.a.evidence_tier === 'abstract').length + pairs.filter(p => p.b.evidence_tier === 'abstract').length,
  };
  const visible = evidence === 'full_text'
    ? pairs.filter(p => p.a.evidence_tier !== 'abstract' && p.b.evidence_tier !== 'abstract')
    : pairs;
  return {
    run_id: runId,
    evidence,
    tiers: evidence === 'full_text' ? { ...tiers, abstract: 0 } : tiers,
    summary: {
      contradiction: visible.filter(p => p.verdict === 'contradiction').length,
      conditional_divergence: visible.filter(p => p.verdict === 'conditional_divergence').length,
      pairs: visible.length,
    },
    pairs: visible,
  };
}

export const contexts: ContextsResponse = {
  contexts: [
    {
      context_id: 'ctx-1', paper: paper1, name: 'Мышиная модель + человеческая ex vivo группа',
      system: 'Mus musculus → Homo sapiens', study_type: 'in vivo + ex vivo', intervention: 'Nutlin-3a 10 мг/кг, 14 дней',
      comparator: 'носитель', dosage_regime: '10 мг/кг per os; человеческая группа 0,5 мкМ', assay_method: 'количественный иммуноблот',
      sample_size: 'n=12 мышей; n=6 доноров', pitfalls: ['Межвидовые дозы не приравнены', 'Человеческая группа не имеет мощности для проверки модификации эффекта'],
      locator: 'Methods, ¶ 2', quote: 'primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h',
      quote_offsets: offsets('demo-nutlin-01', 'primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h'),
    },
    {
      context_id: 'ctx-2', paper: paper2, name: 'Человеческие фибробласты: дозировка и ответ',
      system: 'Homo sapiens', study_type: 'in vitro', intervention: 'Nutlin-3a 0,5–2 мкМ, 24 ч',
      comparator: 'DMSO', dosage_regime: '0,5–2 мкМ', assay_method: 'иммуноблот p21, nanoBRET',
      sample_size: 'n=6 доноров', pitfalls: ['Малая мощность на минимальной дозе'],
      locator: 'Methods, ¶ 1', quote: 'treated with 0.5 µM Nutlin-3a for 24 h',
      quote_offsets: offsets('demo-nutlin-02', 'treated with 0.5 µM Nutlin-3a for 24 h'),
    },
  ],
};

export const falsification: FalsificationResponse = {
  available: true,
  hypothesis_id: 'H-17',
  hypothesis: 'Угнетение MDM2 в мышиной рабочей дозе повышает p21 в человеческих клетках.',
  model: 'deterministic-demo',
  prompt_version: 'demo-1',
  claims_seen: 14,
  counterexamples: [
    { claim_id: 'claim-b', citation_token: 'demo-d4e5', relation: 'refutes', text: 'No p21 response in human fibroblasts at the working concentration', justification: 'Занятость мишени подтверждена; ответ отсутствует при 0,5–2 мкМ у шести доноров.' },
    { claim_id: 'claim-d', citation_token: 'demo-1d2e', relation: null, text: 'Murine doses did not predict human engagement', justification: 'Только тезисы; методика недоступна для проверки смещений.' },
  ],
  limitation: 'Человеческая группа не имеет мощности исключить малый эффект; данные уровня абстракта не являются полным текстом.',
  test: 'Парная кривая доз 0,1 / 0,5 / 2 мкМ на шести донорских фибробластах человека с nanoBRET занятости и иммуноблотом p21 в одних и тех же лунках; сравнение по занятости мишени обязательно до любого вывода о переносе дозы.',
};

export const prisma: PrismaResponse = {
  summary: prismaSummary,
  rows: [
    { paper_id: 'demo-nutlin-01', title: paper1.title, year: 2024, stage: 'included', reason: 'Полный текст, проверенные смещения', score: 0.91 },
    { paper_id: 'demo-nutlin-02', title: paper2.title, year: 2025, stage: 'included', reason: 'Полный текст, человеческий контекст', score: 0.87 },
    { paper_id: 'demo-nutlin-03', title: paper3.title, year: 2023, stage: 'included', reason: 'Только уровень абстракта', score: 0.62 },
    { paper_id: 'demo-nutlin-04', title: paper4.title, year: 2026, stage: 'included', reason: 'Мета-анализ, полный текст', score: 0.84 },
    { paper_id: 'demo-nutlin-05', title: 'скрининг ингибиторов MDM2 в клеточных линиях', year: 2022, stage: 'excluded', reason: 'Нет контекста исследования с дозой', score: 0.44 },
    { paper_id: 'demo-nutlin-06', title: 'комментарий к масштабированию дозы', year: 2019, stage: 'excluded', reason: 'Вне временного окна', score: 0.31 },
    { paper_id: 'demo-nutlin-07', title: paper7.title, year: 2021, stage: 'excluded', reason: 'Отозванная статья', score: 0.12 },
    { paper_id: 'demo-nutlin-08', title: 'доклинический пакет Nutlin-3a', year: 2020, stage: 'excluded', reason: 'Дублирующая когорта', score: 0.38 },
  ],
};

const sha = (c: string) => c.repeat(64);

export const bio: BioResponse = {
  enabled: true,
  target_organism: 'NCBITaxon:9606',
  curies: demoInfo.bio_curies,
  facts: [
    { subject_curie: 'UniProt:P23804', source_db: 'uniprot', source_release: '2026_05', record_uri: 'artifact://sha256/' + sha('a'), record_sha256: sha('a'), license: 'CC-BY-4.0', facet_kind: 'protein_domains', summary: 'Мышиный Mdm2: домен связывания p53 26–108; остаток Tyr47 отличается в человеческом сайте.', structured_data: { domains: [{ start: 26, end: 108 }], binding_site_residues: [47, 54] } },
    { subject_curie: 'UniProt:Q00987', source_db: 'uniprot', source_release: '2026_05', record_uri: 'artifact://sha256/' + sha('b'), record_sha256: sha('b'), license: 'CC-BY-4.0', facet_kind: 'protein_domains', summary: 'Человеческий MDM2: карман связывания p53, остатки 26–108.', structured_data: { domains: [{ start: 26, end: 108 }], binding_site_residues: [54] } },
    { subject_curie: 'CHEMBL:CHEMBL191334', source_db: 'chembl', source_release: '2026_04', record_uri: 'artifact://sha256/' + sha('c'), record_sha256: sha('c'), license: 'CC-BY-4.0', facet_kind: 'bioactivity_panel', summary: 'Nutlin-3: IC50 MDM2 0,13 мкМ; IC50 MDM4 0,09 мкМ в той же панели.', structured_data: { MDM2: { IC50_nM: 130 }, MDM4: { IC50_nM: 90 } } },
  ],
  skipped: [],
  flags: [
    { severity: 'high', kind: 'ortholog_site_mismatch', summary: 'Tyr47 мышиного Mdm2 не консервативен в человеческом сайте связывания p53: переносить контакт мышиного остатка нельзя.', supporting_claims: ['claim-a'], supporting_db_facts: ['uniprot:' + sha('a') + ':protein_domains', 'uniprot:' + sha('b') + ':protein_domains'] },
    { severity: 'high', kind: 'off_target_activity', summary: 'IC50 MDM4 (90 нМ) в 1 раз ниже рабочей концентрации MDM2 (0,5 мкМ): вывод о селективности небезопасен.', supporting_claims: ['claim-b'], supporting_db_facts: ['chembl:' + sha('c') + ':bioactivity_panel'] },
    { severity: 'medium', kind: 'low_structure_confidence', summary: 'pLDDT 62 вокруг остатка 47 в модели AlphaFold: локальная геометрия ненадёжна.', supporting_claims: ['claim-a'], supporting_db_facts: [] },
    { severity: 'info', kind: 'dosage_not_comparable', summary: 'Мышиные 10 мг/кг — массовая доза; её нельзя напрямую сравнивать с in vitro 0,5 мкМ.', supporting_claims: ['claim-a', 'claim-b'], supporting_db_facts: [] },
  ],
};

export const runData: RunData = { summary, matrix: matrix('all'), contexts, falsification, prisma, bio };

/** Same shape as lise_web.answer: bare [claim_id] markers, flat counters. */
export const answer: AnswerResponse = {
  format: 'markdown',
  markdown: [
    '# Answer',
    '## Question',
    demoInfo.question,
    '## Verdict',
    '**Короткий ответ:** выведенная на мышах доза не переносится на человеческие клетки напрямую: при сопоставимой занятости мишени сохраняется базовый p21 [claim-a] [claim-b].',
    '## Counters',
    '- подтверждено: 2',
    '- конфликтов: 5',
    '- нулевых результатов: 1',
    '- рисков переноса: 2',
    '## Conflicts by axis',
    '- population: мышиная модель даёт ответ p21, человеческие фибробласты — нет [claim-a] против [claim-b].',
    '- dosage: объединённый эффект положителен, но в человеческой группе отсутствует [claim-c] против [claim-b].',
    '## Nulls',
    '- в тезисах конгресса места проверки дозы нет [claim-d].',
    '## Transfer and off-target risks',
    '- доза 10 мг/кг несравнима с 0,5 мкМ in vitro [claim-a].',
    '- занятость MDM2 не гарантирует ответ p21 у людей [claim-b].',
    '## What to read',
    '| Источник | Уровень | Что проверить |',
    '| --- | --- | --- |',
    '| [claim-a] | полный текст | парная кривая дозы и p21 |',
    '| [claim-b] | полный текст | человеческие доноры, n=6 |',
    '## Limitations',
    'Человеческая группа имеет малую мощность на нижней дозе; выводы уровня абстракта не заменяют полный текст.',
  ].join('\n'),
  citations: [
    { claim_id: 'claim-a', paper_id: paper1.paper_id, locator: claimA.locator, quote_offsets: claimA.quote_offsets, quote: claimA.quote },
    { claim_id: 'claim-b', paper_id: paper2.paper_id, locator: claimB.locator, quote_offsets: claimB.quote_offsets, quote: claimB.quote },
    { claim_id: 'claim-c', paper_id: paper4.paper_id, locator: claimC.locator, quote_offsets: claimC.quote_offsets, quote: claimC.quote },
    { claim_id: 'claim-d', paper_id: paper3.paper_id, locator: claimD.locator, quote_offsets: claimD.quote_offsets, quote: claimD.quote },
  ],
  counts: { confirmed: 2, conflicts: 5, nulls: 1, risks: 2 },
  coverage: {
    identified: 8, screened: 8, eligible: 5, included: 4,
    full_text_claims: 4, abstract_claims: 2, table_claims: 0, supplement_claims: 0,
    compared_claims: 6, contradictions: 4, conditional_divergences: 1,
  },
  generated_at: '2026-12-06T02:01:12Z',
};

export const emptyAnswer: AnswerResponse = {
  format: 'markdown',
  markdown: '# Answer\n\n## Verdict\n\nОтвет пуст: в корпусе нет утверждений с проверенными смещениями.\n',
  citations: [],
  counts: { confirmed: 0, conflicts: 0, nulls: 0, risks: 0 },
  coverage: {
    identified: 0, screened: 0, eligible: 0, included: 0,
    full_text_claims: 0, abstract_claims: 0, table_claims: 0, supplement_claims: 0,
    compared_claims: 0, contradictions: 0, conditional_divergences: 0,
  },
  generated_at: '2026-12-05T18:21:00Z',
};

export function answerFor(runIdValue: string): AnswerResponse {
  return runIdValue === runId ? answer : emptyAnswer;
}

/** Deterministic FTS-like ranking over the same fixtures the UI shows. */
export function search(query: string, kind: SearchKind, limit = 20): SearchResponse {
  const needle = query.trim().toLowerCase();
  const words = needle.split(/\s+/).filter(Boolean);
  const score = (text: string, index: number): number => {
    const hay = text.toLowerCase();
    if (!words.some(word => hay.includes(word))) return 0;
    const hits = words.filter(word => hay.includes(word)).length;
    return Math.max(0.1, Number((0.95 - index * 0.07 + hits * 0.01).toFixed(2)));
  };
  const rows = kind === 'claims'
    ? [claimA, claimB, claimC, claimD, claimRetracted, claimTable].map((claim, index) => ({
      id: claim.claim_id, kind: 'claim' as const, title: claim.text,
      snippet: '«' + claim.quote + '» · ' + claim.paper.title,
      score: score(claim.text + ' ' + claim.quote + ' ' + claim.paper.title, index),
    }))
    : prisma.rows.map((row, index) => ({
      id: row.paper_id, kind: 'paper' as const, title: row.title,
      snippet: row.reason + ' · ' + row.stage,
      score: score(row.title + ' ' + row.reason, index),
    }));
  const results = rows.filter(row => row.score > 0).sort((a, b) => b.score - a.score).slice(0, Math.max(1, Math.min(20, limit)));
  return { query, kind, results, count: results.length, next_cursor: null };
}

const extraPaperFields = {
  license: 'CC-BY-4.0', allowed_use: 'attribution',
  retraction_checked_at: '2026-12-06T00:00:00Z', artifact_sha256: sha('d'),
};

const papersById = [paper1, paper2, paper3, paper4, paper7];

export function getExcerpt(paperId: string, start: number, end: number, pad: number): ExcerptResponse | null {
  const text = sources[paperId];
  if (!text || !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end > text.length) return null;
  const safePad = Math.min(2000, Math.max(0, pad));
  const contextStart = Math.max(0, start - safePad);
  const contextEnd = Math.min(text.length, end + safePad);
  const paper = papersById.find(p => p.paper_id === paperId) ?? null;
  if (!paper) return null;
  return {
    paper: { ...paper, ...extraPaperFields },
    start, end, quote: text.slice(start, end),
    context_start: contextStart, context_end: contextEnd,
    context_text: text.slice(contextStart, contextEnd), artifact_chars: text.length,
    locator: 'Results, ¶ 4',
    claims: [claimA, claimB, claimC, claimD, claimRetracted].filter(c => c.paper.paper_id === paperId),
  };
}

export const bibtex = [
  '@article{lise-demo-2026,',
  '  title   = {Cross-species transfer of MDM2 inhibition},',
  '  author  = {lise demo corpus},',
  '  year    = {2026},',
  '  note    = {offline demo fixture}',
  '}',
].join('\n') + '\n';

export const packBytes = new TextEncoder().encode('LISE\npack-format: 1\ntopic: topic-mdm2-transfer\n');

// Setup/settings stand. No real key and no real provider: only the env var name
// is exposed, and a submitted key is never echoed back or stored here.
export const settings: Settings = {
  model: 'demo-model',
  base_url: 'http://127.0.0.1:11434/v1',
  api_key_env: 'LISE_LLM_API_KEY', // pragma: allowlist secret — env var name, not a value
  key_configured: false,
  lang: 'ru',
  data_dir: '/data/lise',
  config_path: '/data/lise/config.toml',
  version: '0.1.0',
};

export const settingsTest: SettingsTest = { ok: true, model: settings.model, latency_ms: 42, error: null };

export const setupStatus: SetupStatus = {
  needs_setup: true,
  data_dir: settings.data_dir,
  config_path: settings.config_path,
  papers: 0,
  model_configured: true,
  key_configured: false,
  lang: 'ru',
  version: '0.1.0',
};

export function saveSettings(patch: SettingsPatch): Settings {
  // The api_key patch is deliberately ignored in the response.
  return {
    ...settings,
    model: patch.model ?? settings.model,
    base_url: patch.base_url ?? settings.base_url,
    lang: patch.lang ?? settings.lang,
    data_dir: patch.data_dir ?? settings.data_dir,
  };
}

export function importPack(path: string): ImportReport {
  return { ok: true, path, imported: { paper: 3 }, links: 2, artifacts: 3, quotes_checked: 12 };
}
