export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

export interface Health {
  status: string;
  version: string;
  demo: boolean;
  model?: string;
  /** Present on a deep probe: dependency states, never a thrown error. */
  checks?: Record<string, string>;
}

export interface DemoInfo {
  question: string;
  topic_id: string;
  paper_ids: string[];
  bio_curies: string[];
  target_organism: string;
}

export interface RunListItem {
  run_id: string;
  question: string;
  status: string;
  created_at: string;
}

export interface RunCreated {
  run_id: string;
  status: string;
  plan: Record<string, Json>;
}

export interface UsageTotals {
  prompt_tokens: number;
  completion_tokens: number;
  extractor_calls: number;
}

export interface RunWarning {
  code: string;
  message: string;
}

export interface RunSummary {
  run_id: string;
  status: string;
  question: string;
  plan: Record<string, Json>;
  created_at: string;
  finished_at: string | null;
  error: string | null;
  error_message?: string | null;
  prisma: Record<string, Json> & {
    stages?: Record<string, Json>;
    summary?: Record<string, Json>;
  };
  spend: Record<string, Json>;
  spend_live?: UsageTotals;
  counters: Record<string, Json>;
  topic_id: string | null;
  manifest_sha256: string | null;
  zoom_status?: 'idle' | 'running' | 'failed';
  zoom_error?: string | null;
  warnings?: RunWarning[];
  restored?: boolean;
}

export type WaveFrame =
  | { kind: 'wave'; id?: string; stage: string; message: string; counters: Record<string, Json> }
  | { kind: 'usage' } & UsageTotals
  | { kind: 'done'; status: string; run_id: string }
  | { kind: 'error'; detail: string };

export interface PaperRef {
  paper_id: string;
  title: string;
  year: number | null;
  doi: string | null;
  pmid: string | null;
  pmcid: string | null;
  is_retracted: boolean;
}

export type Verdict = 'contradiction' | 'conditional_divergence' | string;

export interface ClaimRef {
  claim_id: string;
  citation_token: string;
  quote: string;
  quote_offsets: [number, number];
  text: string;
  locator: string;
  evidence_tier: string;
  facets: Record<string, Json>;
  context_id: string | null;
  paper: PaperRef;
}

export type FeedbackVerdict = 'wrong' | 'quote_mismatch' | 'ok';

/** Append-only audit row written by POST /api/claims/{claim_id}/feedback. */
export interface FeedbackRecord {
  id: string;
  claim_id: string;
  verdict: FeedbackVerdict;
  note: string | null;
  run_id: string | null;
  created_at: string;
}

export interface FeedbackList {
  feedback: FeedbackRecord[];
}

/** An answer citation is not a matrix claim: only these fields are verified. */
export interface ClaimAnchor {
  claim_id: string;
  locator: string;
  quote: string;
  quote_offsets: [number, number];
  paper: { paper_id: string };
}

export interface ProofRef {
  a_citation: string;
  b_citation: string;
  verdict: Verdict;
  axes: Record<string, string>;
  chain: [string, string, string][];
  evidence_tiers: string[];
}

export interface MatrixPair {
  verdict: Verdict;
  axes: string[];
  reason: string;
  a: ClaimRef;
  b: ClaimRef;
  proof: ProofRef | null;
  group?: string;
}

export interface MatrixResponse {
  run_id: string;
  evidence: 'all' | 'full_text';
  tiers: { full_text: number; table: number; supplement: number; abstract: number };
  summary: Record<string, number>;
  pairs: MatrixPair[];
}

export interface SkippedCurie {
  curie: string;
  reason: string;
}

export interface StudyContextRef {
  context_id: string;
  paper: PaperRef;
  name: string;
  system: string;
  study_type: string;
  intervention: string;
  comparator: string;
  dosage_regime: string;
  assay_method: string;
  sample_size: string;
  pitfalls: string[];
  locator: string;
  quote: string;
  quote_offsets: [number, number];
}

export interface ContextsResponse {
  contexts: StudyContextRef[];
}

