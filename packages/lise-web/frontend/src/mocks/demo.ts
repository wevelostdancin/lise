import type {
  BioResponse, ClaimRef, ContextsResponse, DemoInfo, ExcerptResponse, FalsificationResponse,
  Health, MatrixPair, MatrixResponse, PrismaResponse, RunCreated, RunListItem, RunSummary,
  WaveFrame, RunData,
} from '../types';

export const health: Health = { status: 'ok', version: '0.1.0', demo: true };

export const demoInfo: DemoInfo = {
  question: 'Does MDM2 inhibition in mouse models translate to human cells at the same dose?',
  topic_id: 'topic-mdm2-transfer',
  paper_ids: ['paper-1', 'paper-2', 'paper-3', 'paper-4', 'paper-5', 'paper-6', 'paper-7', 'paper-8'],
  bio_curies: ['UniProt:P23804', 'UniProt:Q00987', 'CHEBI:46707'],
  target_organism: 'NCBITaxon:9606',
};

export const runId = 'run-demo-01';
export const plan: RunSummary['plan'] = {
  domain: 'biomed', year_from: 2018, year_to: 2026, max_abstracts: 300,
  max_fulltexts: 40, token_budget: 500000,
};

export const runCreated: RunCreated = { run_id: runId, status: 'running', plan };

export const summary: RunSummary = {
  run_id: runId,
  status: 'completed',
  question: demoInfo.question,
  plan,
  created_at: '2026-12-06T02:00:00Z',
  finished_at: '2026-12-06T02:01:12Z',
  error: null,
  prisma: { identified: 120, screened: 96, eligible: 42, included: 8, excluded: 34 },
  spend: { tokens: 184200, estimated_usd: 2.41, extractor_calls: 96 },
  counters: { abstracts_triaged: 96, full_texts_read: 8, rejections: 34, resumed: 2, waves: 3 },
  topic_id: demoInfo.topic_id,
  manifest_sha256: '6f2a9d1c4b8e7305a2f6c9d0e4b7183f5a2c9d6e8b1f4307c5a9d2e6f8b0c134',
};

export const runs: RunListItem[] = [
  { run_id: runId, question: demoInfo.question, status: 'completed', created_at: summary.created_at },
  { run_id: 'run-demo-00', question: 'Which ROCK inhibitors are selective in primary RPE?', status: 'completed', created_at: '2026-12-05T18:20:00Z' },
];

export const events: WaveFrame[] = [
  { kind: 'wave', id: '1', stage: 'wave_0_pool', message: 'Wave 0 · 120 records identified, 24 duplicates removed', counters: { identified: 120 } },
  { kind: 'wave', id: '2', stage: 'wave_1_abstract_map', message: 'Wave 1 · 96 abstracts triaged, 42 eligible', counters: { screened: 96, abstracts_triaged: 96 } },
  { kind: 'wave', id: '3', stage: 'wave_2_deep_delta', message: 'Wave 2 · 8 full texts read, 4 evidence pairs committed', counters: { full_texts_read: 8, pairs: 4 } },
  { kind: 'done', status: 'completed', run_id: runId },
];

const paper1 = { paper_id: 'paper-1', title: 'Nutlin-3a suppresses murine MDM2-driven tumour growth', year: 2024, doi: '10.1000/lise.2024.011', pmid: '38000001', pmcid: 'PMC1000001' };
const paper2 = { paper_id: 'paper-2', title: 'Target engagement without p21 response in human fibroblasts', year: 2025, doi: '10.1000/lise.2025.027', pmid: '38000002', pmcid: 'PMC1000002' };
const paper3 = { paper_id: 'paper-3', title: 'Cross-species dose scaling of MDM2 inhibitors (conference abstract)', year: 2023, doi: null, pmid: null, pmcid: null };
const paper4 = { paper_id: 'paper-4', title: 'Meta-analysis of MDM2 inhibition across preclinical models', year: 2026, doi: '10.1000/lise.2026.003', pmid: '38000004', pmcid: 'PMC1000004' };
const paper7 = { paper_id: 'paper-7', title: 'Retracted: Nutlin-3a effects in a xenograft model', year: 2021, doi: '10.1000/lise.2021.099', pmid: null, pmcid: null };

