import React, { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AnswerCitation,
  ChatMessage,
  ChatSession,
  ChunkRecord,
  DocumentSummary,
  DocumentSummaryResponse,
  FolderRecord,
  HealthInfo,
  HybridSearchHit,
  QueryStatus,
  createChatSession,
  createFolder,
  deleteChatSession,
  deleteDocument,
  deleteFolder,
  fetchChatSession,
  fetchChatSessions,
  fetchDocument,
  fetchDocumentChunks,
  fetchDocuments,
  fetchFolders,
  fetchHealth,
  fetchQueryStatus,
  moveDocumentToFolder,
  renameChatSession,
  renameFolder,
  runHybridSearch,
  sendChatMessage,
  summarizeDocument,
  uploadDocument,
} from "./api";

type ViewId = "chat" | "documents" | "upload" | "search";

interface UploadItem {
  localId: string;
  filename: string;
  sizeBytes: number;
  uploadStatus: "uploading" | "accepted" | "duplicate" | "rejected" | "error";
  pipelineStatus: string | null;
  reason: string | null;
  documentId: string | null;
  objectKey: string | null;
  sha256: string | null;
  tags: string[];
  file?: File;
  folderId?: string | null;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatRelativeTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  if (diffSec < 604800) return `${Math.floor(diffSec / 86400)}d ago`;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function parseTagInput(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean)
    )
  );
}

function statusClass(status: string): string {
  switch (status) {
    case "indexed":
    case "accepted":
      return "pill pill-ok";
    case "uploading":
    case "pending":
    case "processing":
    case "parsed":
      return "pill pill-info";
    case "duplicate":
    case "needs_review":
      return "pill pill-warn";
    case "rejected":
    case "error":
      return "pill pill-err";
    default:
      return "pill";
  }
}

const STARTER_PROMPTS = [
  "Summarize the main topics covered in my indexed documents",
  "What key dates, amounts, or figures appear in my files?",
  "List the most important action items or findings with citations",
];

