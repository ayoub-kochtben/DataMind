/** Types partagés avec l'API DataMind AI. */

export type ResponseStatus = 'answer' | 'needs_clarification' | 'error';

export interface PlotlySpec {
  data: Record<string, unknown>[];
  layout: Record<string, unknown>;
}

export interface Anomaly {
  type: string;
  severity: 'info' | 'warning' | 'blocking';
  message: string;
  count?: number;
}

export interface AskResponse {
  status: ResponseStatus;
  conversation_id: string;
  question?: string | null;
  sql?: string | null;
  analysis?: string | null;
  chart?: PlotlySpec | null;
  chart_type?: string | null;
  table_preview: Record<string, unknown>[];
  columns: string[];
  row_count: number;
  truncated: boolean;
  anomalies: Anomaly[];
  clarification?: { question: string; options: string[] } | null;
  error?: string | null;
}

export interface ProgressEvent {
  type: 'progress';
  step: string;
  message: string;
}

export interface ResultEvent {
  type: 'result';
  data: AskResponse;
}

export type StreamEvent = ProgressEvent | ResultEvent;

export interface ColumnInfo {
  name: string;
  type: string;
  primary_key: boolean;
  foreign_key: string | null;
  masked: boolean;
}

export interface TableInfo {
  name: string;
  comment: string | null;
  row_estimate: number | null;
  columns: ColumnInfo[];
}

export interface HealthInfo {
  status: 'ok' | 'degraded';
  database: boolean;
  llm_provider: string;
}

export type ChatMessage =
  | { id: number; role: 'user'; text: string }
  | { id: number; role: 'assistant'; response: AskResponse; answered?: boolean }
  | { id: number; role: 'pending'; steps: string[] };

export interface EditorColumn {
  name: string;
  type: string;
  input_type: 'integer' | 'number' | 'date' | 'datetime' | 'boolean' | 'text';
  nullable: boolean;
  primary_key: boolean;
  foreign_key: string | null;
  masked: boolean;
  has_default: boolean;
}

export type Row = Record<string, unknown>;

export interface TablePage {
  table: string;
  primary_key: string;
  columns: EditorColumn[];
  rows: Row[];
  total: number;
  limit: number;
  offset: number;
  writable: boolean;
}