function cite(id: string, token: string, quote: string, offsets: [number, number], text: string, paper: ClaimRef['paper'], tier: string, facets: ClaimRef['facets'], contextId: string | null): ClaimRef {
  return { claim_id: id, citation_token: token, quote, quote_offsets: offsets, text, locator: 'Results, ¶ 4', evidence_tier: tier, facets, context_id: contextId, paper };
}

export const mouseQuote = 'the human samples retained baseline p21 levels despite comparable target occupancy';
const humanQuote = 'No dose-dependent increase in p21 was observed at concentrations up to 2 µM';
const metaQuote = 'Across nine studies the pooled standardised mean difference was 0.41 (95% CI 0.12 to 0.70)';
const abstractQuote = 'Murine doses did not predict human target engagement in this abstract-only dataset';

const sources: Record<string, string> = {
  'paper-1': 'Male C57BL/6 mice received 10 mg/kg Nutlin-3a by oral gavage for 14 days. Tumour volume was measured twice weekly and p53 target induction was confirmed in peripheral blood. In parallel, primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h. Quantitative immunoblotting showed a 2.4-fold increase in MDM2 protein only in the murine samples, while the human samples retained baseline p21 levels despite comparable target occupancy. These results indicate that the dose–response is not transferable across species.',
  'paper-2': 'Primary human fibroblasts were treated with 0.5 µM Nutlin-3a for 24 h. p21 induction was measured by quantitative immunoblotting in six independent donors. No dose-dependent increase in p21 was observed at concentrations up to 2 µM, and MDM2 target engagement was confirmed by nanoBRET. The authors note limited statistical power at the lowest dose.',
  'paper-3': 'Conference abstract only. Murine doses did not predict human target engagement in this abstract-only dataset. Full methods and characterisation tables were not available.',
  'paper-4': 'Nine preclinical studies were pooled using a random-effects model. Across nine studies the pooled standardised mean difference was 0.41 (95% CI 0.12 to 0.70). Heterogeneity was moderate and was partly explained by species.',
  'paper-7': 'This article was retracted after the image analysis could not be reproduced. The editors noted that the reported tumour volumes could not be verified against the raw data.',
};

function offsets(paperId: string, quote: string): [number, number] {
  const start = sources[paperId].indexOf(quote);
  if (start < 0) throw new Error('demo fixture quote not found in artifact');
  return [start, start + quote.length];
}

const claimA = cite('claim-a', 'tok-a1b2c3', mouseQuote, offsets('paper-1', mouseQuote), 'Human cells retain baseline p21 despite MDM2 target occupancy', paper1, 'full_text', { system: 'Mus musculus → Homo sapiens', outcome: 'p21 induction', study_type: 'in vivo + ex vivo', dosage: '10 mg/kg / 0.5 µM' }, 'ctx-1');
const claimB = cite('claim-b', 'tok-d4e5f6', humanQuote, offsets('paper-2', humanQuote), 'No p21 response in human fibroblasts at the working concentration', paper2, 'full_text', { system: 'Homo sapiens', outcome: 'p21 induction', study_type: 'in vitro', dosage: '0.5–2 µM' }, 'ctx-2');
const claimC = cite('claim-c', 'tok-7a8b9c', metaQuote, offsets('paper-4', metaQuote), 'Pooled effect of MDM2 inhibition is positive but heterogeneous', paper4, 'full_text', { system: 'mixed models', outcome: 'tumour response', study_type: 'meta-analysis', dosage: 'varied' }, null);
const claimD = cite('claim-d', 'tok-1d2e3f', abstractQuote, offsets('paper-3', abstractQuote), 'Murine doses did not predict human engagement', paper3, 'abstract', { system: 'cross-species', outcome: 'target engagement', study_type: 'conference abstract', dosage: 'not reported' }, null);
const claimRetracted = cite('claim-r', 'tok-9f8e7d', 'the reported tumour volumes could not be verified against the raw data', offsets('paper-7', 'the reported tumour volumes could not be verified against the raw data'), 'Tumour volumes unsupported', paper7, 'full_text', { system: 'Mus musculus', outcome: 'tumour volume', study_type: 'xenograft', dosage: '10 mg/kg' }, null);

