import { instance } from './index'

export interface KnowledgeCandidate {
  id: string; title: string; text: string; source_id: string; source_url: string; review_status: string; kind: string;
  content_hash: string; batch: string; population_tags?: string[]; topic_tags?: string[]; numeric_basis?: Record<string, unknown>;
  source_section?: string; source_quote?: string; source_published_at?: string; accessed_at?: string; limitations?: string;
  document_class?: string; retrieval_domains?: string[];
  publisher?: string; edition?: string; source_landing_url?: string; source_file_sha256?: string;
  source_location?: { state: string; locations: number[][] };
  source_check?: { publisher_page_read?: boolean; clinical_review_complete?: boolean };
}
export interface KnowledgeImprovement {
  available: boolean; reason?: string;
  last_run?: { id: string; status: string; started_at: string; finished_at?: string } | null;
  last_completed_report?: { cases: number; candidates_added: number; retrieval_gaps: number; awaiting_evidence_review: number } | null;
  candidate_versions?: number; generation_signals?: number;
}
export interface KnowledgeCatalog {
  items: KnowledgeCandidate[]; total: number; total_pages: number; page: number; size: number; kinds: string[];
  summary: { records: number; sources: number; statuses: Record<string, number> };
  improvement?: KnowledgeImprovement;
  scope: string; live_index_checked: boolean; publication_available: boolean;
}
const base = '/admin/knowledge/review-batches'
export const knowledgeReviewApi = {
  list: (params: { page: number; size: number; q: string; status: string; document_class?: string }) => instance.get<KnowledgeCatalog, KnowledgeCatalog>(base, { params }),
  detail: (id: string) => instance.get<KnowledgeCandidate, KnowledgeCandidate>(`${base}/${encodeURIComponent(id)}`)
}