export default function App() {
  const [activeView, setActiveView] = useState<ViewId>("chat");
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [queryStatus, setQueryStatus] = useState<QueryStatus | null>(null);

  // Persistent Chat Sessions state
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [chatInput, setChatInput] = useState("");
  const [chatSending, setChatSending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [expandedSources, setExpandedSources] = useState<Record<string, boolean>>({});
  const [showFilters, setShowFilters] = useState(false);
  const [chatDocType, setChatDocType] = useState("");
  const [chatFolderId, setChatFolderId] = useState("");
  const [chatTags, setChatTags] = useState("");
  const [chatTopK, setChatTopK] = useState(6);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [chatDragOver, setChatDragOver] = useState(false);

  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const chatFileInputRef = useRef<HTMLInputElement | null>(null);

  // Upload state
  const [isDragging, setIsDragging] = useState(false);
  const [tagsInput, setTagsInput] = useState("");
  const [uploaderInput, setUploaderInput] = useState("");
  const [uploadFolderId, setUploadFolderId] = useState("");
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Knowledge Base Folders & Documents browser state
  const [folders, setFolders] = useState<FolderRecord[]>([]);
  const [selectedFolder, setSelectedFolder] = useState<string>(""); // "" = all, "unfiled" = unfiled, or UUID
  const [creatingFolder, setCreatingFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const [confirmDeleteDoc, setConfirmDeleteDoc] = useState<DocumentSummary | null>(null);
  const [deletingDocId, setDeletingDocId] = useState<string | null>(null);
  const [folderError, setFolderError] = useState<string | null>(null);
  const [renamingFolderId, setRenamingFolderId] = useState<string | null>(null);
  const [renamingFolderName, setRenamingFolderName] = useState("");
  const [dragDocId, setDragDocId] = useState<string | null>(null);
  const [dropFolderTarget, setDropFolderTarget] = useState<string | null>(null);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [allDocCount, setAllDocCount] = useState(0);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [filterStatus, setFilterStatus] = useState("");
  const [filterType, setFilterType] = useState("");
  const [filterTag, setFilterTag] = useState("");

  // Chunk inspector modal state
  const [inspectDoc, setInspectDoc] = useState<{
    id: string;
    filename: string;
    status: string;
    chunks: ChunkRecord[];
    highlightChunkId: string | null;
    loading: boolean;
    error: string | null;
  } | null>(null);

  // Document summary modal state
  const [summaryModal, setSummaryModal] = useState<{
    filename: string;
    loading: boolean;
    error: string | null;
    data: DocumentSummaryResponse | null;
  } | null>(null);

  // Hybrid search state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchType, setSearchType] = useState("");
  const [searchFolderId, setSearchFolderId] = useState("");
  const [searchTags, setSearchTags] = useState("");
  const [searchTopK, setSearchTopK] = useState(6);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchHits, setSearchHits] = useState<HybridSearchHit[]>([]);
  const [searchModel, setSearchModel] = useState<string | null>(null);
  const [hasSearched, setHasSearched] = useState(false);

  const loadFolders = useCallback(async () => {
    try {
      const resp = await fetchFolders();
      setFolders(resp.folders);
    } catch {
      // Quietly keep existing list on transient error
    }
  }, []);

  const loadDocuments = useCallback(async () => {
    setDocsLoading(true);
    setDocsError(null);
    try {
      const resp = await fetchDocuments({
        status: filterStatus || undefined,
        document_type: filterType || undefined,
        tag: filterTag.trim() || undefined,
        folder_id: selectedFolder || undefined,
        limit: 200,
      });
      setDocuments(resp.documents);
      if (!filterStatus && !filterType && !filterTag.trim() && !selectedFolder) {
        setAllDocCount(resp.count);
      }
    } catch (err) {
      setDocsError(err instanceof Error ? err.message : "Failed to load documents");
    } finally {
      setDocsLoading(false);
    }
  }, [filterStatus, filterType, filterTag, selectedFolder]);

  const loadSessions = useCallback(async () => {
    setSessionsLoading(true);
    try {
      const resp = await fetchChatSessions(50);
      setSessions(resp.sessions);
    } catch {
      // Quietly keep existing list if backend is warming up
    } finally {
      setSessionsLoading(false);
    }
  }, []);

  const selectSession = useCallback(async (sessionId: string) => {
    setActiveView("chat");
    setActiveSessionId(sessionId);
    setChatError(null);
    setMessagesLoading(true);
    try {
      const data = await fetchChatSession(sessionId);
      setMessages(data.messages);
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "Could not load conversation");
    } finally {
      setMessagesLoading(false);
    }
  }, []);

  const startNewChat = useCallback(() => {
    setActiveView("chat");
    setActiveSessionId(null);
    setMessages([]);
    setChatError(null);
    setChatInput("");
    setTimeout(() => composerRef.current?.focus(), 40);
  }, []);

  useEffect(() => {
    fetchHealth()
      .then((info) => setHealth(info))
      .catch(() => setHealth(null));
    fetchQueryStatus()
      .then((st) => setQueryStatus(st))
      .catch(() => setQueryStatus(null));
    loadSessions();
    loadFolders();
  }, [loadSessions, loadFolders]);

  useEffect(() => {
    loadDocuments();
  }, [loadDocuments]);

  // Auto-scroll chat canvas smoothly when messages or sending state change
  useEffect(() => {
    if (activeView === "chat" && chatScrollRef.current) {
      chatScrollRef.current.scrollTo({
        top: chatScrollRef.current.scrollHeight,
        behavior: "smooth",
      });
    }
  }, [messages, chatSending, activeView]);

  // Auto-resize composer textarea smoothly
  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [chatInput]);

  // Poll live pipeline status for in-flight uploads
  useEffect(() => {
    const inFlight = uploads.filter(
      (item) =>
        item.documentId &&
        item.uploadStatus === "accepted" &&
        !["indexed", "needs_review", "rejected", "deleted"].includes(
          item.pipelineStatus || ""
        )
    );
    if (inFlight.length === 0) return;

    const timer = window.setInterval(async () => {
      let anyCompleted = false;
      const updates = new Map<string, { status: string; reason: string | null }>();
      await Promise.all(
        inFlight.map(async (item) => {
          if (!item.documentId) return;
          try {
            const doc = await fetchDocument(item.documentId);
            updates.set(item.localId, {
              status: doc.status,
              reason: doc.status_reason,
            });
            if (["indexed", "needs_review", "rejected"].includes(doc.status)) {
              anyCompleted = true;
            }
          } catch {
            // Keep polling quietly
          }
        })
      );

      if (updates.size > 0) {
        setUploads((prev) =>
          prev.map((item) => {
            const next = updates.get(item.localId);
            if (!next) return item;
            return {
              ...item,
              pipelineStatus: next.status,
              reason: next.reason ?? item.reason,
            };
          })
        );
      }
      if (anyCompleted) {
        loadDocuments();
      }
    }, 1500);

    return () => window.clearInterval(timer);
  }, [uploads, loadDocuments]);

  const handleFiles = useCallback(
    async (fileList: FileList | File[], targetFolderOverride?: string | null) => {
      const files = Array.from(fileList);
      if (files.length === 0) return;
      const parsedTags = parseTagInput(tagsInput);
      const effectiveFolderId =
        targetFolderOverride !== undefined
          ? targetFolderOverride
          : uploadFolderId || (selectedFolder && selectedFolder !== "unfiled" ? selectedFolder : null);

      const pendingItems: UploadItem[] = files.map((file) => ({
        localId: `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`,
        filename: file.name,
        sizeBytes: file.size,
        uploadStatus: "uploading",
        pipelineStatus: "uploading",
        reason: null,
        documentId: null,
        objectKey: null,
        sha256: null,
        tags: parsedTags,
        file,
        folderId: effectiveFolderId,
      }));

      setUploads((prev) => [...pendingItems, ...prev]);

      await Promise.all(
        files.map(async (file, idx) => {
          const localId = pendingItems[idx].localId;
          try {
            const res = await uploadDocument(
              file,
              parsedTags,
              uploaderInput,
              effectiveFolderId
            );
            setUploads((prev) =>
              prev.map((item) =>
                item.localId === localId
                  ? {
                      ...item,
                      uploadStatus: res.status,
                      pipelineStatus:
                        res.status === "accepted" ? "pending" : res.status,
                      reason: res.reason,
                      documentId: res.document_id,
                      objectKey: res.object_key,
                      sha256: res.content_sha256,
                    }
                  : item
              )
            );
          } catch (err) {
            setUploads((prev) =>
              prev.map((item) =>
                item.localId === localId
                  ? {
                      ...item,
                      uploadStatus: "error",
                      pipelineStatus: "error",
                      reason: err instanceof Error ? err.message : "Upload error",
                    }
                  : item
              )
            );
          }
        })
      );
      loadDocuments();
      loadFolders();
    },
    [tagsInput, uploaderInput, uploadFolderId, selectedFolder, loadDocuments, loadFolders]
  );

  const handleCreateFolder = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = newFolderName.trim();
    if (!cleaned) return;
    setFolderError(null);
    try {
      const created = await createFolder(cleaned);
      setFolders((prev) =>
        [...prev, created].sort((a, b) => a.name.localeCompare(b.name))
      );
      setNewFolderName("");
      setCreatingFolder(false);
      setSelectedFolder(created.id);
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : "Failed to create folder");
    }
  };

  const handleRenameFolder = async (folderId: string) => {
    const cleaned = renamingFolderName.trim();
    setRenamingFolderId(null);
    if (!cleaned) return;
    setFolderError(null);
    try {
      const updated = await renameFolder(folderId, cleaned);
      setFolders((prev) =>
        prev
          .map((f) => (f.id === folderId ? updated : f))
          .sort((a, b) => a.name.localeCompare(b.name))
      );
      loadDocuments();
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : "Failed to rename folder");
    }
  };

  const handleDeleteFolder = async (e: React.MouseEvent, folderId: string) => {
    e.stopPropagation();
    setFolderError(null);
    try {
      await deleteFolder(folderId);
      setFolders((prev) => prev.filter((f) => f.id !== folderId));
      if (selectedFolder === folderId) setSelectedFolder("");
      if (uploadFolderId === folderId) setUploadFolderId("");
      if (chatFolderId === folderId) setChatFolderId("");
      if (searchFolderId === folderId) setSearchFolderId("");
      loadDocuments();
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : "Failed to delete folder");
    }
  };

  const handleMoveDocument = async (
    documentId: string,
    targetFolderId: string | null
  ) => {
    setFolderError(null);
    try {
      await moveDocumentToFolder(documentId, targetFolderId);
      await Promise.all([loadDocuments(), loadFolders()]);
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : "Failed to move document");
    }
  };

  const handleConfirmDeleteDocument = async (doc: DocumentSummary) => {
    setDeletingDocId(doc.id);
    setDocsError(null);
    try {
      await deleteDocument(doc.id);
      setDocuments((prev) => prev.filter((d) => d.id !== doc.id));
      setUploads((prev) => prev.filter((u) => u.documentId !== doc.id));
      if (inspectDoc?.id === doc.id) setInspectDoc(null);
      if (summaryModal?.data?.document_id === doc.id) setSummaryModal(null);
      setConfirmDeleteDoc(null);
      await Promise.all([loadDocuments(), loadFolders()]);
    } catch (err) {
      setDocsError(err instanceof Error ? err.message : "Failed to delete document");
      setConfirmDeleteDoc(null);
    } finally {
      setDeletingDocId(null);
    }
  };

  const handleReplaceDuplicate = async (item: UploadItem) => {
    if (!item.documentId) return;
    setDeletingDocId(item.documentId);
    setDocsError(null);
    try {
      await deleteDocument(item.documentId);
      setUploads((prev) => prev.filter((u) => u.localId !== item.localId));
      await Promise.all([loadDocuments(), loadFolders()]);
      if (item.file) {
        await handleFiles([item.file], item.folderId ?? null);
      }
    } catch (err) {
      setDocsError(err instanceof Error ? err.message : "Failed to replace document");
    } finally {
      setDeletingDocId(null);
    }
  };

  const handleSendMessage = async (overrideText?: string) => {
    const content = (overrideText ?? chatInput).trim();
    if (!content || chatSending) return;

    setChatError(null);
    setChatSending(true);
    setChatInput("");

    let sessionId = activeSessionId;
    const tempUserId = `temp-user-${Date.now()}`;

    try {
      if (!sessionId) {
        const created = await createChatSession("New chat");
        sessionId = created.id;
        setActiveSessionId(created.id);
        setSessions((prev) => [created, ...prev]);
      }

      const optimisticUser: ChatMessage = {
        id: tempUserId,
        session_id: sessionId,
        role: "user",
        content,
        abstained: false,
        citations: [],
        query_plan: {},
        llm_backend: null,
        llm_model: null,
        warnings: [],
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, optimisticUser]);

      const parsedTags = parseTagInput(chatTags);
      const resp = await sendChatMessage(sessionId, {
        content,
        top_k: chatTopK,
        document_types: chatDocType ? [chatDocType] : undefined,
        tags: parsedTags.length > 0 ? parsedTags : undefined,
        folder_id: chatFolderId || undefined,
        use_reranker: true,
      });

      setMessages((prev) => [
        ...prev.filter((m) => m.id !== tempUserId),
        resp.user_message,
        resp.assistant_message,
      ]);

      setSessions((prev) => {
        const rest = prev.filter((s) => s.id !== resp.session.id);
        return [resp.session, ...rest];
      });
    } catch (err) {
      setMessages((prev) => prev.filter((m) => m.id !== tempUserId));
      setChatInput(content);
      setChatError(err instanceof Error ? err.message : "Could not send message");
    } finally {
      setChatSending(false);
    }
  };

  const handleRenameSubmit = async (sessionId: string) => {
    const trimmed = editingTitle.trim();
    setEditingSessionId(null);
    if (!trimmed) return;
    try {
      const updated = await renameChatSession(sessionId, trimmed);
      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? updated : s))
      );
    } catch {
      // Ignore transient rename errors
    }
  };

  const handleDeleteSession = async (
    e: React.MouseEvent,
    sessionId: string
  ) => {
    e.stopPropagation();
    try {
      await deleteChatSession(sessionId);
      setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      if (activeSessionId === sessionId) {
        setActiveSessionId(null);
        setMessages([]);
      }
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "Failed to delete chat");
    }
  };

  const openChunkInspector = async (
    documentId: string,
    filename: string,
    highlightChunkId: string | null = null
  ) => {
    setInspectDoc({
      id: documentId,
      filename,
      status: "loading",
      chunks: [],
      highlightChunkId,
      loading: true,
      error: null,
    });
    try {
      const resp = await fetchDocumentChunks(documentId);
      setInspectDoc({
        id: documentId,
        filename,
        status: resp.status,
        chunks: resp.chunks,
        highlightChunkId,
        loading: false,
        error: null,
      });
    } catch (err) {
      setInspectDoc({
        id: documentId,
        filename,
        status: "error",
        chunks: [],
        highlightChunkId,
        loading: false,
        error: err instanceof Error ? err.message : "Failed to load chunks",
      });
    }
  };

  const openDocumentSummary = async (documentId: string, filename: string) => {
    setSummaryModal({ filename, loading: true, error: null, data: null });
    try {
      const data = await summarizeDocument(documentId, 8);
      setSummaryModal({ filename, loading: false, error: null, data });
    } catch (err) {
      setSummaryModal({
        filename,
        loading: false,
        error: err instanceof Error ? err.message : "Failed to summarize document",
        data: null,
      });
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setSearchLoading(true);
    setSearchError(null);
    setHasSearched(true);
    try {
      const parsedTags = parseTagInput(searchTags);
      const resp = await runHybridSearch({
        query: searchQuery.trim(),
        top_k: searchTopK,
        document_types: searchType ? [searchType] : undefined,
        tags: parsedTags.length > 0 ? parsedTags : undefined,
        folder_id: searchFolderId || undefined,
      });
      setSearchHits(resp.hits);
      setSearchModel(resp.embedding_model);
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : "Search failed");
      setSearchHits([]);
    } finally {
      setSearchLoading(false);
    }
  };

  const renderCitedText = (text: string, citations: AnswerCitation[]) => {
    const byId = new Map(citations.map((c) => [c.source_id, c]));
    const transformed = (text || "").replace(/\[(S\d+)\]/g, (full, sid: string) =>
      byId.has(sid) ? `[${sid}](cite://${sid})` : full
    );

    return (
      <div className="markdown-body">
        <ReactMarkdown
          remarkPlugins={[remarkGfm]}
          components={{
            a: ({ href, children }) => {
              if (href && href.startsWith("cite://")) {
                const sid = href.slice("cite://".length);
                const cit = byId.get(sid);
                if (cit) {
                  return (
                    <button
                      type="button"
                      className="cite-pill"
                      title={`${cit.original_filename}${
                        cit.page_number ? ` · p.${cit.page_number}` : ""
                      }${cit.sheet_name ? ` · sheet:${cit.sheet_name}` : ""}${
                        cit.accuracy_score
                          ? ` · ${Math.round(cit.accuracy_score * 100)}% match`
                          : ""
                      }`}
                      onClick={() =>
                        openChunkInspector(
                          cit.document_id,
                          cit.original_filename,
                          cit.chunk_id
                        )
                      }
                    >
                      {cit.source_id}
                    </button>
                  );
                }
              }
              return (
                <a href={href} target="_blank" rel="noreferrer">
                  {children}
                </a>
              );
            },
          }}
        >
          {transformed}
        </ReactMarkdown>
      </div>
    );
  };

  const activeSession = sessions.find((s) => s.id === activeSessionId) || null;
  const totalIndexed = documents.filter((d) => d.status === "indexed").length;
  const totalChunks = documents.reduce((sum, d) => sum + d.chunk_count, 0);
  const folderDocSum = folders.reduce((sum, f) => sum + f.document_count, 0);
  const totalDocsBadge = Math.max(allDocCount, documents.length);
  const unfiledCount = Math.max(0, totalDocsBadge - folderDocSum);
  const activeFilterCount =
    (chatDocType ? 1 : 0) +
    (chatFolderId ? 1 : 0) +
    (chatTags.trim() ? 1 : 0) +
    (chatTopK !== 6 ? 1 : 0);

  return (
    <div className="workspace">
      <aside className={`sidebar ${sidebarOpen ? "open" : "collapsed"}`}>
        <div className="sidebar-top">
          <div className="brand" onClick={startNewChat}>
            <div className="brand-mark">D</div>
            <span className="brand-name">durag</span>
          </div>
          <button
            className="icon-btn"
            title="Collapse sidebar"
            onClick={() => setSidebarOpen(false)}
          >
            ◧
          </button>
        </div>

        <div className="sidebar-action">
          <button className="new-chat-btn" onClick={startNewChat}>
            <span className="plus-icon">+</span>
            <span>New chat</span>
          </button>
        </div>

        <div className="sidebar-section-label">
          <span>Conversations</span>
          {sessionsLoading && <span className="subtle-tiny">Syncing...</span>}
        </div>

        <div className="session-list">
          {sessions.length === 0 && !sessionsLoading ? (
            <p className="session-empty">
              Your saved chats will appear here so you can revisit them anytime.
            </p>
          ) : (
            sessions.map((s) => {
              const isActive = activeView === "chat" && activeSessionId === s.id;
              const isEditing = editingSessionId === s.id;
              return (
                <div
                  key={s.id}
                  className={`session-item ${isActive ? "active" : ""}`}
                  onClick={() => !isEditing && selectSession(s.id)}
                >
                  {isEditing ? (
                    <input
                      className="session-rename-input"
                      autoFocus
                      value={editingTitle}
                      onChange={(e) => setEditingTitle(e.target.value)}
                      onBlur={() => handleRenameSubmit(s.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") handleRenameSubmit(s.id);
                        if (e.key === "Escape") setEditingSessionId(null);
                      }}
                      onClick={(e) => e.stopPropagation()}
                    />
                  ) : (
                    <>
                      <div className="session-text">
                        <div className="session-title">{s.title}</div>
                        <div className="session-meta">
                          {formatRelativeTime(s.updated_at)}
                          {s.message_count > 0 ? ` · ${s.message_count} msgs` : ""}
                        </div>
                      </div>
                      <div className="session-actions">
                        <button
                          type="button"
                          className="mini-icon-btn"
                          title="Rename chat"
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditingSessionId(s.id);
                            setEditingTitle(s.title);
                          }}
                        >
                          ✎
                        </button>
                        <button
                          type="button"
                          className="mini-icon-btn danger"
                          title="Delete chat"
                          onClick={(e) => handleDeleteSession(e, s.id)}
                        >
                          ×
                        </button>
                      </div>
                    </>
                  )}
                </div>
              );
            })
          )}
        </div>

        <div className="sidebar-footer">
          <nav className="sidebar-nav">
            <button
              className={`nav-item ${activeView === "documents" ? "active" : ""}`}
              onClick={() => {
                setActiveView("documents");
                loadDocuments();
                loadFolders();
              }}
            >
              <span>Knowledge Base</span>
              <span className="nav-count">{totalDocsBadge}</span>
            </button>
            <button
              className={`nav-item ${activeView === "upload" ? "active" : ""}`}
              onClick={() => setActiveView("upload")}
            >
              <span>Upload Files</span>
              {uploads.some(
                (u) =>
                  u.pipelineStatus === "pending" ||
                  u.pipelineStatus === "processing" ||
                  u.pipelineStatus === "uploading"
              ) && <span className="dot dot-info" />}
            </button>
            <button
              className={`nav-item ${activeView === "search" ? "active" : ""}`}
              onClick={() => setActiveView("search")}
            >
              <span>Hybrid Search</span>
            </button>
          </nav>

          <div
            className="engine-status"
            title={queryStatus?.llm_detail || "Local RAG stack"}
          >
            <span
              className={`dot ${
                queryStatus?.llm_ready && health ? "dot-ok" : "dot-warn"
              }`}
            />
            <span className="engine-label">
              {queryStatus
                ? `${queryStatus.llm_backend} · ${queryStatus.llm_model}`
                : health
                  ? `API v${health.version}`
                  : "Connecting..."}
            </span>
          </div>
        </div>
      </aside>

      <div className="main-stage">
        <header className="stage-header">
          <div className="header-left">
            {!sidebarOpen && (
              <button
                className="icon-btn"
                title="Open sidebar"
                onClick={() => setSidebarOpen(true)}
              >
                ◧
              </button>
            )}
            <h1 className="stage-title">
              {activeView === "chat"
                ? activeSession?.title || "New conversation"
                : activeView === "documents"
                  ? "Knowledge Base"
                  : activeView === "upload"
                    ? "Upload Documents"
                    : "Hybrid Search"}
            </h1>
          </div>

          <div className="header-right">
            {activeView === "chat" && (
              <>
                <button
                  type="button"
                  className={`chip-btn ${
                    showFilters || activeFilterCount > 0 ? "chip-btn-active" : ""
                  }`}
                  onClick={() => setShowFilters((v) => !v)}
                >
                  Filters{activeFilterCount > 0 ? ` (${activeFilterCount})` : ""}
                </button>
                <button
                  type="button"
                  className="chip-btn"
                  onClick={() => chatFileInputRef.current?.click()}
                >
                  + Add file
                </button>
              </>
            )}
            {activeView !== "chat" && (
              <button
                type="button"
                className="chip-btn chip-btn-primary"
                onClick={() => setActiveView("chat")}
              >
                Back to Chat
              </button>
            )}
          </div>
        </header>

        {/* Global hidden file input for chat quick-attach */}
        <input
          ref={chatFileInputRef}
          type="file"
          multiple
          accept=".pdf,.docx,.xlsx"
          style={{ display: "none" }}
          onChange={(e) => {
            if (e.target.files) {
              const target =
                activeView === "documents" &&
                selectedFolder &&
                selectedFolder !== "unfiled"
                  ? selectedFolder
                  : chatFolderId || null;
              handleFiles(e.target.files, target);
              e.target.value = "";
            }
          }}
        />

        {activeView === "chat" && (
          <div
            className={`chat-container ${chatDragOver ? "chat-drag-over" : ""}`}
            onDragOver={(e) => {
              e.preventDefault();
              setChatDragOver(true);
            }}
            onDragLeave={(e) => {
              if (e.currentTarget === e.target) setChatDragOver(false);
            }}
            onDrop={(e) => {
              e.preventDefault();
              setChatDragOver(false);
              if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                handleFiles(e.dataTransfer.files);
              }
            }}
          >
            {chatDragOver && (
              <div className="chat-drop-overlay">
                <div className="chat-drop-box">
                  <div className="drop-glyph">↑</div>
                  <strong>Drop files to feed your Knowledge Base</strong>
                  <span>PDF, DOCX, or XLSX · Indexed automatically</span>
                </div>
              </div>
            )}

            {showFilters && (
              <div className="chat-filters-bar">
                <select
                  value={chatFolderId}
                  onChange={(e) => setChatFolderId(e.target.value)}
                >
                  <option value="">All folders</option>
                  {folders.map((f) => (
                    <option key={f.id} value={f.id}>
                      📁 {f.name} ({f.document_count})
                    </option>
                  ))}
                </select>
                <select
                  value={chatDocType}
                  onChange={(e) => setChatDocType(e.target.value)}
                >
                  <option value="">All document types</option>
                  <option value="pdf">PDF only</option>
                  <option value="docx">DOCX only</option>
                  <option value="xlsx">XLSX only</option>
                </select>
                <input
                  type="text"
                  placeholder="Filter by tags (comma-separated)"
                  value={chatTags}
                  onChange={(e) => setChatTags(e.target.value)}
                />
                <select
                  value={chatTopK}
                  onChange={(e) => setChatTopK(Number(e.target.value))}
                >
                  <option value={4}>4 excerpts</option>
                  <option value={6}>6 excerpts</option>
                  <option value={10}>10 excerpts</option>
                </select>
                {activeFilterCount > 0 && (
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => {
                      setChatFolderId("");
                      setChatDocType("");
                      setChatTags("");
                      setChatTopK(6);
                    }}
                  >
                    Reset
                  </button>
                )}
              </div>
            )}

            {/* Floating live upload toast strip inside Chat */}
            {uploads.length > 0 && (
              <div className="chat-upload-strip">
                <div className="chat-upload-items">
                  {uploads.slice(0, 3).map((u) => {
                    const st = u.pipelineStatus || u.uploadStatus;
                    return (
                      <div key={u.localId} className="upload-toast">
                        <span className={statusClass(st)}>
                          {st.replace("_", " ")}
                        </span>
                        <span className="upload-toast-name">{u.filename}</span>
                        {u.reason && (
                          <span className="upload-toast-reason" title={u.reason}>
                            · {u.reason.slice(0, 50)}
                          </span>
                        )}
                        {st === "duplicate" && u.documentId && (
                          <button
                            type="button"
                            className="chip-btn chip-btn-danger chip-btn-xs"
                            disabled={deletingDocId === u.documentId}
                            onClick={() => handleReplaceDuplicate(u)}
                          >
                            {deletingDocId === u.documentId
                              ? "Replacing..."
                              : "Replace"}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => setUploads([])}
                >
                  Dismiss
                </button>
              </div>
            )}

            <div className="chat-scroll" ref={chatScrollRef}>
              <div className="chat-thread">
                {messagesLoading ? (
                  <div className="chat-loading">Loading conversation...</div>
                ) : messages.length === 0 ? (
                  <div className="chat-welcome">
                    <div className="welcome-badge">Private Local RAG</div>
                    <h2>What would you like to know?</h2>
                    <p>
                      Ask questions across your{" "}
                      <strong>{totalIndexed} indexed document(s)</strong> (
                      {totalChunks.toLocaleString()} chunks). Every answer runs
                      locally with Ollama and links directly to verified source
                      excerpts.
                    </p>

                    <div className="starter-grid">
                      {STARTER_PROMPTS.map((prompt) => (
                        <button
                          key={prompt}
                          type="button"
                          className="starter-card"
                          onClick={() => handleSendMessage(prompt)}
                        >
                          <span>{prompt}</span>
                          <span className="starter-arrow">→</span>
                        </button>
                      ))}
                    </div>

                    <p className="welcome-hint">
                      Tip: Drag and drop <strong>.pdf</strong>,{" "}
                      <strong>.docx</strong>, or <strong>.xlsx</strong> files
                      anywhere here to add them to your knowledge base.
                    </p>
                  </div>
                ) : (
                  messages.map((msg) => {
                    const isSourcesOpen = Boolean(expandedSources[msg.id]);
                    if (msg.role === "user") {
                      return (
                        <div key={msg.id} className="msg-row msg-row-user">
                          <div className="user-bubble">{msg.content}</div>
                        </div>
                      );
                    }
                    const usedCitations = (msg.citations || []).filter(
                      (c) => c.referenced_in_answer !== false
                    );
                    const usedFileCount = new Set(
                      usedCitations.map((c) => c.document_id)
                    ).size;
                    const bestAccuracy =
                      typeof msg.query_plan?.certainty_score === "number"
                        ? msg.query_plan.certainty_score
                        : usedCitations.length > 0
                          ? Math.max(
                              ...usedCitations.map((c) => c.accuracy_score ?? 1)
                            )
                          : null;
                    const isLowCertainty =
                      !msg.abstained &&
                      (msg.query_plan?.low_certainty === true ||
                        (bestAccuracy !== null && bestAccuracy < 0.4));
                    return (
                      <div key={msg.id} className="msg-row msg-row-assistant">
                        <div className="assistant-avatar">D</div>
                        <div className="assistant-col">
                          <div className="assistant-text">
                            {renderCitedText(msg.content, usedCitations)}
                          </div>

                          {isLowCertainty && (
                            <div className="certainty-low-label">
                              <span className="certainty-dot" />
                              Certainty level: very low
                              {bestAccuracy !== null
                                ? ` (${Math.round(bestAccuracy * 100)}%)`
                                : ""}
                            </div>
                          )}

                          {msg.warnings && msg.warnings.length > 0 && (
                            <div className="assistant-warning">
                              {msg.warnings.join(" · ")}
                            </div>
                          )}

                          <div className="assistant-footer">
                            {usedCitations.length > 0 && (
                              <button
                                type="button"
                                className="sources-toggle"
                                onClick={() =>
                                  setExpandedSources((prev) => ({
                                    ...prev,
                                    [msg.id]: !prev[msg.id],
                                  }))
                                }
                              >
                                <span>
                                  {usedCitations.length} used chunk
                                  {usedCitations.length === 1 ? "" : "s"} ·{" "}
                                  {usedFileCount} file
                                  {usedFileCount === 1 ? "" : "s"}
                                </span>
                                <span>{isSourcesOpen ? "▴" : "▾"}</span>
                              </button>
                            )}
                            {msg.llm_model && (
                              <span className="model-caption">
                                {msg.llm_backend}/{msg.llm_model}
                                {msg.query_plan?.intent
                                  ? ` · ${msg.query_plan.intent}`
                                  : ""}
                              </span>
                            )}
                          </div>

                          {isSourcesOpen && usedCitations.length > 0 && (
                            <div className="sources-tray">
                              {usedCitations.map((cit) => (
                                <button
                                  key={cit.source_id}
                                  type="button"
                                  className="source-card source-card-cited"
                                  onClick={() =>
                                    openChunkInspector(
                                      cit.document_id,
                                      cit.original_filename,
                                      cit.chunk_id
                                    )
                                  }
                                >
                                  <div className="source-card-head">
                                    <span className="cite-pill static">
                                      {cit.source_id}
                                    </span>
                                    <strong>{cit.original_filename}</strong>
                                    {typeof cit.accuracy_score === "number" &&
                                      cit.accuracy_score > 0 && (
                                        <span className="pill pill-ok">
                                          {Math.round(cit.accuracy_score * 100)}% match
                                        </span>
                                      )}
                                    {cit.page_number !== null && (
                                      <span className="meta-tag">
                                        p.{cit.page_number}
                                      </span>
                                    )}
                                    {cit.sheet_name && (
                                      <span className="meta-tag">
                                        sheet:{cit.sheet_name}
                                      </span>
                                    )}
                                    {cit.section_heading && (
                                      <span className="meta-tag">
                                        {cit.section_heading}
                                      </span>
                                    )}
                                  </div>
                                  <p className="source-excerpt">
                                    {cit.excerpt.slice(0, 200)}
                                    {cit.excerpt.length > 200 ? "..." : ""}
                                  </p>
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })
                )}

                {chatSending && (
                  <div className="msg-row msg-row-assistant">
                    <div className="assistant-avatar">D</div>
                    <div className="assistant-col">
                      <div className="typing-dots" aria-label="Thinking">
                        <span />
                        <span />
                        <span />
                      </div>
                    </div>
                  </div>
                )}

                {chatError && <div className="error-banner">{chatError}</div>}
              </div>
            </div>

            <div className="composer-wrap">
              <form
                className="composer-pill"
                onSubmit={(e) => {
                  e.preventDefault();
                  handleSendMessage();
                }}
              >
                <button
                  type="button"
                  className="composer-attach"
                  title="Attach PDF, DOCX, or XLSX to knowledge base"
                  onClick={() => chatFileInputRef.current?.click()}
                >
                  📎
                </button>
                <textarea
                  ref={composerRef}
                  rows={1}
                  className="composer-textarea"
                  placeholder="Ask anything about your documents..."
                  value={chatInput}
                  disabled={chatSending}
                  onChange={(e) => setChatInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      handleSendMessage();
                    }
                  }}
                />
                <button
                  type="submit"
                  className="composer-send"
                  disabled={!chatInput.trim() || chatSending}
                  title="Send message"
                >
                  ↑
                </button>
              </form>
              <div className="composer-footnote">
                Grounded exclusively in your private documents · Click{" "}
                <code>[S#]</code> citations to inspect exact passages
              </div>
            </div>
          </div>
        )}

        {activeView === "documents" && (
          <div className="page-scroll">
            <div className="page-inner">
              <div className="stats-strip">
                <div className="stat-tile">
                  <span className="stat-k">Documents</span>
                  <strong className="stat-v">{documents.length}</strong>
                </div>
                <div className="stat-tile">
                  <span className="stat-k">Folders</span>
                  <strong className="stat-v">{folders.length}</strong>
                </div>
                <div className="stat-tile">
                  <span className="stat-k">Indexed</span>
                  <strong className="stat-v ok">{totalIndexed}</strong>
                </div>
                <div className="stat-tile">
                  <span className="stat-k">Total Chunks</span>
                  <strong className="stat-v">
                    {totalChunks.toLocaleString()}
                  </strong>
                </div>
              </div>

              {/* Folders Bar */}
              <div className="surface-card folders-panel">
                <div className="card-toolbar">
                  <div>
                    <h3>Folders</h3>
                    <p className="doc-sub">
                      Click a folder to filter, or drag any document onto a folder to move it.
                    </p>
                  </div>
                  <div className="row-actions">
                    {selectedFolder && selectedFolder !== "unfiled" && (
                      <button
                        type="button"
                        className="chip-btn"
                        onClick={() => chatFileInputRef.current?.click()}
                      >
                        + Upload to folder
                      </button>
                    )}
                    <button
                      type="button"
                      className="chip-btn chip-btn-primary"
                      onClick={() => {
                        setCreatingFolder((v) => !v);
                        setFolderError(null);
                      }}
                    >
                      + New folder
                    </button>
                  </div>
                </div>

                {creatingFolder && (
                  <form className="folder-create-form" onSubmit={handleCreateFolder}>
                    <input
                      type="text"
                      autoFocus
                      placeholder="Folder name (e.g. Finance, Invoices, Runbooks)..."
                      value={newFolderName}
                      onChange={(e) => setNewFolderName(e.target.value)}
                    />
                    <button type="submit" className="chip-btn chip-btn-primary">
                      Create
                    </button>
                    <button
                      type="button"
                      className="chip-btn"
                      onClick={() => {
                        setCreatingFolder(false);
                        setNewFolderName("");
                      }}
                    >
                      Cancel
                    </button>
                  </form>
                )}

                {folderError && <div className="error-banner">{folderError}</div>}

                <div className="folder-pills">
                  <button
                    type="button"
                    className={`folder-pill ${selectedFolder === "" ? "active" : ""}`}
                    onClick={() => setSelectedFolder("")}
                  >
                    <span>All documents</span>
                    <span className="folder-count">{totalDocsBadge}</span>
                  </button>

                  <button
                    type="button"
                    className={`folder-pill ${
                      selectedFolder === "unfiled" ? "active" : ""
                    } ${dropFolderTarget === "unfiled" ? "drop-target" : ""}`}
                    onClick={() => setSelectedFolder("unfiled")}
                    onDragOver={(e) => {
                      if (!dragDocId) return;
                      e.preventDefault();
                      setDropFolderTarget("unfiled");
                    }}
                    onDragLeave={() => setDropFolderTarget(null)}
                    onDrop={(e) => {
                      e.preventDefault();
                      setDropFolderTarget(null);
                      if (dragDocId) {
                        handleMoveDocument(dragDocId, null);
                        setDragDocId(null);
                      }
                    }}
                  >
                    <span>Unfiled</span>
                    <span className="folder-count">{unfiledCount}</span>
                  </button>

                  {folders.map((folder) => {
                    const isSelected = selectedFolder === folder.id;
                    const isRenaming = renamingFolderId === folder.id;
                    return (
                      <div
                        key={folder.id}
                        className={`folder-pill ${isSelected ? "active" : ""} ${
                          dropFolderTarget === folder.id ? "drop-target" : ""
                        }`}
                        onClick={() => !isRenaming && setSelectedFolder(folder.id)}
                        onDragOver={(e) => {
                          if (!dragDocId) return;
                          e.preventDefault();
                          setDropFolderTarget(folder.id);
                        }}
                        onDragLeave={() => setDropFolderTarget(null)}
                        onDrop={(e) => {
                          e.preventDefault();
                          setDropFolderTarget(null);
                          if (dragDocId) {
                            handleMoveDocument(dragDocId, folder.id);
                            setDragDocId(null);
                          }
                        }}
                      >
                        {isRenaming ? (
                          <input
                            className="folder-rename-input"
                            autoFocus
                            value={renamingFolderName}
                            onChange={(e) => setRenamingFolderName(e.target.value)}
                            onBlur={() => handleRenameFolder(folder.id)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") handleRenameFolder(folder.id);
                              if (e.key === "Escape") setRenamingFolderId(null);
                            }}
                            onClick={(e) => e.stopPropagation()}
                          />
                        ) : (
                          <>
                            <span className="folder-icon">📁</span>
                            <span className="folder-name">{folder.name}</span>
                            <span className="folder-count">
                              {folder.document_count}
                            </span>
                            <span className="folder-actions">
                              <button
                                type="button"
                                className="mini-icon-btn"
                                title="Rename folder"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setRenamingFolderId(folder.id);
                                  setRenamingFolderName(folder.name);
                                }}
                              >
                                ✎
                              </button>
                              <button
                                type="button"
                                className="mini-icon-btn danger"
                                title="Delete folder (keeps documents as Unfiled)"
                                onClick={(e) => handleDeleteFolder(e, folder.id)}
                              >
                                ×
                              </button>
                            </span>
                          </>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="surface-card">
                <div className="card-toolbar">
                  <div className="filter-group">
                    <select
                      value={filterStatus}
                      onChange={(e) => setFilterStatus(e.target.value)}
                    >
                      <option value="">All statuses</option>
                      <option value="indexed">Indexed</option>
                      <option value="parsed">Parsed</option>
                      <option value="processing">Processing</option>
                      <option value="pending">Pending</option>
                      <option value="needs_review">Needs Review</option>
                      <option value="rejected">Rejected</option>
                    </select>
                    <select
                      value={filterType}
                      onChange={(e) => setFilterType(e.target.value)}
                    >
                      <option value="">All types</option>
                      <option value="pdf">PDF</option>
                      <option value="docx">DOCX</option>
                      <option value="xlsx">XLSX</option>
                    </select>
                    <input
                      type="text"
                      placeholder="Filter by tag..."
                      value={filterTag}
                      onChange={(e) => setFilterTag(e.target.value)}
                    />
                  </div>
                  <button
                    className="chip-btn"
                    onClick={() => {
                      loadDocuments();
                      loadFolders();
                    }}
                    disabled={docsLoading}
                  >
                    {docsLoading ? "Refreshing..." : "Refresh"}
                  </button>
                </div>

                {docsError && <div className="error-banner">{docsError}</div>}

                {documents.length === 0 && !docsLoading ? (
                  <div className="empty-box">
                    No documents in this view. Drop a PDF, DOCX, or XLSX in{" "}
                    <button
                      className="link-inline"
                      onClick={() => setActiveView("upload")}
                    >
                      Upload Files
                    </button>{" "}
                    or drag an existing document into this folder.
                  </div>
                ) : (
                  <div className="table-scroll">
                    <table className="clean-table">
                      <thead>
                        <tr>
                          <th>Document</th>
                          <th>Folder</th>
                          <th>Type</th>
                          <th>Status</th>
                          <th>Chunks</th>
                          <th>Added</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {documents.map((doc) => (
                          <tr
                            key={doc.id}
                            draggable
                            onDragStart={() => setDragDocId(doc.id)}
                            onDragEnd={() => {
                              setDragDocId(null);
                              setDropFolderTarget(null);
                            }}
                            className="draggable-row"
                          >
                            <td>
                              <div className="doc-title">
                                {doc.original_filename}
                              </div>
                              <div className="doc-sub">
                                {formatBytes(doc.size_bytes)} ·{" "}
                                {doc.provenance_count} provenance
                                {doc.tags.length > 0
                                  ? ` · ${doc.tags.join(", ")}`
                                  : ""}
                                {doc.status_reason
                                  ? ` · ${doc.status_reason}`
                                  : ""}
                              </div>
                            </td>
                            <td>
                              <select
                                className="folder-select-inline"
                                value={doc.folder_id || ""}
                                onChange={(e) =>
                                  handleMoveDocument(
                                    doc.id,
                                    e.target.value || null
                                  )
                                }
                              >
                                <option value="">Unfiled</option>
                                {folders.map((f) => (
                                  <option key={f.id} value={f.id}>
                                    📁 {f.name}
                                  </option>
                                ))}
                              </select>
                            </td>
                            <td>
                              <span className="meta-tag">
                                {doc.document_type.toUpperCase()}
                              </span>
                            </td>
                            <td>
                              <span className={statusClass(doc.status)}>
                                {doc.status.replace("_", " ")}
                              </span>
                            </td>
                            <td>{doc.chunk_count}</td>
                            <td className="muted-light">
                              {formatDate(doc.created_at)}
                            </td>
                            <td>
                              <div className="row-actions">
                                <button
                                  className="chip-btn"
                                  onClick={() =>
                                    openChunkInspector(
                                      doc.id,
                                      doc.original_filename
                                    )
                                  }
                                >
                                  Chunks
                                </button>
                                {doc.chunk_count > 0 && (
                                  <button
                                    className="chip-btn"
                                    onClick={() =>
                                      openDocumentSummary(
                                        doc.id,
                                        doc.original_filename
                                      )
                                    }
                                  >
                                    Summarize
                                  </button>
                                )}
                                <button
                                  className="chip-btn chip-btn-danger"
                                  disabled={deletingDocId === doc.id}
                                  onClick={() => setConfirmDeleteDoc(doc)}
                                >
                                  {deletingDocId === doc.id
                                    ? "Deleting..."
                                    : "Delete"}
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {activeView === "upload" && (
          <div className="page-scroll">
            <div className="page-inner">
              <div className="surface-card">
                <p className="card-lead">
                  Drop unmodified <strong>.pdf</strong>, <strong>.docx</strong>,
                  or <strong>.xlsx</strong> files. Originals are archived in
                  MinIO/Silo, deduplicated by SHA-256, parsed, chunked, and
                  embedded automatically.
                </p>

                <div className="upload-fields">
                  <label className="input-label">
                    <span>Destination folder</span>
                    <select
                      value={uploadFolderId}
                      onChange={(e) => setUploadFolderId(e.target.value)}
                    >
                      <option value="">Unfiled (root)</option>
                      {folders.map((f) => (
                        <option key={f.id} value={f.id}>
                          📁 {f.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="input-label">
                    <span>Tags (comma-separated)</span>
                    <input
                      type="text"
                      placeholder="e.g. finance, runbook, ops"
                      value={tagsInput}
                      onChange={(e) => setTagsInput(e.target.value)}
                    />
                  </label>
                  <label className="input-label">
                    <span>Uploaded by (optional)</span>
                    <input
                      type="text"
                      placeholder="e.g. cedric"
                      value={uploaderInput}
                      onChange={(e) => setUploaderInput(e.target.value)}
                    />
                  </label>
                </div>

                <div
                  className={`upload-dropzone ${isDragging ? "active" : ""}`}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setIsDragging(true);
                  }}
                  onDragLeave={() => setIsDragging(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setIsDragging(false);
                    if (e.dataTransfer.files) handleFiles(e.dataTransfer.files);
                  }}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept=".pdf,.docx,.xlsx"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      if (e.target.files) {
                        handleFiles(e.target.files);
                        e.target.value = "";
                      }
                    }}
                  />
                  <div className="drop-glyph">↑</div>
                  <h3>Drop PDF, DOCX, or XLSX files here</h3>
                  <p>or click to browse from your computer (up to 50 MB each)</p>
                </div>

                {uploads.length > 0 && (
                  <div className="upload-activity">
                    <div className="card-toolbar">
                      <h3>Recent Uploads</h3>
                      <button
                        className="text-btn"
                        onClick={() => setUploads([])}
                      >
                        Clear list
                      </button>
                    </div>
                    <div className="activity-list">
                      {uploads.map((item) => {
                        const st = item.pipelineStatus || item.uploadStatus;
                        return (
                          <div key={item.localId} className="activity-row">
                            <div>
                              <div className="activity-head">
                                <span className={statusClass(st)}>
                                  {st.replace("_", " ")}
                                </span>
                                <strong>{item.filename}</strong>
                                <span className="muted-light">
                                  ({formatBytes(item.sizeBytes)})
                                </span>
                              </div>
                              {item.reason && (
                                <p className="activity-reason">{item.reason}</p>
                              )}
                            </div>
                            <div className="row-actions">
                              {item.documentId &&
                                ["indexed", "parsed", "duplicate"].includes(
                                  st
                                ) && (
                                  <button
                                    className="chip-btn"
                                    onClick={() =>
                                      openChunkInspector(
                                        item.documentId!,
                                        item.filename
                                      )
                                    }
                                  >
                                    Inspect Chunks
                                  </button>
                                )}
                              {st === "duplicate" && item.documentId && (
                                <button
                                  className="chip-btn chip-btn-danger"
                                  disabled={deletingDocId === item.documentId}
                                  onClick={() => handleReplaceDuplicate(item)}
                                >
                                  {deletingDocId === item.documentId
                                    ? "Replacing..."
                                    : item.file
                                      ? "Delete & Re-upload"
                                      : "Delete Existing"}
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {activeView === "search" && (
          <div className="page-scroll">
            <div className="page-inner">
              <div className="surface-card">
                <form className="search-row" onSubmit={handleSearch}>
                  <input
                    className="search-field"
                    type="text"
                    placeholder="Search exact terms or concepts across pgvector + full-text..."
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                  />
                  <button
                    className="chip-btn chip-btn-primary"
                    type="submit"
                    disabled={searchLoading}
                  >
                    {searchLoading ? "Searching..." : "Search"}
                  </button>
                </form>

                <div className="filter-group">
                  <select
                    value={searchFolderId}
                    onChange={(e) => setSearchFolderId(e.target.value)}
                  >
                    <option value="">All folders</option>
                    {folders.map((f) => (
                      <option key={f.id} value={f.id}>
                        📁 {f.name}
                      </option>
                    ))}
                  </select>
                  <select
                    value={searchType}
                    onChange={(e) => setSearchType(e.target.value)}
                  >
                    <option value="">All types</option>
                    <option value="pdf">PDF</option>
                    <option value="docx">DOCX</option>
                    <option value="xlsx">XLSX</option>
                  </select>
                  <input
                    type="text"
                    placeholder="Tags filter (comma-separated)"
                    value={searchTags}
                    onChange={(e) => setSearchTags(e.target.value)}
                  />
                  <select
                    value={searchTopK}
                    onChange={(e) => setSearchTopK(Number(e.target.value))}
                  >
                    <option value={6}>Top 6</option>
                    <option value={12}>Top 12</option>
                    <option value={20}>Top 20</option>
                  </select>
                </div>

                {searchError && (
                  <div className="error-banner">{searchError}</div>
                )}

                {hasSearched && !searchLoading && (
                  <div className="muted-light">
                    {searchHits.length} passage(s)
                    {searchModel ? ` · ${searchModel}` : ""}
                  </div>
                )}

                <div className="results-stack">
                  {searchHits.map((hit, idx) => (
                    <article key={hit.chunk_id} className="result-card">
                      <div className="result-head">
                        <div className="result-meta">
                          <span className="cite-pill static">#{idx + 1}</span>
                          <strong>{hit.original_filename}</strong>
                          <span className="meta-tag">
                            {hit.document_type.toUpperCase()}
                          </span>
                          {hit.page_number !== null && (
                            <span className="meta-tag">
                              p.{hit.page_number}
                            </span>
                          )}
                          {hit.sheet_name && (
                            <span className="meta-tag">
                              sheet:{hit.sheet_name}
                            </span>
                          )}
                          {hit.section_heading && (
                            <span className="meta-tag">
                              {hit.section_heading}
                            </span>
                          )}
                        </div>
                        <div className="result-scores">
                          <span className="score-tag">
                            RRF {hit.fused_score.toFixed(4)}
                          </span>
                          {hit.dense_score !== null && (
                            <span className="score-tag">
                              Dense {hit.dense_score.toFixed(3)}
                            </span>
                          )}
                        </div>
                      </div>
                      <pre className="passage-pre">{hit.content}</pre>
                    </article>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Chunk Inspector Modal */}
      {inspectDoc && (
        <div className="modal-overlay" onClick={() => setInspectDoc(null)}>
          <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
            <div className="modal-top">
              <div>
                <h3>{inspectDoc.filename}</h3>
                <p className="doc-sub">
                  {inspectDoc.status} · {inspectDoc.chunks.length} chunk(s)
                </p>
              </div>
              <button
                className="icon-btn"
                onClick={() => setInspectDoc(null)}
              >
                ×
              </button>
            </div>
            <div className="modal-content">
              {inspectDoc.loading && (
                <p className="muted-light">Loading chunks...</p>
              )}
              {inspectDoc.error && (
                <div className="error-banner">{inspectDoc.error}</div>
              )}
              {!inspectDoc.loading &&
                inspectDoc.chunks.length === 0 &&
                !inspectDoc.error && (
                  <p className="muted-light">
                    No chunks stored yet for this document.
                  </p>
                )}
              {inspectDoc.chunks.map((chunk) => (
                <div
                  key={chunk.id}
                  className={`chunk-item ${
                    inspectDoc.highlightChunkId === chunk.id
                      ? "chunk-highlighted"
                      : ""
                  }`}
                >
                  <div className="result-meta">
                    <span className="cite-pill static">
                      Chunk #{chunk.chunk_index}
                    </span>
                    {inspectDoc.highlightChunkId === chunk.id && (
                      <span className="pill pill-ok">Cited source</span>
                    )}
                    {chunk.page_number !== null && (
                      <span className="meta-tag">p.{chunk.page_number}</span>
                    )}
                    {chunk.sheet_name && (
                      <span className="meta-tag">sheet:{chunk.sheet_name}</span>
                    )}
                    {chunk.section_heading && (
                      <span className="meta-tag">{chunk.section_heading}</span>
                    )}
                  </div>
                  <pre className="passage-pre">{chunk.content}</pre>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Confirm Delete Document Modal */}
      {confirmDeleteDoc && (
        <div
          className="modal-overlay"
          onClick={() => !deletingDocId && setConfirmDeleteDoc(null)}
        >
          <div
            className="modal-sheet modal-sheet-sm"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-top">
              <div>
                <h3>Delete document</h3>
                <p className="doc-sub">{confirmDeleteDoc.original_filename}</p>
              </div>
              <button
                className="icon-btn"
                disabled={Boolean(deletingDocId)}
                onClick={() => setConfirmDeleteDoc(null)}
              >
                ×
              </button>
            </div>
            <div className="modal-content">
              <p className="confirm-copy">
                This permanently removes{" "}
                <strong>{confirmDeleteDoc.original_filename}</strong> from
                MinIO/Silo storage along with its{" "}
                <strong>{confirmDeleteDoc.chunk_count} indexed chunk(s)</strong>{" "}
                and provenance records. Once deleted, you can upload the file
                again cleanly.
              </p>
              <div className="modal-footer">
                <button
                  type="button"
                  className="chip-btn"
                  disabled={Boolean(deletingDocId)}
                  onClick={() => setConfirmDeleteDoc(null)}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="chip-btn chip-btn-danger-solid"
                  disabled={deletingDocId === confirmDeleteDoc.id}
                  onClick={() => handleConfirmDeleteDocument(confirmDeleteDoc)}
                >
                  {deletingDocId === confirmDeleteDoc.id
                    ? "Deleting..."
                    : "Delete permanently"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Document Summary Modal */}
      {summaryModal && (
        <div className="modal-overlay" onClick={() => setSummaryModal(null)}>
          <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
            <div className="modal-top">
              <div>
                <h3>Summary · {summaryModal.filename}</h3>
                {summaryModal.data && (
                  <p className="doc-sub">
                    {summaryModal.data.llm_backend}/
                    {summaryModal.data.llm_model} ·{" "}
                    {summaryModal.data.sections.length} section(s)
                  </p>
                )}
              </div>
              <button
                className="icon-btn"
                onClick={() => setSummaryModal(null)}
              >
                ×
              </button>
            </div>
            <div className="modal-content">
              {summaryModal.loading && (
                <div className="typing-row">
                  <div className="typing-dots">
                    <span />
                    <span />
                    <span />
                  </div>
                  <span className="muted-light">
                    Generating grounded summary via Ollama...
                  </span>
                </div>
              )}
              {summaryModal.error && (
                <div className="error-banner">{summaryModal.error}</div>
              )}
              {summaryModal.data && (
                <>
                  <div className="assistant-text">
                    {renderCitedText(
                      summaryModal.data.summary,
                      summaryModal.data.citations
                    )}
                  </div>
                  {summaryModal.data.sections.length > 1 && (
                    <div className="results-stack">
                      {summaryModal.data.sections.map((sec, i) => (
                        <div key={i} className="chunk-item">
                          <div className="result-meta">
                            <strong>{sec.section_label}</strong>
                            <span className="meta-tag">
                              {sec.source_ids.join(", ")}
                            </span>
                          </div>
                          <div className="section-summary-text">
                            {renderCitedText(
                              sec.summary,
                              summaryModal.data!.citations
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