const allPairs: MatrixPair[] = [
  { verdict: 'support', axes: ['dosage', 'population'], reason: 'Same target occupancy, different p21 outcome in the human arm.', a: claimA, b: claimB, proof: { steps: ['quote match at offsets', 'context checked', 'species axis resolved'], note: 'Supporting pair: occupied target, absent response.' }, group: 'Mus musculus → Homo sapiens · p21 induction · in vivo + ex vivo' },
  { verdict: 'refute', axes: ['population'], reason: 'Pooled preclinical effect is not reproduced in human fibroblasts.', a: claimC, b: claimB, proof: { steps: ['meta-effect isolated', 'human arm compared'], note: 'Refuting pair: pooled benefit vs human non-response.' }, group: 'mixed models · p21 induction · meta-analysis' },
  { verdict: 'neutral', axes: ['study_type'], reason: 'Abstract-level scaling claim lacks methods for a comparable check.', a: claimA, b: claimD, proof: null, group: 'cross-species · target engagement · conference abstract' },
  { verdict: 'support', axes: ['dosage'], reason: 'Retracted source cannot be used as independent support; pair kept for audit.', a: claimC, b: claimRetracted, proof: { note: 'Audit-only pair: retracted paper flagged.' }, group: 'Mus musculus · tumour volume · xenograft' },
];

export function matrix(evidence: 'all' | 'full_text'): MatrixResponse {
  if (evidence === 'full_text') {
    return {
      run_id: runId, evidence, tiers: { full_text: 3, abstract: 0 },
      summary: { support: 1, refute: 1, neutral: 1 },
      pairs: allPairs.filter(p => p.a.evidence_tier === 'full_text' && p.b.evidence_tier === 'full_text'),
    };
  }
  return {
    run_id: runId, evidence, tiers: { full_text: 3, abstract: 1 },
    summary: { support: 2, refute: 1, neutral: 1 }, pairs: allPairs,
  };
}

export const contexts: ContextsResponse = {
  contexts: [
    {
      context_id: 'ctx-1', paper: paper1, name: 'Murine MDM2 inhibition + human ex vivo arm',
      system: 'Mus musculus → Homo sapiens', study_type: 'in vivo + ex vivo', intervention: 'Nutlin-3a 10 mg/kg, 14 days',
      comparator: 'vehicle', dosage_regime: '10 mg/kg oral gavage; human arm 0.5 µM', assay_method: 'quantitative immunoblotting',
      sample_size: 'n=12 mice; n=6 human donors', pitfalls: ['Cross-species dose not equated', 'Human arm not powered for effect modification'],
      locator: 'Methods, ¶ 2', quote: 'primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h',
      quote_offsets: offsets('paper-1', 'primary human fibroblasts were exposed to 0.5 µM Nutlin-3a for 24 h'),
    },
    {
      context_id: 'ctx-2', paper: paper2, name: 'Human fibroblast dose response',
      system: 'Homo sapiens', study_type: 'in vitro', intervention: 'Nutlin-3a 0.5–2 µM, 24 h',
      comparator: 'DMSO', dosage_regime: '0.5–2 µM', assay_method: 'p21 immunoblotting, nanoBRET',
      sample_size: 'n=6 donors', pitfalls: ['Low power at the lowest dose'],
      locator: 'Methods, ¶ 1', quote: 'treated with 0.5 µM Nutlin-3a for 24 h',
      quote_offsets: offsets('paper-2', 'treated with 0.5 µM Nutlin-3a for 24 h'),
    },
  ],
};

