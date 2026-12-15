export * from './swarm';
import type { ResearchType, ResearchDomain, PipelineStatus, StepStatus, AgentStatus } from './swarm';

/** JSON whose shape the backend does not fix (event payloads, the saved pipeline state): read field by field. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RawJson = any;

// ─── Request DTOs (send to FastAPI) ───

export interface CreateResearchRequest {
  title: string;
  type: ResearchType;
  domain: ResearchDomain;
  hypothesis: string;
  agentIds?: string[];
  model?: string;
  maxTokensPerIteration?: number;
  budgetUsd?: number;
  depthLevel: 'fast' | 'standard' | 'deep' | 'max';
}

export interface ReexecuteStepRequest {
  pipelineId: string;
  stepNum: number;
  override?: Record<string, unknown>;
}

export interface UpdatePipelineStatusRequest {
  pipelineId: string;
  status: PipelineStatus;
  reason?: string;
}

// ─── Response DTOs (receive from FastAPI) ───

export type HypothesisVerdict = 'supported' | 'not_significant' | 'not_supported' | 'mixed' | 'inconclusive' | 'untested' | 'undetermined';

export interface VerdictComparison {
  kind: string;
  lowerIsBetter: boolean;
  proposed: string;
  proposedValue: number | null;
  baseline: string;
  baselineValue: number | null;
  /** better | worse | tie, with `_ns` when the paired t-test is not significant */
  outcome: string;
  p: number | null;
  n: number;
  wins: number | null;
}

export interface ExperimentMetric {
  name: string;
  mean: number | null;
  std: number | null;
  n: number;
  kind: string | null;
  lowerIsBetter: boolean | null;
  role: 'proposed' | 'baseline' | 'ablation' | 'other';
  best: boolean;
}

export type ExperimentWarningCode =
  | 'failed' | 'synthetic' | 'no_source' | 'single_run' | 'identical_seeds'
  | 'identical_methods' | 'proposed_copies' | 'implausible' | 'kept_earlier_run'
  | 'constant_method' | 'majority_average' | 'method_mismatch';

export interface ExperimentAttempt {
  attempt: number;
  code: string;
  status: string;
  seconds?: number;
  stdout?: string;
  stderr?: string;
  /** what the next fix was asked to solve */
  problem?: string;
  /** the run the reported results come from */
  used?: boolean;
}

export interface Correction {
  section?: string;
  before: string;
  after: string;
  count?: number;
  removed?: string[];
}

export interface ExperimentReport {
  hypothesis: string;
  status: string | null;
  debugIterations: number;
  verdict: { verdict: HypothesisVerdict; detail: string; significanceTested: boolean; comparisons: VerdictComparison[] } | null;
  metrics: ExperimentMetric[];
  perSeed: Record<string, number | null>[];
  data: {
    sources: string[];
    used: string | null;
    /** Name of the verified candidate the experiment loaded (matched by OpenML id or repository), if any. */
    chosen: string | null;
    inferred: boolean;
    synthetic: boolean;
    candidates: { name: string; source: string; url: string; rows: number | null; columns: number; matched?: string }[];
    searchNames: string[];
    network: boolean | null;
    mismatch: { named: string; used: string } | null;
  };
  warnings: { code: ExperimentWarningCode; detail?: string }[];
  analysis: { conclusions: unknown[]; limitations: unknown[]; recommendations: unknown[] };
  attempts: ExperimentAttempt[];
  corrections: {
    conclusions: Correction[];
    hypothesisClaims: Correction[];
    datasetNames: Correction[];
    citations: Correction[];
  };
}

export interface CostHistoryPoint {
  date: string;
  tokens: number;
  costUsd: string;
  pipelines: number;
}

export interface TopicSuggestion {
  title: string;
  year?: number;
  url: string;
  rationale: string;
}

export interface ApiResponse<T> {
  success: boolean;
  data?: T;
  error?: ApiError;
  meta?: {
    requestId: string;
    timestamp: string;
    version: string;
  };
}

export interface ApiError {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

// WebSocket event types
export interface WsEvent {
  type: 'pipeline_update' | 'step_update' | 'log_entry' | 'agent_status_change' | 'cost_update' | 'paper_ready' | 'reproduction_update';
  payload: Record<string, RawJson>;
  timestamp: string;
}

export interface PipelineUpdatePayload {
  pipelineId: string;
  progress: number;
  status: PipelineStatus;
  activeAgents: string[];
}

export interface StepUpdatePayload {
  pipelineId: string;
  stepNum: number;
  agent: string;
  status: StepStatus;
  output?: Record<string, unknown>;
}

export interface AgentStatusChangePayload {
  agentId: string;
  previousStatus: AgentStatus;
  newStatus: AgentStatus;
  reason?: string;
}

export interface CostUpdatePayload {
  pipelineId: string;
  tokensSinceLastUpdate: number;
  totalTokens: number;
  costUsd: string;
}


// ─── Reproducibility (`GET /results/{id}/reproducibility`) ───

export interface ExperimentEnvironment {
  python?: string;
  platform?: string;
  image?: string;
  packages?: Record<string, string | null>;
}

export interface DataFile { path: string; bytes: number; sha256: string }

/** `manifest.json`: what the run depended on (snake_case, as written to disk). */
export interface ReproManifest {
  manifest_version: number;
  created_at: string;
  kiwis: { version?: string; commit?: string; dirty?: boolean };
  /** Rebuilt for a run recorded before manifests existed: no version, environment or data hashes. */
  reconstructed?: boolean;
  research_topic: string;
  hypothesis: string;
  models: Record<string, { provider: string; model: string; temperature: number; max_tokens: number }>;
  sandbox: {
    mode?: string; timeout_seconds?: number; memory_mb?: number; network_isolated?: boolean; dataset_discovery?: boolean;
    used: { kind?: string; network?: boolean };
  };
  experiment: {
    status: string | null;
    code_file: string;
    code_sha256: string | null;
    seeds: (number | string)[];
    data_sources: string[];
    dataset: string | null;
    data_files: DataFile[];
    environment: ExperimentEnvironment;
    metrics: Record<string, number | null>;
  };
}

export type ReproOverall = 'identical' | 'consistent' | 'different' | 'failed';
export type ReproMetricStatus = 'identical' | 'within_noise' | 'different' | 'missing' | 'new' | 'obsolete';

export interface Reproduction {
  id: string;
  created_at: string;
  seconds: number;
  status: string;
  overall: ReproOverall;
  sandbox: { kind?: string; network?: boolean };
  metrics: { metric: string; original: number | null; reproduced: number | null; diff: number | null; std?: number | null; status: ReproMetricStatus }[];
  verdict: { original: HypothesisVerdict | null; reproduced: HypothesisVerdict | null };
  /** Recorded by an older Kiwis (not parsed from the output any more): shown, not compared. */
  obsolete_metrics?: string[];
  environment_changes: { what: string; original: string | null; reproduced: string | null }[];
  data_changes: { path: string; change: 'added' | 'removed' | 'modified' }[];
  seeds: (number | string)[];
  stderr: string;
}

export interface ReproducibilityReport {
  manifest: ReproManifest | null;
  canReproduce: boolean;
  running: boolean;
  reproductions: Reproduction[];
}