export interface Counterexample {
  claim_id: string;
  citation_token: string;
  relation: string | null;
  text: string;
  justification: string;
}

export type FalsificationResponse = {
  available: false;
  reason?: string;
} | {
  available: true;
  hypothesis_id: string;
  hypothesis: string;
  model: string;
  prompt_version: string;
  claims_seen: number;
  counterexamples: Counterexample[];
  limitation: string | null;
  test: string;
};

export interface PrismaRow {
  paper_id: string;
  title: string;
  year: number | null;
  stage: string;
  decision?: 'included' | 'excluded' | 'screened' | string;
  reason: string;
  score: number | null;
}

export interface PrismaResponse {
  summary: Record<string, number>;
  rows: PrismaRow[];
}

export interface DbFact {
  subject_curie: string;
  source_db: string;
  source_release: string;
  record_uri: string;
  record_sha256: string;
  license: string;
  facet_kind: string;
  summary: string;
  structured_data: Record<string, Json>;
}

export interface WetLabRiskFlag {
  severity: 'high' | 'medium' | 'info';
  kind: string;
  summary: string;
  supporting_claims: string[];
  supporting_db_facts: string[];
}

export interface BioResponse {
  enabled: boolean;
  target_organism: string;
  curies: string[];
  facts: DbFact[];
  flags: WetLabRiskFlag[];
  skipped?: SkippedCurie[];
}

export interface ExcerptResponse {
  paper: PaperRef & {
    license: string | null;
    allowed_use: string | null;
    is_retracted: boolean;
    retraction_checked_at: string | null;
    artifact_sha256: string;
  };
  start: number;
  end: number;
  quote: string;
  context_start: number;
  context_end: number;
  context_text: string;
  artifact_chars: number;
  locator: string;
  claims: ClaimRef[];
}

export interface RunData {
  summary: RunSummary;
  matrix: MatrixResponse;
  contexts: ContextsResponse;
  falsification: FalsificationResponse;
  prisma: PrismaResponse;
  bio: BioResponse;
}

/** The API key itself is never part of this object — only its env var name. */
export interface Settings {
  model: string;
  base_url: string;
  api_key_env: string;
  key_configured: boolean;
  lang: 'ru' | 'en';
  data_dir: string;
  config_path: string;
  version: string;
}

export interface SettingsPatch {
  model?: string;
  base_url?: string;
  lang?: 'ru' | 'en';
  data_dir?: string;
  api_key?: string;
}

export interface SettingsTest {
  ok: boolean;
  model: string;
  latency_ms: number;
  error: string | null;
}

export interface SetupStatus {
  needs_setup: boolean;
  data_dir: string;
  config_path: string;
  papers: number;
  model_configured: boolean;
  key_configured: boolean;
  lang: 'ru' | 'en';
  version: string;
}

/** Deterministic answer assembled from proofs, counters and PRISMA. */
export interface AnswerCitation {
  claim_id: string;
  paper_id: string;
  locator: string;
  quote_offsets: [number, number];
  quote: string;
}

export interface AnswerCounts {
  confirmed: number;
  conflicts: number;
  nulls: number;
  risks: number;
}

export interface AnswerResponse {
  format: 'markdown';
  markdown: string;
  citations: AnswerCitation[];
  counts: AnswerCounts;
  /** Flat integer map: PRISMA funnel plus matrix tier counts. */
  coverage: Record<string, Json>;
  generated_at: string;
}

export type SearchKind = 'claims' | 'papers';

export interface SearchResult {
  id: string;
  kind: 'claim' | 'paper';
  title: string;
  snippet: string;
  score: number;
}

export interface SearchResponse {
  query: string;
  kind: SearchKind;
  results: SearchResult[];
  count: number;
  next_cursor: string | null;
}

/** Mirrors lise_web.settings.import_pack_path; there is no "valid" field. */
export interface ImportReport {
  ok: boolean;
  path: string;
  imported: Record<string, number>;
  links: number;
  artifacts: number;
  quotes_checked: number;
}