export const falsification: FalsificationResponse = {
  available: true,
  hypothesis_id: 'H-17',
  hypothesis: 'MDM2 inhibition at the murine working dose increases p21 in human cells.',
  model: 'deterministic-demo',
  prompt_version: 'demo-1',
  claims_seen: 14,
  counterexamples: [
    { claim_id: 'claim-b', citation_token: 'tok-d4e5f6', relation: 'refutes', text: 'No p21 response in human fibroblasts at the working concentration', justification: 'Target engagement confirmed; response absent at 0.5–2 µM in six donors.' },
    { claim_id: 'claim-d', citation_token: 'tok-1d2e3f', relation: null, text: 'Murine doses did not predict human engagement', justification: 'Abstract-only evidence; methods unavailable for offset-level audit.' },
  ],
  limitation: 'The human arm is not powered to exclude a small effect; abstract-level evidence is not full text.',
  test: 'Run a paired dose–response (0.1, 0.5, 2 µM) in six human donor fibroblasts with nanoBRET occupancy and p21 immunoblotting in the same wells; require occupancy-matched comparison before any cross-species dose claim.',
};

export const prisma: PrismaResponse = {
  summary: { identified: 120, screened: 96, eligible: 42, included: 8, excluded: 34 },
  rows: [
    { paper_id: 'paper-1', title: paper1.title, year: 2024, stage: 'included', reason: 'Full text, verified offsets', score: 0.91 },
    { paper_id: 'paper-2', title: paper2.title, year: 2025, stage: 'included', reason: 'Full text, human context', score: 0.87 },
    { paper_id: 'paper-3', title: paper3.title, year: 2023, stage: 'included', reason: 'Abstract-level evidence only', score: 0.62 },
    { paper_id: 'paper-4', title: paper4.title, year: 2026, stage: 'included', reason: 'Meta-analysis, full text', score: 0.84 },
    { paper_id: 'paper-5', title: 'High-throughput MDM2 screening in cell lines', year: 2022, stage: 'excluded', reason: 'No study context with dose regime', score: 0.44 },
    { paper_id: 'paper-6', title: 'Dose scaling commentary', year: 2019, stage: 'excluded', reason: 'Outside year window', score: 0.31 },
    { paper_id: 'paper-7', title: paper7.title, year: 2021, stage: 'excluded', reason: 'Retracted article', score: 0.12 },
    { paper_id: 'paper-8', title: 'Preclinical package for Nutlin-3a', year: 2020, stage: 'excluded', reason: 'Duplicate cohort', score: 0.38 },
  ],
};

