export interface IngestionResult {
  filename: string;
  status: "accepted" | "duplicate" | "rejected";
  reason: string | null;
  document_id: string | null;
  provenance_id: string | null;
  bucket: string | null;
  object_key: string | null;
  object_version: string | null;
  content_sha256: string | null;
  document_type: string | null;
  detected_mime: string | null;
  size_bytes: number;
  tags: string[];
}

export interface DocumentSummary {
  id: string;
  bucket: string;
  object_key: string;
  object_version: string | null;
  content_sha256: string;
  original_filename: string;
  detected_mime: string;
  document_type: string;
  size_bytes: number;
  status: string;
  status_reason: string | null;
  tags: string[];
  chunk_count: number;
  provenance_count: number;
  created_at: string | null;
  updated_at: string | null;
  folder_id: string | null;
  folder_name: string | null;
}

export interface FolderRecord {
  id: string;
  name: string;
  parent_id: string | null;
  document_count: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface ChunkRecord {
  id: string;
  document_id: string;
  chunk_index: number;
  content: string;
  page_number: number | null;
  sheet_name: string | null;
  section_heading: string | null;
  metadata: Record<string, unknown>;
  parser_version: string | null;
  embedding_model: string | null;
}

export interface HybridSearchHit {
  chunk_id: string;
  document_id: string;
  chunk_index: number;
  content: string;
  original_filename: string;
  document_type: string;
  fused_score: number;
  dense_score: number | null;
  sparse_score: number | null;
  page_number: number | null;
  sheet_name: string | null;
  section_heading: string | null;
  tags: string[];
  embedding_model: string | null;
}

export interface HealthInfo {
  status: string;
  version: string;
}

export interface QueryStatus {
  version: string;
  llm_backend: string;
  llm_model: string;
  llm_ready: boolean;
  llm_detail: string;
  embedding_model: string;
}

export interface AnswerCitation {
  source_id: string;
  document_id: string;
  chunk_id: string;
  chunk_index: number;
  original_filename: string;
  document_type: string;
  page_number: number | null;
  sheet_name: string | null;
  section_heading: string | null;
  source_type: string | null;
  uploaded_by: string | null;
  sender: string | null;
  subject: string | null;
  document_date: string | null;
  fused_score: number;
  accuracy_score?: number;
  excerpt: string;
  referenced_in_answer: boolean;
}

export interface AnswerResponse {
  question: string;
  answer: string;
  abstained: boolean;
  citations: AnswerCitation[];
  query_plan: {
    intent: string;
    top_k: number;
    reason: string;
  };
  llm_backend: string;
  llm_model: string;
  embedding_model: string;
  warnings: string[];
}

export interface DocumentSummaryResponse {
  document_id: string;
  original_filename: string;
  document_type: string;
  summary: string;
  sections: {
    section_label: string;
    summary: string;
    source_ids: string[];
  }[];
  citations: AnswerCitation[];
  llm_backend: string;
  llm_model: string;
}

export interface ChatSession {
  id: string;
  title: string;
  created_at: string | null;
  updated_at: string | null;
  message_count: number;
  last_message_preview: string | null;
}

export interface ChatMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  content: string;
  abstained: boolean;
  citations: AnswerCitation[];
  query_plan: {
    intent?: string;
    top_k?: number;
    reason?: string;
    certainty_score?: number;
    low_certainty?: boolean;
  };
  llm_backend: string | null;
  llm_model: string | null;
  warnings: string[];
  created_at: string | null;
}

const API_BASE = "";

export async function fetchHealth(): Promise<HealthInfo> {
  const res = await fetch(`${API_BASE}/healthz`);
  if (!res.ok) {
    throw new Error(`Health check failed (HTTP ${res.status})`);
  }
  return res.json();
}

export async function uploadDocument(
  file: File,
  tags: string[],
  uploadedBy: string,
  folderId?: string | null
): Promise<IngestionResult> {
  const form = new FormData();
  form.append("file", file);
  form.append("source_type", "manual_upload");
  if (uploadedBy.trim()) {
    form.append("uploaded_by", uploadedBy.trim());
  }
  if (tags.length > 0) {
    form.append("tags", tags.join(","));
  }
  if (folderId) {
    form.append("folder_id", folderId);
  }

  const res = await fetch(`${API_BASE}/api/v1/ingest`, {
    method: "POST",
    body: form,
  });

  if (res.status === 200 || res.status === 201 || res.status === 422) {
    return res.json();
  }
  const text = await res.text();
  throw new Error(`Upload failed (HTTP ${res.status}): ${text}`);
}

export async function fetchDocument(documentId: string): Promise<DocumentSummary> {
  const res = await fetch(`${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch document (HTTP ${res.status})`);
  }
  return res.json();
}

export async function fetchDocuments(params?: {
  status?: string;
  document_type?: string;
  tag?: string;
  folder_id?: string;
  limit?: number;
}): Promise<{ count: number; documents: DocumentSummary[] }> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.document_type) qs.set("document_type", params.document_type);
  if (params?.tag) qs.set("tag", params.tag);
  if (params?.folder_id) qs.set("folder_id", params.folder_id);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const res = await fetch(`${API_BASE}/api/v1/documents${suffix}`);
  if (!res.ok) {
    throw new Error(`Failed to load documents (HTTP ${res.status})`);
  }
  return res.json();
}