export const bio: BioResponse = {
  enabled: true,
  target_organism: 'NCBITaxon:9606',
  curies: demoInfo.bio_curies,
  facts: [
    { subject_curie: 'UniProt:P23804', source_db: 'uniprot', source_release: '2026_05', record_uri: 'artifact://sha256/' + 'a'.repeat(64), record_sha256: 'a'.repeat(64), license: 'CC-BY-4.0', facet_kind: 'protein_domains', summary: 'Mouse Mdm2: p53-binding domain residues 26–108 annotated; Tyr47 differs at the humanInterface site.', structured_data: { domains: [{ start: 26, end: 108 }], binding_site_residues: [47, 54] } },
    { subject_curie: 'UniProt:Q00987', source_db: 'uniprot', source_release: '2026_05', record_uri: 'artifact://sha256/' + 'b'.repeat(64), record_sha256: 'b'.repeat(64), license: 'CC-BY-4.0', facet_kind: 'protein_domains', summary: 'Human MDM2 p53-binding pocket annotated at residues 26–108.', structured_data: { domains: [{ start: 26, end: 108 }], binding_site_residues: [54] } },
    { subject_curie: 'CHEBI:46707', source_db: 'chembl', source_release: '2026_04', record_uri: 'artifact://sha256/' + 'c'.repeat(64), record_sha256: 'c'.repeat(64), license: 'CC-BY-4.0', facet_kind: 'bioactivity_panel', summary: 'Nutlin-3a: MDM2 IC50 0.13 µM; MDM4 IC50 0.09 µM in the same panel.', structured_data: { MDM2: { IC50_nM: 130 }, MDM4: { IC50_nM: 90 } } },
  ],
  flags: [
    { severity: 'high', kind: 'ortholog_site_mismatch', summary: 'Mouse Mdm2 Tyr47 is not conserved at the human p53-binding site; a murine contact residue cannot be assumed in the human assay.', supporting_claims: ['claim-a'], supporting_db_facts: ['uniprot:' + 'a'.repeat(64) + ':protein_domains', 'uniprot:' + 'b'.repeat(64) + ':protein_domains'] },
    { severity: 'high', kind: 'off_target_activity', summary: 'MDM4 IC50 (90 nM) is within 1× of the MDM2 working concentration (0.5 µM); selectivity verdict is unsafe.', supporting_claims: ['claim-b'], supporting_db_facts: ['chembl:' + 'c'.repeat(64) + ':bioactivity_panel'] },
    { severity: 'medium', kind: 'low_structure_confidence', summary: 'pLDDT 62 around residue 47 in the AlphaFold model; local geometry is uncertain.', supporting_claims: ['claim-a'], supporting_db_facts: [] },
    { severity: 'info', kind: 'dosage_not_comparable', summary: 'Murine 10 mg/kg is a mass dose; it is not directly comparable with the in-vitro 0.5 µM concentration.', supporting_claims: ['claim-a', 'claim-b'], supporting_db_facts: [] },
  ],
};

export const runData: RunData = { summary, matrix: matrix('all'), contexts, falsification, prisma, bio };

const excerptMeta: Record<string, Partial<ExcerptResponse['paper']>> = {
  'paper-7': { is_retracted: true, retraction_checked_at: '2026-12-06T00:00:00Z' },
};

export function getExcerpt(paperId: string, start: number, end: number, pad: number): ExcerptResponse | null {
  const text = sources[paperId];
  if (!text || !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end > text.length) return null;
  const contextStart = Math.max(0, start - Math.min(2000, Math.max(0, pad)));
  const contextEnd = Math.min(text.length, end + Math.min(2000, Math.max(0, pad)));
  const base: ExcerptResponse['paper'] = {
    ...(['paper-1', 'paper-2', 'paper-3', 'paper-4', 'paper-7'].includes(paperId)
      ? [paper1, paper2, paper3, paper4, paper7].find(p => p.paper_id === paperId)!
      : { paper_id: paperId, title: paperId, year: null, doi: null, pmid: null, pmcid: null }),
    license: 'CC-BY-4.0', allowed_use: 'attribution', is_retracted: false,
    retraction_checked_at: '2026-12-06T00:00:00Z', artifact_sha256: 'd'.repeat(64),
    ...excerptMeta[paperId],
  };
  return {
    paper: base, start, end, quote: text.slice(start, end),
    context_start: contextStart, context_end: contextEnd,
    context_text: text.slice(contextStart, contextEnd), artifact_chars: text.length,
    locator: 'Results, ¶ 4',
    claims: Object.values({ claimA, claimB, claimC, claimD, claimRetracted }).filter(c => c.paper.paper_id === paperId),
  };
}

export const bibtex = `@article{lise-demo-2026,
  title   = {Cross-species transfer of MDM2 inhibition},
  author  = {lise demo corpus},
  year    = {2026},
  doi     = {10.1000/lise.2026.003}
}`;

export const packBytes = new TextEncoder().encode('LISE\npack-format: 1\ntopic: topic-mdm2-transfer\n');