export async function fetchFolders(): Promise<{
  count: number;
  folders: FolderRecord[];
}> {
  const res = await fetch(`${API_BASE}/api/v1/folders`);
  if (!res.ok) {
    throw new Error(`Failed to load folders (HTTP ${res.status})`);
  }
  return res.json();
}

export async function createFolder(name: string): Promise<FolderRecord> {
  const res = await fetch(`${API_BASE}/api/v1/folders`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = `Failed to create folder (HTTP ${res.status})`;
    try {
      const parsed = JSON.parse(text);
      if (parsed.detail) msg = parsed.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json();
}

export async function renameFolder(
  folderId: string,
  name: string
): Promise<FolderRecord> {
  const res = await fetch(`${API_BASE}/api/v1/folders/${encodeURIComponent(folderId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Failed to rename folder (HTTP ${res.status}): ${text}`);
  }
  return res.json();
}

export async function deleteFolder(folderId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/v1/folders/${encodeURIComponent(folderId)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    throw new Error(`Failed to delete folder (HTTP ${res.status})`);
  }
}

export async function moveDocumentToFolder(
  documentId: string,
  folderId: string | null
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder_id: folderId }),
  });
  if (!res.ok) {
    throw new Error(`Failed to move document (HTTP ${res.status})`);
  }
}

export async function deleteDocument(documentId: string): Promise<{
  deleted: boolean;
  document_id: string;
  original_filename: string;
  deleted_chunks: number;
  deleted_from_minio: boolean;
  deleted_from_db: boolean;
}> {
  const res = await fetch(`${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = `Failed to delete document (HTTP ${res.status})`;
    try {
      const parsed = JSON.parse(text);
      if (parsed.detail) msg = parsed.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json();
}

export async function fetchDocumentChunks(documentId: string): Promise<{
  document_id: string;
  status: string;
  chunk_count: number;
  chunks: ChunkRecord[];
}> {
  const res = await fetch(
    `${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}/chunks`
  );
  if (!res.ok) {
    throw new Error(`Failed to fetch chunks (HTTP ${res.status})`);
  }
  return res.json();
}

export async function runHybridSearch(payload: {
  query: string;
  top_k: number;
  document_types?: string[];
  tags?: string[];
  folder_id?: string;
}): Promise<{
  query: string;
  embedding_model: string;
  count: number;
  hits: HybridSearchHit[];
}> {
  const res = await fetch(`${API_BASE}/api/v1/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Search failed (HTTP ${res.status}): ${text}`);
  }
  return res.json();
}

export async function fetchQueryStatus(): Promise<QueryStatus> {
  const res = await fetch(`${API_BASE}/api/v1/query/status`);
  if (!res.ok) {
    throw new Error(`Query service unavailable (HTTP ${res.status})`);
  }
  return res.json();
}

export async function askQuestion(payload: {
  question: string;
  top_k?: number;
  document_types?: string[];
  tags?: string[];
  use_reranker?: boolean;
}): Promise<AnswerResponse> {
  const res = await fetch(`${API_BASE}/api/v1/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Question failed (HTTP ${res.status}): ${text}`);
  }
  return res.json();
}

export async function summarizeDocument(
  documentId: string,
  maxSections = 8
): Promise<DocumentSummaryResponse> {
  const res = await fetch(
    `${API_BASE}/api/v1/summarize/${encodeURIComponent(documentId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ max_sections: maxSections }),
    }
  );
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Summarization failed (HTTP ${res.status}): ${text}`);
  }
  return res.json();
}

export async function fetchChatSessions(limit = 50): Promise<{
  count: number;
  sessions: ChatSession[];
}> {
  const res = await fetch(`${API_BASE}/api/v1/chats?limit=${limit}`);
  if (!res.ok) {
    throw new Error(`Failed to load chat history (HTTP ${res.status})`);
  }
  return res.json();
}

export async function createChatSession(title = "New chat"): Promise<ChatSession> {
  const res = await fetch(`${API_BASE}/api/v1/chats`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) {
    throw new Error(`Failed to create chat session (HTTP ${res.status})`);
  }
  return res.json();
}

export async function fetchChatSession(sessionId: string): Promise<{
  session: ChatSession;
  messages: ChatMessage[];
}> {
  const res = await fetch(`${API_BASE}/api/v1/chats/${encodeURIComponent(sessionId)}`);
  if (!res.ok) {
    throw new Error(`Failed to load chat session (HTTP ${res.status})`);
  }
  return res.json();
}

export async function renameChatSession(
  sessionId: string,
  title: string
): Promise<ChatSession> {
  const res = await fetch(`${API_BASE}/api/v1/chats/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) {
    throw new Error(`Failed to rename chat (HTTP ${res.status})`);
  }
  return res.json();
}

export async function deleteChatSession(sessionId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/v1/chats/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    throw new Error(`Failed to delete chat (HTTP ${res.status})`);
  }
}

export async function sendChatMessage(
  sessionId: string,
  payload: {
    content: string;
    top_k?: number;
    document_types?: string[];
    tags?: string[];
    folder_id?: string;
    use_reranker?: boolean;
  }
): Promise<{
  session: ChatSession;
  user_message: ChatMessage;
  assistant_message: ChatMessage;
}> {
  const res = await fetch(
    `${API_BASE}/api/v1/chats/${encodeURIComponent(sessionId)}/messages`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Message failed (HTTP ${res.status}): ${text}`);
  }
  return res.json();
}
