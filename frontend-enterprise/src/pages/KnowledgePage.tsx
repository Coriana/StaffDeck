import {
  AuditOutlined,
  CheckOutlined,
  CloseOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  FileAddOutlined,
  FileMarkdownOutlined,
  HistoryOutlined,
  InboxOutlined,
  MoreOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  RightOutlined,
  TeamOutlined,
} from '../icons';
import type { HTMLAttributes, ReactNode } from 'react';
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { BookOpen, Copy, Network, Search } from 'lucide-react';
import { api, ApiError, TENANT_ID } from '../api/client';
import { loadEmployeeDirectory } from '../api/employee-directory';
import { isEnterpriseAdmin, type EnterpriseAuthUser } from '../auth';
import AppHeader from '@/components/AppHeader';
import CapabilityScopeLoading from '@/components/CapabilityScopeLoading';
import {
  CapabilityScopeBadge,
  CapabilityScopeControl,
  normalizeCapabilityScope,
} from '@/components/CapabilityScopeControl';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/DataTable';
import KnowledgeGraphCanvas from '@/components/KnowledgeGraphCanvas';
import { ModelConfigDropdown } from '@/components/ModelConfigDropdown';
import { Paginator } from '@/components/Paginator';
import { ResourceImportDialog } from '@/components/ResourceImportDialog';
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
  Dialog,
  DialogContent,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  Progress,
  Select as UISelect,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
} from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { notify } from '@/components/ui/app-toast';
import { cn, formatCount } from '@/lib/utils';
import { DIALOG_CANCEL_BUTTON_CLASS, DIALOG_FOOTER_CLASS, DIALOG_PRIMARY_BUTTON_CLASS, MENU_CONTENT_CLASS, MENU_ITEM_CLASS, MENU_ITEM_DANGER_CLASS, OUTLINE_ACTION_BUTTON_SM_CLASS, SEARCH_COMBO_BUTTON_CLASS, SEARCH_COMBO_CLASS, SEARCH_COMBO_INPUT_CLASS, SELECT_TRIGGER_CLASS } from '@/lib/enterprise-ui';
import {
  clearSharedAgentScope,
  emitAgentScopeChange,
  isTeamScope,
  persistSharedAgentScope,
  readEmployeeScope,
} from '@/lib/agent-scope-storage';
import IconAdd from '../assets/icons/add.svg?react';
import IconChevronDown from '../assets/icons/chevron-down.svg?react';
import IconClear from '../assets/icons/field-clear.svg?react';
import IconRefresh from '../assets/icons/refresh.svg?react';
import IconSearch from '../assets/icons/search.svg?react';
import {
  canManageEmployeeAgent,
  isEmptyDefaultKnowledgeBase,
  knowledgeBaseCounts,
  openGalleryAgentId,
  openGalleryImportSourceOptions,
  resourceCreatorName,
  visibleEmployeeAgents,
} from '../employee';
import { useClientPagination } from '../hooks/useClientPagination';
import { renderMarkdownBlocks } from './chat/chatHelpers';
import './knowledge-workspace.css';
import type {
  CapabilityScope,
  KnowledgeBaseRead,
  KnowledgeBucketRead,
  KnowledgeChunkRead,
  KnowledgeConceptRead,
  KnowledgeDiscoveryRead,
  KnowledgeDocumentRead,
  KnowledgeIngestJobRead,
  KnowledgeSearchResponse,
  AgentProfileRead,
  ModelConfigRead,
} from '../types';

const KNOWLEDGE_PAGE_SIZE = 10;
const KNOWLEDGE_SEARCH_MODEL_STORAGE_KEY = 'knowledge-search-model';
const TERMINAL_KNOWLEDGE_JOB_STATUSES = new Set(['succeeded', 'failed', 'cancelled']);
const KnowledgeGraphVisualization = lazy(() => import('@/components/knowledge/KnowledgeGraphVisualization').then(
  (module) => ({ default: module.KnowledgeGraphVisualization }),
));

type KnowledgeBaseVersionRead = {
  id: string;
  version: string;
  name: string;
  description?: string;
  status: string;
  is_head: boolean;
  is_base: boolean;
  updated_at: string;
  created_at: string;
};

type IngestStepView = {
  key: string;
  label: string;
  progress: number;
  status: 'pending' | 'running' | 'done';
};

type OkfLintIssue = {
  issue_type?: string;
  title?: string;
  message?: string;
  concept_id?: string;
  concept_type?: string;
  document_id?: string;
};

const DEFAULT_INGEST_STEPS: IngestStepView[] = [
  { key: 'queued', label: 'Queued', progress: 0, status: 'pending' },
  { key: 'parsing', label: 'Parse Source Material', progress: 0.08, status: 'pending' },
  { key: 'normalizing', label: 'Normalize Source Material', progress: 0.16, status: 'pending' },
  { key: 'documenting', label: 'Write Document Page', progress: 0.24, status: 'pending' },
  { key: 'bucketing', label: 'Plan Knowledge Graph', progress: 0.36, status: 'pending' },
  { key: 'bucket_writing', label: 'Write to Knowledge Graph', progress: 0.48, status: 'pending' },
  { key: 'chunking', label: 'Generate Citation Sources', progress: 0.62, status: 'pending' },
  { key: 'summarizing', label: 'Refresh Table of Contents', progress: 0.74, status: 'pending' },
  { key: 'discovering', label: 'Discover SOP/Tool', progress: 0.88, status: 'pending' },
  { key: 'done', label: 'Complete Ingestion', progress: 1, status: 'pending' },
];

type KnowledgePageProps = {
  currentUser?: EnterpriseAuthUser;
  onLogout?: () => void;
};

function resolveKnowledgeAgentScope(
  rows: AgentProfileRead[],
  currentUser: EnterpriseAuthUser | undefined,
  currentAgentId: string,
): string {
  const currentAgent = rows.find((item) => item.id === currentAgentId);
  if (currentAgent) {
    if (!currentAgent.is_overall || isEnterpriseAdmin(currentUser)) return currentAgent.id;
  }
  if (isEnterpriseAdmin(currentUser)) return '';
  return visibleEmployeeAgents(rows, currentUser, { activeOnly: true })[0]?.id || '';
}

function effectiveKnowledgeAgentId(rows: AgentProfileRead[], agentId: string): string {
  const agent = rows.find((item) => item.id === agentId);
  return agent && !agent.is_overall ? agent.id : '';
}

export default function KnowledgeManagePage({ currentUser, onLogout }: KnowledgePageProps = {}) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [documents, setDocuments] = useState<KnowledgeDocumentRead[]>([]);
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBaseRead[]>([]);
  const [selectedDocument, setSelectedDocument] = useState<KnowledgeDocumentRead | null>(null);
  const [buckets, setBuckets] = useState<KnowledgeBucketRead[]>([]);
  const [loading, setLoading] = useState(false);
  const [panelState, setPanelState] = useState({ bases: 'loading', documents: 'loading' });
  const [panelErrors, setPanelErrors] = useState<Record<string, string>>({});
  const refreshSequence = useRef(0);
  const [agentId, setAgentId] = useState(readEmployeeScope);
  const [agentScopeLoaded, setAgentScopeLoaded] = useState(false);
  const [agents, setAgents] = useState<AgentProfileRead[]>([]);
  const [importOpen, setImportOpen] = useState(false);
  const [importMode, setImportMode] = useState<'plaza' | 'employee'>('plaza');
  const [importSourceAgentId, setImportSourceAgentId] = useState('');
  const [importSourceKnowledgeBases, setImportSourceKnowledgeBases] = useState<KnowledgeBaseRead[]>([]);
  const [importSelectedKnowledgeBaseIds, setImportSelectedKnowledgeBaseIds] = useState<string[]>([]);
  const [importLoading, setImportLoading] = useState(false);
  const [editingKnowledgeBase, setEditingKnowledgeBase] = useState<KnowledgeBaseRead | null>(null);
  const [deleteKbTarget, setDeleteKbTarget] = useState<KnowledgeBaseRead | null>(null);
  const [knowledgeBaseDraft, setKnowledgeBaseDraft] = useState({
    name: '',
    description: '',
    status: 'active',
    capability_scope: 'general' as CapabilityScope,
  });
  const [versionKnowledgeBase, setVersionKnowledgeBase] = useState<KnowledgeBaseRead | null>(null);
  const [knowledgeBaseVersions, setKnowledgeBaseVersions] = useState<KnowledgeBaseVersionRead[]>([]);
  const [editingDocument, setEditingDocument] = useState<KnowledgeDocumentRead | null>(null);
  const [documentDraft, setDocumentDraft] = useState({ title: '', status: 'ready', content_md: '' });
  const [documentEditorMode, setDocumentEditorMode] = useState<'edit' | 'preview'>('edit');
  const [editingBucket, setEditingBucket] = useState<KnowledgeBucketRead | null>(null);
  const [bucketDraft, setBucketDraft] = useState({ title: '', summary: '' });
  const [bucketChunks, setBucketChunks] = useState<KnowledgeChunkRead[]>([]);
  const [chunkDrafts, setChunkDrafts] = useState<Record<string, { content: string; summary: string }>>({});
  const [contentSaving, setContentSaving] = useState(false);
  const [documentSearch, setDocumentSearch] = useState('');
  const [knowledgeBaseFilter, setKnowledgeBaseFilter] = useState('__all__');
  const [searchQuery, setSearchQuery] = useState('');
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchResult, setSearchResult] = useState<KnowledgeSearchResponse | null>(null);
  const [modelConfigs, setModelConfigs] = useState<ModelConfigRead[]>([]);
  const [selectedSearchModelId, setSelectedSearchModelId] = useState(
    () => window.localStorage.getItem(`${KNOWLEDGE_SEARCH_MODEL_STORAGE_KEY}:${TENANT_ID}`) || '',
  );
  const [okfConcepts, setOkfConcepts] = useState<KnowledgeConceptRead[]>([]);
  const [okfLoading, setOkfLoading] = useState(false);
  const [okfImportOpen, setOkfImportOpen] = useState(false);
  const [okfImporting, setOkfImporting] = useState(false);
  const [okfLintIssues, setOkfLintIssues] = useState<OkfLintIssue[]>([]);
  const [okfLintReportOpen, setOkfLintReportOpen] = useState(false);
  const [okfLintKnowledgeBase, setOkfLintKnowledgeBase] = useState<KnowledgeBaseRead | null>(null);
  const [viewingConcept, setViewingConcept] = useState<KnowledgeConceptRead | null>(null);
  const [editingConcept, setEditingConcept] = useState<KnowledgeConceptRead | null>(null);
  const [conceptDraft, setConceptDraft] = useState('');
  const conceptEditorType = editingConcept
    ? okfFrontmatterValue(conceptDraft, 'type', editingConcept.concept_type || 'Topic')
    : 'Topic';
  const conceptEditorTitle = editingConcept
    ? okfFrontmatterValue(conceptDraft, 'title', editingConcept.title || editingConcept.concept_id)
    : '';
  const conceptEditorDescription = editingConcept
    ? okfFrontmatterValue(conceptDraft, 'description', editingConcept.description || '')
    : '';

  const currentAgent = useMemo(() => agents.find((item) => item.id === agentId), [agents, agentId]);
  const isOverallAgent = !currentAgent || currentAgent.is_overall;
  const canManageCurrentScope = currentAgent
    ? canManageEmployeeAgent(currentAgent, currentUser)
    : isEnterpriseAdmin(currentUser);
  const effectiveAgentId = currentAgent && !currentAgent.is_overall ? agentId : '';
  const visibleKnowledgeBases = useMemo(
    () => knowledgeBases.filter((item) => !isEmptyDefaultKnowledgeBase(item)),
    [knowledgeBases],
  );
  const selectedKnowledgeBase = useMemo(() => {
    if (selectedDocument) {
      return visibleKnowledgeBases.find((item) => item.id === selectedDocument.knowledge_base_id) || null;
    }
    if (knowledgeBaseFilter !== '__all__') {
      return visibleKnowledgeBases.find((item) => item.id === knowledgeBaseFilter) || null;
    }
    return visibleKnowledgeBases[0] || null;
  }, [knowledgeBaseFilter, selectedDocument, visibleKnowledgeBases]);
  const selectedBaseCreator = selectedKnowledgeBase ? resourceCreatorName(selectedKnowledgeBase) : '';
  const filteredKnowledgeBases = useMemo(() => {
    const query = documentSearch.trim().toLowerCase();
    if (!query) return visibleKnowledgeBases;
    return visibleKnowledgeBases.filter((item) => {
      const searchable = [
        item.name,
        item.description,
        item.status,
        item.version,
        resourceCreatorName(item),
        item.branch_sync_state,
        item.document_count,
        item.bucket_count,
        item.chunk_count,
      ]
        .filter((value) => value !== undefined && value !== null)
        .join(' ')
        .toLowerCase();
      return searchable.includes(query);
    });
  }, [documentSearch, visibleKnowledgeBases]);

  const pageTitle = isOverallAgent ? 'Knowledge Base Marketplace' : 'Knowledge Base';
  const listLabel = isOverallAgent ? 'Knowledge Base Marketplace List' : 'Knowledge Base List';
  const listEmptyText = panelState.bases === 'error' ? 'Failed to load. Please retry.'
    : panelState.bases === 'loading' ? 'Loading'
    : isOverallAgent ? 'No knowledge bases yet. Click "Add" to create one.' : 'No knowledge bases for the current employee.';

  const stats = useMemo(() => ({
    total: visibleKnowledgeBases.length,
    documents: visibleKnowledgeBases.reduce((sum, item) => sum + (item.document_count || 0), 0),
  }), [visibleKnowledgeBases]);

  const pagination = useClientPagination(filteredKnowledgeBases, KNOWLEDGE_PAGE_SIZE, documentSearch);

  useEffect(() => {
    void loadAgentScope();
  }, [currentUser?.id]);

  useEffect(() => {
    if (!agentScopeLoaded) return;
    const resolvedAgentId = resolveKnowledgeAgentScope(agents, currentUser, agentId);
    if (resolvedAgentId !== agentId) {
      clearKnowledgeViewState();
      applyResolvedAgentScope(resolvedAgentId);
      return;
    }
    if (!isEnterpriseAdmin(currentUser) && !resolvedAgentId) {
      clearKnowledgeViewState();
      return;
    }
    void refresh(effectiveKnowledgeAgentId(agents, resolvedAgentId));
    return () => { refreshSequence.current += 1; };
  }, [agentScopeLoaded, agentId, agents, currentUser?.id]);

  useEffect(() => {
    api
      .get<ModelConfigRead[]>(`/api/enterprise/model-configs?tenant_id=${TENANT_ID}`)
      .then((items) => {
        const enabled = items.filter((item) => item.enabled);
        setModelConfigs(enabled);
        setSelectedSearchModelId((current) => {
          if (current && enabled.some((item) => item.id === current)) return current;
          const fallback = enabled.find((item) => item.is_default)?.id || enabled[0]?.id || '';
          if (fallback) {
            window.localStorage.setItem(`${KNOWLEDGE_SEARCH_MODEL_STORAGE_KEY}:${TENANT_ID}`, fallback);
          }
          return fallback;
        });
      })
      .catch(() => setModelConfigs([]));
  }, []);

  useEffect(() => {
    if (searchParams.get('add') !== 'plaza') return;
    if (agents.length === 0) return;
    const resourceId = searchParams.get('resourceId') || undefined;
    if (isOverallAgent) {
      notify.warning('Select a digital employee before copying a knowledge base from the Marketplace.');
    } else {
      void openImportKnowledgeBases('plaza', resourceId);
    }
    const next = new URLSearchParams(searchParams);
    next.delete('add');
    next.delete('resourceId');
    setSearchParams(next, { replace: true });
  }, [agents.length, isOverallAgent, searchParams, setSearchParams]);

  useEffect(() => {
    if (knowledgeBaseFilter !== '__all__' && !visibleKnowledgeBases.some((item) => item.id === knowledgeBaseFilter)) {
      setKnowledgeBaseFilter('__all__');
    }
  }, [visibleKnowledgeBases, knowledgeBaseFilter]);

  useEffect(() => {
    const onScopeChange = (event: Event) => {
      const next = (event as CustomEvent<{ agentId?: string }>).detail?.agentId || '';
      setAgentId(next && !isTeamScope(next) ? next : readEmployeeScope());
    };
    window.addEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
    return () => window.removeEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
  }, []);

  function applyResolvedAgentScope(nextAgentId: string) {
    if (nextAgentId === agentId) return;
    if (nextAgentId) {
      persistSharedAgentScope(nextAgentId, currentUser?.id);
    } else {
      clearSharedAgentScope(currentUser?.id);
    }
    setAgentId(nextAgentId);
    emitAgentScopeChange(nextAgentId);
  }

  function clearKnowledgeViewState() {
    refreshSequence.current += 1;
    setDocuments([]);
    setKnowledgeBases([]);
    setSelectedDocument(null);
    setBuckets([]);
    setOkfConcepts([]);
    setOkfLintIssues([]);
    setSearchResult(null);
  }

  async function loadAgentScope() {
    setAgentScopeLoaded(false);
    try {
      const agentRows = await loadEmployeeDirectory();
      setAgents(agentRows);
      const resolvedAgentId = resolveKnowledgeAgentScope(agentRows, currentUser, agentId);
      if (resolvedAgentId !== agentId) {
        clearKnowledgeViewState();
        applyResolvedAgentScope(resolvedAgentId);
      }
      setAgentScopeLoaded(true);
    } catch (error) {
      clearKnowledgeViewState();
      notify.error(error instanceof Error ? error.message : 'Failed to load employee');
      setAgentScopeLoaded(true);
    }
  }

  async function refresh(
    scopedAgentId = effectiveAgentId,
    preferredDocument: KnowledgeDocumentRead | null = selectedDocument,
  ) {
    if (!agentScopeLoaded) return;
    if (!isEnterpriseAdmin(currentUser) && !scopedAgentId) {
      clearKnowledgeViewState();
      return;
    }
    setLoading(true);
    const sequence = ++refreshSequence.current;
    const isCurrentRefresh = () => sequence === refreshSequence.current;
    setPanelErrors({});
    setPanelState({ bases: 'loading', documents: 'loading' });
    setDocuments([]); setKnowledgeBases([]); setSelectedDocument(null); setBuckets([]);
    try {
      const suffix = scopedAgentId ? `&agent_id=${encodeURIComponent(scopedAgentId)}` : '';
      async function loadPanel<T>(key: 'bases' | 'documents', path: string, apply: (value: T) => void) {
        try {
          const rows = await api.get<T>(path);
          if (!isCurrentRefresh()) return null;
          apply(rows);
          setPanelState((state) => ({ ...state, [key]: 'ready' }));
          return rows;
        } catch (error) {
          if (!isCurrentRefresh()) return null;
          const message = error instanceof Error ? error.message : 'Failed to load. Please retry.';
          setPanelErrors((errors) => ({ ...errors, [key]: message }));
          setPanelState((state) => ({ ...state, [key]: 'error' }));
          notify.error(message);
          return null;
        }
      }
      const [docResult, kbResult] = await Promise.all([
        loadPanel<KnowledgeDocumentRead[]>('documents', `/api/enterprise/knowledge/documents?tenant_id=${TENANT_ID}${suffix}`, setDocuments),
        loadPanel<KnowledgeBaseRead[]>('bases', `/api/enterprise/knowledge-bases?tenant_id=${TENANT_ID}${suffix}`, setKnowledgeBases),
      ]);
      if (!isCurrentRefresh()) return;
      const docRows = docResult || [];
      const kbRows = kbResult || [];
      const scopedDocRows =
        knowledgeBaseFilter === '__all__'
          ? docRows
          : docRows.filter((item) => item.knowledge_base_id === knowledgeBaseFilter);
      const current = preferredDocument
        ? scopedDocRows.find((item) => item.id === preferredDocument.id)
          || scopedDocRows.find((item) => (
            item.knowledge_base_id === preferredDocument.knowledge_base_id
            && item.filename === preferredDocument.filename
          ))
          || scopedDocRows[0]
          || null
        : scopedDocRows[0] || null;
      setSelectedDocument(current);
      if (current) {
        await loadBuckets(current, false);
      } else {
        setBuckets([]);
        const visibleKbRows = kbRows.filter((item) => !isEmptyDefaultKnowledgeBase(item));
        const fallbackKnowledgeBaseId =
          knowledgeBaseFilter !== '__all__' ? knowledgeBaseFilter : visibleKbRows[0]?.id || '';
        await loadOkfConcepts(fallbackKnowledgeBaseId, false);
      }
    } catch (error) {
      if (isCurrentRefresh()) notify.error(error instanceof Error ? error.message : 'Failed to Refresh Knowledge Base');
    } finally {
      if (isCurrentRefresh()) setLoading(false);
    }
  }

  async function loadBuckets(document: KnowledgeDocumentRead, select = true) {
    if (select) setSelectedDocument(document);
    setBuckets([]);
    setSearchResult(null);
    try {
      const [rows] = await Promise.all([
        api.get<KnowledgeBucketRead[]>(
          `/api/enterprise/knowledge/documents/${document.id}/buckets?tenant_id=${TENANT_ID}${effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : ''}`,
        ),
        loadOkfConcepts(document.knowledge_base_id, false),
      ]);
      setBuckets(rows);
    } catch (error) {
      setBuckets([]);
      notify.error(error instanceof Error ? error.message : 'Failed to load internal index');
    }
  }

  async function loadOkfConcepts(knowledgeBaseId?: string, showLoading = true) {
    if (!knowledgeBaseId) {
      setOkfConcepts([]);
      setOkfLintIssues([]);
      return;
    }
    if (showLoading) setOkfLoading(true);
    const suffix = effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const rows = await api.get<KnowledgeConceptRead[]>(
        `/api/enterprise/knowledge-bases/${knowledgeBaseId}/okf/concepts?tenant_id=${TENANT_ID}${suffix}`,
      );
      setOkfConcepts(rows);
      setOkfLintIssues([]);
    } catch (error) {
      setOkfConcepts([]);
      if (error instanceof ApiError && error.status === 404) {
        setOkfLintIssues([]);
        return;
      }
      notify.error(error instanceof Error ? error.message : 'Failed to load knowledge graph');
    } finally {
      if (showLoading) setOkfLoading(false);
    }
  }

  function selectKnowledgeBase(knowledgeBaseId: string) {
    setKnowledgeBaseFilter(knowledgeBaseId);
    const nextDocument =
      knowledgeBaseId === '__all__'
        ? documents[0] || null
        : documents.find((item) => item.knowledge_base_id === knowledgeBaseId) || null;
    if (nextDocument) {
      void loadBuckets(nextDocument);
      return;
    }
    setSelectedDocument(null);
    setBuckets([]);
    setSearchResult(null);
    void loadOkfConcepts(knowledgeBaseId === '__all__' ? undefined : knowledgeBaseId);
  }

  async function runKnowledgeSearch() {
    const query = searchQuery.trim();
    if (!query) {
      notify.warning('Enter a question to test knowledge retrieval.');
      return;
    }
    setSearchLoading(true);
    try {
      const response = await api.post<KnowledgeSearchResponse>('/api/enterprise/knowledge/search', {
        tenant_id: TENANT_ID,
        agent_id: effectiveAgentId || undefined,
        knowledge_base_ids:
          knowledgeBaseFilter !== '__all__'
            ? [knowledgeBaseFilter]
            : selectedDocument?.knowledge_base_id
              ? [selectedDocument.knowledge_base_id]
              : undefined,
        query,
        model_config_id: selectedSearchModelId || undefined,
        mode: 'debug',
        max_depth: 3,
        need_evidence_pack: true,
      });
      setSearchResult(response);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Knowledge Retrieval Failed');
    } finally {
      setSearchLoading(false);
    }
  }

  async function openImportKnowledgeBases(mode: 'plaza' | 'employee' = 'plaza', selectedResourceId?: string) {
    try {
      const agentRows = agents.length ? agents : await loadEmployeeDirectory();
      setAgents(agentRows);
      setImportMode(mode);
      const firstSource = mode === 'plaza'
        ? openGalleryAgentId(agentRows)
        : visibleEmployeeAgents(agentRows, currentUser, { activeOnly: true, excludeAgentId: agentId })[0]?.id || '';
      setImportSourceAgentId(firstSource);
      setImportSelectedKnowledgeBaseIds([]);
      setImportOpen(true);
      if (firstSource) {
        const sourceRows = await loadImportSourceKnowledgeBases(firstSource);
        if (selectedResourceId && sourceRows.some((item) => item.id === selectedResourceId)) {
          setImportSelectedKnowledgeBaseIds([selectedResourceId]);
        }
      } else {
        setImportSourceKnowledgeBases([]);
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load employee');
    }
  }

  async function loadImportSourceKnowledgeBases(sourceAgentId: string): Promise<KnowledgeBaseRead[]> {
    setImportSourceKnowledgeBases([]);
    setImportSelectedKnowledgeBaseIds([]);
    if (!sourceAgentId) return [];
    try {
      const rows = await api.get<KnowledgeBaseRead[]>(
        `/api/enterprise/knowledge-bases?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(sourceAgentId)}`,
      );
      const activeRows = rows.filter((item) => item.status === 'active');
      setImportSourceKnowledgeBases(activeRows);
      return activeRows;
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load source knowledge base');
      return [];
    }
  }

  async function submitImportKnowledgeBases() {
    if (!agentId) {
      notify.warning('Select a digital employee first.');
      return;
    }
    if (!importSourceAgentId) {
      notify.warning(importMode === 'plaza' ? 'Select the Marketplace' : 'Select an employee to copy from');
      return;
    }
    if (importSelectedKnowledgeBaseIds.length === 0) {
      notify.warning('Select a knowledge base to copy');
      return;
    }
    setImportLoading(true);
    try {
      const result = await api.post<{ imported: Array<Record<string, unknown>>; missing: Array<Record<string, unknown>> }>(
        `/api/enterprise/agents/${agentId}/resources/import`,
        {
          tenant_id: TENANT_ID,
          source_agent_id: importSourceAgentId,
          resource_type: 'knowledge_base',
          resource_ids: importSelectedKnowledgeBaseIds,
        },
      );
      const importedCount = result.imported?.length || 0;
      const missingCount = result.missing?.length || 0;
      notify.success(`Copied ${formatCount(importedCount, 'knowledge base')}${missingCount ? `; ${missingCount} not copied` : ''}.`);
      setImportOpen(false);
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to copy knowledge base');
    } finally {
      setImportLoading(false);
    }
  }

  function handleCreateAction(key: string) {
    if (key === 'blank') {
      navigate('/enterprise/knowledge/new');
      return;
    }
    if (key === 'okf') {
      setOkfImportOpen(true);
      return;
    }
    if (key === 'plaza') {
      void openImportKnowledgeBases('plaza');
      return;
    }
    if (key === 'employee') {
      void openImportKnowledgeBases('employee');
    }
  }

  async function importOkfFile(file: File) {
    setOkfImporting(true);
    try {
      const contentBase64 = await fileToBase64(file);
      await api.post('/api/enterprise/knowledge/okf/import', {
        tenant_id: TENANT_ID,
        agent_id: effectiveAgentId || undefined,
        knowledge_base_id: selectedKnowledgeBase?.id,
        filename: file.name,
        content_base64: contentBase64,
      });
      notify.success('Knowledge base backup imported.');
      setOkfImportOpen(false);
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to import the knowledge base backup.');
    } finally {
      setOkfImporting(false);
    }
  }

  async function exportOkfBundle(targetKnowledgeBase = selectedKnowledgeBase) {
    if (!targetKnowledgeBase) {
      notify.warning('Select a Knowledge Base First');
      return;
    }
    const suffix = effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const blob = await api.blob(
        `/api/enterprise/knowledge-bases/${targetKnowledgeBase.id}/okf/export?tenant_id=${TENANT_ID}${suffix}`,
      );
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${targetKnowledgeBase.name || targetKnowledgeBase.id}-okf.zip`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
      notify.success('Knowledge base backup exported.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to export the knowledge base backup.');
    }
  }

  async function lintOkfBundle(targetKnowledgeBase = selectedKnowledgeBase) {
    if (!targetKnowledgeBase) {
      notify.warning('Select a Knowledge Base First');
      return;
    }
    if (targetKnowledgeBase.id !== selectedKnowledgeBase?.id) {
      selectKnowledgeBase(targetKnowledgeBase.id);
    }
    const suffix = effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    setOkfLoading(true);
    try {
      const result = await api.post<{ status: string; issue_count: number; issues: OkfLintIssue[] }>(
        `/api/enterprise/knowledge-bases/${targetKnowledgeBase.id}/okf/lint?tenant_id=${TENANT_ID}${suffix}`,
      );
      setOkfLintIssues(result.issues || []);
      setOkfLintKnowledgeBase(targetKnowledgeBase);
      setOkfLintReportOpen(true);
      notify.success(result.issue_count ? `Found ${formatCount(result.issue_count, 'suggestion')} to review.` : 'Knowledge graph check passed.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Knowledge Graph Check Failed');
    } finally {
      setOkfLoading(false);
    }
  }

  function openConceptEditor(row: KnowledgeConceptRead) {
    setEditingConcept(row);
    setConceptDraft(row.content_md || '');
  }

  function openConceptViewer(row: KnowledgeConceptRead) {
    setViewingConcept(row);
  }

  function editViewingConcept() {
    if (!viewingConcept) return;
    const concept = viewingConcept;
    setViewingConcept(null);
    openConceptEditor(concept);
  }

  async function saveConcept() {
    if (!editingConcept || !selectedKnowledgeBase) return;
    const suffix = effectiveAgentId ? `?agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const next = await api.put<KnowledgeConceptRead>(
        `/api/enterprise/knowledge-bases/${selectedKnowledgeBase.id}/okf/concepts/${conceptPath(editingConcept.concept_id)}${suffix}`,
        {
          tenant_id: TENANT_ID,
          document_id: editingConcept.document_id,
          content_md: conceptDraft,
          status: editingConcept.status,
        },
      );
      setOkfConcepts((current) => current.map((item) => (item.id === next.id ? next : item)));
      setEditingConcept(null);
      notify.success('Knowledge Graph Saved');
      await loadOkfConcepts(selectedKnowledgeBase.id, false);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save knowledge graph');
    }
  }

  function openEditKnowledgeBase(row: KnowledgeBaseRead) {
    setEditingKnowledgeBase(row);
    setKnowledgeBaseDraft({
      name: row.name,
      description: row.description || '',
      status: row.status === 'archived' ? 'archived' : 'active',
      capability_scope: normalizeCapabilityScope(row.capability_scope),
    });
  }

  async function saveKnowledgeBase() {
    if (!editingKnowledgeBase) return;
    const suffix = effectiveAgentId ? `?agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const next = await api.put<KnowledgeBaseRead>(`/api/enterprise/knowledge-bases/${editingKnowledgeBase.id}${suffix}`, {
        tenant_id: TENANT_ID,
        name: knowledgeBaseDraft.name,
        description: knowledgeBaseDraft.description,
        status: knowledgeBaseDraft.status,
        capability_scope: knowledgeBaseDraft.capability_scope,
      });
      setKnowledgeBases((current) => current.map((item) => (item.id === next.id ? next : item)));
      setEditingKnowledgeBase(null);
      notify.success('Knowledge Base Saved');
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save knowledge base');
    }
  }

  async function setKnowledgeBaseStatus(row: KnowledgeBaseRead, active: boolean) {
    const suffix = effectiveAgentId ? `?agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const next = await api.put<KnowledgeBaseRead>(`/api/enterprise/knowledge-bases/${row.id}${suffix}`, {
        tenant_id: TENANT_ID,
        status: active ? 'active' : 'archived',
      });
      setKnowledgeBases((current) => current.map((item) => (item.id === next.id ? next : item)));
      notify.success(active ? 'Knowledge base is online' : 'Knowledge base is offline');
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not update the knowledge base status.');
    }
  }

  function deleteKnowledgeBase(row: KnowledgeBaseRead) {
    setDeleteKbTarget(row);
  }

  async function runDeleteKnowledgeBase() {
    const row = deleteKbTarget;
    if (!row) return;
    const branchMode = !isOverallAgent;
    const suffix = effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      await api.delete(`/api/enterprise/knowledge-bases/${row.id}?tenant_id=${TENANT_ID}${suffix}`);
      notify.success(branchMode ? 'Removed Knowledge Base' : 'Deleted Knowledge Base');
      setDeleteKbTarget(null);
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Delete Failed');
    }
  }

  async function openKnowledgeBaseVersions(row: KnowledgeBaseRead) {
    const suffix = effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
    try {
      const versions = await api.get<KnowledgeBaseVersionRead[]>(
        `/api/enterprise/knowledge-bases/${row.id}/versions?tenant_id=${TENANT_ID}${suffix}`,
      );
      setVersionKnowledgeBase(row);
      setKnowledgeBaseVersions(versions);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load version');
    }
  }

  async function syncKnowledgeBaseFromOverall(row: KnowledgeBaseRead) {
    if (!agentId) {
      notify.warning('Select Employee');
      return;
    }
    try {
      await api.post(`/api/enterprise/knowledge-bases/${row.id}/sync-from-overall?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(agentId)}`);
      notify.success('Synced from Marketplace');
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Sync Failed');
    }
  }

  async function promoteKnowledgeBaseToOverall(row: KnowledgeBaseRead) {
    if (!agentId) {
      notify.warning('Select Employee');
      return;
    }
    try {
      await api.post(`/api/enterprise/knowledge-bases/${row.id}/promote-to-overall?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(agentId)}`);
      notify.success('Published to Marketplace');
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Push Failed');
    }
  }

  async function rollbackKnowledgeBaseVersion(version: KnowledgeBaseVersionRead) {
    if (!versionKnowledgeBase || !effectiveAgentId) return;
    try {
      await api.post(`/api/enterprise/knowledge-bases/${versionKnowledgeBase.id}/rollback`, {
        tenant_id: TENANT_ID,
        agent_id: effectiveAgentId,
        version: version.version,
      });
      notify.success(`Roll Back to ${version.version}`);
      await openKnowledgeBaseVersions(versionKnowledgeBase);
      await refresh();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Rollback Failed');
    }
  }

  function openEditDocument(row: KnowledgeDocumentRead) {
    const metadata = row.metadata || {};
    const documentCard = isRecord(metadata.document_card) ? metadata.document_card : {};
    const fallback = String(documentCard.summary || row.title || row.filename);
    setEditingDocument(row);
    setDocumentDraft({
      title: row.title || row.filename,
      status: row.status,
      content_md: documentSourceMarkdown(row, fallback),
    });
    setDocumentEditorMode('edit');
  }

  async function saveDocument() {
    if (!editingDocument) return;
    if (!documentDraft.content_md.trim()) {
      notify.warning('Document content cannot be empty');
      return;
    }
    setContentSaving(true);
    try {
      const query = effectiveAgentId ? `?agent_id=${encodeURIComponent(effectiveAgentId)}` : '';
      const next = await api.put<KnowledgeDocumentRead>(
        `/api/enterprise/knowledge/documents/${editingDocument.id}${query}`,
        {
          tenant_id: TENANT_ID,
          title: documentDraft.title,
          status: documentDraft.status,
          content_md: documentDraft.content_md,
          expected_updated_at: editingDocument.updated_at,
        },
      );
      setEditingDocument(null);
      await refresh(effectiveAgentId, next);
      notify.success('Saved and rebuilt the knowledge index');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save document');
    } finally {
      setContentSaving(false);
    }
  }

  async function openBucketEditor(row: KnowledgeBucketRead) {
    setEditingBucket(row);
    setBucketDraft({ title: row.title, summary: row.summary });
    try {
      const chunks = await api.get<KnowledgeChunkRead[]>(
        `/api/enterprise/knowledge/buckets/${row.id}/chunks?tenant_id=${TENANT_ID}${effectiveAgentId ? `&agent_id=${encodeURIComponent(effectiveAgentId)}` : ''}`,
      );
      setBucketChunks(chunks);
      setChunkDrafts(
        Object.fromEntries(chunks.map((chunk) => [chunk.id, { content: chunk.content, summary: chunk.summary || '' }])),
      );
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load citation sources');
    }
  }

  async function saveBucketAndChunks() {
    if (!editingBucket) return;
    setContentSaving(true);
    try {
      await api.put<KnowledgeBucketRead>(`/api/enterprise/knowledge/buckets/${editingBucket.id}`, {
        tenant_id: TENANT_ID,
        title: bucketDraft.title,
        summary: bucketDraft.summary,
      });
      for (const chunk of bucketChunks) {
        await api.put<KnowledgeChunkRead>(`/api/enterprise/knowledge/chunks/${chunk.id}`, {
          tenant_id: TENANT_ID,
          content: chunkDrafts[chunk.id]?.content ?? chunk.content,
          summary: chunkDrafts[chunk.id]?.summary ?? chunk.summary,
        });
      }
      notify.success('Knowledge Content Saved');
      setEditingBucket(null);
      if (selectedDocument) await loadBuckets(selectedDocument, false);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save knowledge content');
    } finally {
      setContentSaving(false);
    }
  }

  function renderKnowledgeBaseActions(item: KnowledgeBaseRead) {
    return (
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label="Knowledge Base Actions"
          className="grid size-7 place-items-center rounded-[8px] text-[#858b9c] transition-colors outline-none hover:bg-black/5 hover:text-[#18181a]"
          onClick={(event) => event.stopPropagation()}
        >
          <MoreOutlined />
        </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
          {canManageCurrentScope && (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => openEditKnowledgeBase(item)}>
              <EditOutlined />
              Details
            </DropdownMenuItem>
          )}
          <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void openKnowledgeBaseVersions(item)}>
            <HistoryOutlined />
            Version Management
          </DropdownMenuItem>
          <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void exportOkfBundle(item)}>
            <DownloadOutlined />
            Export Knowledge Base Backup
          </DropdownMenuItem>
          <DropdownMenuItem className={MENU_ITEM_CLASS} disabled={okfLoading} onSelect={() => void lintOkfBundle(item)}>
            <AuditOutlined />
            Knowledge Graph Check
          </DropdownMenuItem>
          {!isOverallAgent && (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void syncKnowledgeBaseFromOverall(item)}>
              Sync from Marketplace
            </DropdownMenuItem>
          )}
          {!isOverallAgent && (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void promoteKnowledgeBaseToOverall(item)}>
              Publish to Marketplace
            </DropdownMenuItem>
          )}
          {canManageCurrentScope && (
            <>
              {item.status === 'archived' ? (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void setKnowledgeBaseStatus(item, true)}>
                  <PlayCircleOutlined />
                  Bring online
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void setKnowledgeBaseStatus(item, false)}>
                  <PauseCircleOutlined />
                  Take offline
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator className="my-[2px] bg-[#eef0f4]" />
              <DropdownMenuItem variant="destructive" className={MENU_ITEM_DANGER_CLASS} onSelect={() => deleteKnowledgeBase(item)}>
                <DeleteOutlined />
                {isOverallAgent ? 'Delete' : 'Remove'}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    );
  }

  if (!agentScopeLoaded) return <CapabilityScopeLoading />;

  return (
    <div className="min-h-full px-8 py-8 max-[900px]:px-4" aria-busy={loading}>
      <AppHeader onLogout={onLogout} userName={currentUser?.username} title={pageTitle} />

      <main className="knowledge-workspace mx-auto mt-6 w-full max-w-[1280px]">
        <div className="knowledge-workspace-toolbar">
          <label className="flex h-10 min-w-0 items-center gap-2.5 rounded-[10px] border border-[#dce7e3] bg-white px-3 focus-within:border-[#529789]">
            <IconSearch className="size-4 shrink-0 text-[#5b756d]" />
            <input
              autoComplete="off"
              data-1p-ignore="true"
              data-lpignore="true"
              data-bwignore="true"
              value={documentSearch}
              placeholder="Search knowledge bases"
              aria-label="Search knowledge bases"
              onChange={(event) => setDocumentSearch(event.target.value)}
              className="h-full min-w-0 flex-1 bg-transparent text-sm text-[#172e2b] outline-none"
            />
            {documentSearch && (
              <button type="button" aria-label="Clear Search" onClick={() => setDocumentSearch('')} className="grid size-6 shrink-0 place-items-center rounded text-[#536761] hover:bg-[#edf5f1]">
                <IconClear className="size-4" />
              </button>
            )}
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <UIButton variant="outline" size="icon" onClick={() => void refresh()} disabled={loading} title="Refresh" aria-label="Refresh" className="size-10 border-[#dce7e3] text-[#4b635d]">
              <IconRefresh className={cn('size-4', loading && 'animate-spin')} />
            </UIButton>
            {canManageCurrentScope && (
              <DropdownMenu>
                <DropdownMenuTrigger data-guide-target="knowledge-create" className="flex h-10 items-center gap-2 rounded-[9px] bg-[#164a43] px-4 text-sm font-medium text-white transition-colors hover:bg-[#236258] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#164a43]">
                  <IconAdd className="size-4" />
                  Add
                  <IconChevronDown className="size-3" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
                  <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('blank')}>
                    <FileAddOutlined />New Knowledge Base
                  </DropdownMenuItem>
                  <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('okf')}>
                    <FileMarkdownOutlined />Import Knowledge Base Backup
                  </DropdownMenuItem>
                  {!isOverallAgent && (
                    <>
                      <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('plaza')}>
                        <Copy />Copy from Marketplace
                      </DropdownMenuItem>
                      <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('employee')}>
                        <TeamOutlined />Copy from Digital Employee
                      </DropdownMenuItem>
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </div>

        {Object.keys(panelErrors).length > 0 && (
          <div role="alert" className="mb-4 rounded-xl border border-[#ead9c4] bg-[#fff8ef] p-3 text-sm text-[#80421e]">
            {Object.entries(panelErrors).map(([key, message]) => <p key={key}>{key === 'bases' ? 'Knowledge Base' : 'Document'}: {message}</p>)}
          </div>
        )}
        <div className="knowledge-workspace-grid">
          <section className="knowledge-workspace-panel" aria-labelledby="knowledge-library-heading">
            <header className="border-b border-[#e5eeea] bg-[#f5f9f7] px-4 py-4">
              <h2 id="knowledge-library-heading" className="text-[15px] font-semibold text-[#172e2b]">{listLabel}</h2>
              <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[#536761]" aria-label="Knowledge Base Statistics">
                <span>{panelState.bases === 'ready' ? formatCount(stats.total, 'knowledge base') : '— knowledge bases'}</span>
                <span>{panelState.documents === 'ready' ? formatCount(stats.documents, 'document') : '— documents'}</span>
              </div>
            </header>
            {pagination.pagedItems.length > 0 ? (
              <ul className="m-0 list-none divide-y divide-[#e8eeec] p-0">
                {pagination.pagedItems.map((item) => {
                  const selected = selectedKnowledgeBase?.id === item.id;
                  return (
                    <li key={item.id} className={cn('flex min-w-0 items-center gap-1 px-2', selected && 'bg-[#edf6f2]')}>
                      <button
                        type="button"
                        aria-pressed={selected}
                        onClick={() => selectKnowledgeBase(item.id)}
                        className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2 py-3.5 text-left hover:bg-[#f3f8f6] focus-visible:outline-2 focus-visible:outline-[#286055]"
                      >
                        <span className={cn('grid size-9 shrink-0 place-items-center rounded-[9px]', selected ? 'bg-[#164a43] text-white' : 'bg-[#edf5f1] text-[#37685d]')} aria-hidden="true">
                          <BookOpen size={17} />
                        </span>
                        <span className="min-w-0">
                          <strong className="block truncate text-sm font-semibold text-[#172e2b]" title={item.name}>{item.name}</strong>
                          <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-[#536761]">
                            {statusTag(item.status)}
                            <span>{formatCount(item.document_count ?? 0, 'document')}</span>
                          </span>
                        </span>
                      </button>
                      <span className="shrink-0">{renderKnowledgeBaseActions(item)}</span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="m-0 px-4 py-8 text-center text-sm text-[#536761]">
                {documentSearch && panelState.bases === 'ready' ? 'No matching knowledge bases' : listEmptyText}
              </p>
            )}
            {pagination.pageCount > 1 && (
              <div className="border-t border-[#e5eeea] py-2">
                <Paginator page={pagination.page} pageCount={pagination.pageCount} onChange={pagination.setPage} />
              </div>
            )}
          </section>

          <section className="knowledge-workspace-panel" aria-label="Knowledge Base Details">
            <header className="border-b border-[#e5eeea] bg-[#f5f9f7] px-5 py-4 max-sm:px-4">
              <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
                <h2 className="min-w-0 break-words text-lg font-semibold leading-tight text-[#172e2b]">
                  {selectedKnowledgeBase?.name || 'Knowledge Base Details'}
                </h2>
                {selectedKnowledgeBase && <CapabilityScopeBadge value={selectedKnowledgeBase.capability_scope} />}
              </div>
              {selectedKnowledgeBase?.description && (
                <p className="mt-1.5 text-xs leading-relaxed text-[#536761]">
                  {selectedKnowledgeBase.description}
                </p>
              )}
              {selectedKnowledgeBase && (selectedBaseCreator || selectedKnowledgeBase.version) && (
                <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-[#536761]">
                  {selectedBaseCreator && <span>Creator {selectedBaseCreator}</span>}
                  {selectedKnowledgeBase.version && (
                    <span title={selectedKnowledgeBase.version}>
                      Version {selectedKnowledgeBase.version.split('-branch.')[0]}
                    </span>
                  )}
                </div>
              )}
            </header>
            <Tabs defaultValue="contents" className="gap-0">
              <TabsList variant="line" aria-label="Knowledge Base Details" className="ml-4 mt-2 h-10 max-w-[calc(100%-2rem)]">
                <TabsTrigger value="contents" className="px-2.5 text-[#536761] data-active:text-[#164a43] after:bg-[#286055]">
                  <Network size={16} aria-hidden="true" />Documents and graph
                </TabsTrigger>
                <TabsTrigger value="search" className="px-2.5 text-[#536761] data-active:text-[#164a43] after:bg-[#286055]">
                  <Search size={16} aria-hidden="true" />Retrieval testing
                </TabsTrigger>
              </TabsList>
              <TabsContent value="contents" className="min-w-0 px-5 pt-5 pb-5 max-sm:px-3">
                {!selectedDocument ? (
                  <EmptyState description={selectedKnowledgeBase ? 'This knowledge base has no documents yet' : 'Select a knowledge base to view document cards, indexes, and the knowledge graph.'} />
                ) : (
                  <DirectoryIndexOverview
                    document={selectedDocument}
                    knowledgeBase={selectedKnowledgeBase}
                    buckets={buckets}
                    okfConcepts={okfConcepts}
                    canEdit={canManageCurrentScope}
                    onEditDocument={openEditDocument}
                    onEditBucket={openBucketEditor}
                    onViewConcept={openConceptViewer}
                    onEditConcept={openConceptEditor}
                  />
                )}
              </TabsContent>
              <TabsContent value="search" className="min-w-0 space-y-3 px-5 pt-5 pb-5 max-sm:px-3">
                <div className="flex flex-wrap items-center gap-2.5">
                  <label className={cn(SEARCH_COMBO_CLASS, 'min-w-[min(100%,240px)] flex-1 max-w-[560px]')}>
                    <input
                      autoComplete="off"
                      data-1p-ignore="true"
                      data-lpignore="true"
                      data-bwignore="true"
                      className={SEARCH_COMBO_INPUT_CLASS}
                      value={searchQuery}
                      onChange={(event) => setSearchQuery(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          void runKnowledgeSearch();
                        }
                      }}
                      placeholder="Ask a question about this knowledge base"
                    />
                    <button type="button" className={SEARCH_COMBO_BUTTON_CLASS} disabled={searchLoading} onClick={() => void runKnowledgeSearch()}>
                      {searchLoading ? 'Searching…' : 'Search'}
                    </button>
                  </label>
                  <ModelConfigDropdown
                    models={modelConfigs}
                    value={selectedSearchModelId}
                    onChange={(modelId) => {
                      setSelectedSearchModelId(modelId);
                      window.localStorage.setItem(`${KNOWLEDGE_SEARCH_MODEL_STORAGE_KEY}:${TENANT_ID}`, modelId);
                    }}
                    buttonClassName="h-[34px]"
                  />
                </div>
                <KnowledgeSearchDebug result={searchResult} loading={searchLoading} />
              </TabsContent>
            </Tabs>
          </section>
        </div>
      </main>

      <ResourceImportDialog
        open={importOpen}
        loading={importLoading}
        icon={<DatabaseOutlined />}
        title={importMode === 'plaza' ? 'Copy knowledge base from Marketplace' : 'Copy knowledge base from a digital employee'}
        sourcePlaceholder={importMode === 'plaza' ? 'Select Marketplace' : 'Select Source Employee'}
        sources={importMode === 'plaza'
          ? openGalleryImportSourceOptions(agents, 'Marketplace')
          : visibleEmployeeAgents(agents, currentUser, { activeOnly: true, excludeAgentId: agentId })
            .map((item) => ({ value: item.id, label: item.name }))}
        sourceId={importSourceAgentId}
        itemsLabel="Select Knowledge Base"
        items={importSourceKnowledgeBases.map((item) => ({
          id: item.id,
          label: (
            <>
              {item.name}
              <span className="text-[#858b9c]"> · {item.version || '1.0.0'}</span>
            </>
          ),
        }))}
        selectedIds={importSelectedKnowledgeBaseIds}
        emptyText="No knowledge bases are available to copy."
        note={importMode === 'plaza'
          ? 'Copy an available knowledge base from the Marketplace. Items that cannot be copied are hidden.'
          : 'Copy a knowledge base from another employee. Only knowledge bases you can copy are listed.'}
        submitText="Copy"
        onSourceChange={(value) => {
          setImportSourceAgentId(value);
          void loadImportSourceKnowledgeBases(value);
        }}
        onSelectedChange={setImportSelectedKnowledgeBaseIds}
        onClose={() => setImportOpen(false)}
        onSubmit={() => void submitImportKnowledgeBases()}
      />
      <KDialog open={okfImportOpen} title="Import Knowledge Base Backup" onClose={() => setOkfImportOpen(false)}>
        <FileDropzone
          accept=".zip,.md,.markdown"
          disabled={okfImporting}
          onFiles={(files) => files[0] && void importOkfFile(files[0])}
        >
          <FileMarkdownOutlined className="mb-[8px] text-[28px] text-[#1a71ff]" />
          <p className="m-0 text-[14px] font-medium text-foreground">Select or drop a knowledge base backup package (.zip).</p>
          <p className="mt-[4px] mb-0 text-[12px] text-[#858b9c]">Importing generates a knowledge graph, knowledge indexes, and citation sources.</p>
        </FileDropzone>
      </KDialog>
      <KDialog
        open={okfLintReportOpen}
        title={okfLintKnowledgeBase ? `Knowledge Graph Check: ${okfLintKnowledgeBase.name}` : 'Knowledge Graph Check'}
        width={820}
        onClose={() => setOkfLintReportOpen(false)}
        footer={<KDialogCancelButton onClick={() => setOkfLintReportOpen(false)}>Close</KDialogCancelButton>}
      >
        <div className="flex flex-col gap-[14px]">
          <p className="text-[13px] leading-[1.6] text-[#858b9c]">
            Inspect the current knowledge graph for broken links, isolated pages, and duplicate topics. Results are advisory and do not modify data.
          </p>
          {okfLintIssues.length === 0 ? (
            <EmptyState description="Knowledge Graph Check Passed" />
          ) : (
            <div className="grid gap-[10px] sm:grid-cols-2">
              {okfLintIssues.map((issue, index) => (
                <div
                  className="flex flex-col gap-[6px] rounded-[12px] border border-[#f4d58a] bg-[#fffaf0] p-[12px]"
                  key={`${issue.issue_type || 'issue'}-${issue.concept_id || index}`}
                >
                  <KTag color="gold">{issue.issue_type || 'warning'}</KTag>
                  <strong className="text-[13px] font-semibold wrap-break-word text-[#18181a]">
                    {issue.title || issue.concept_id || 'Knowledge Graph Check'}
                  </strong>
                  <span className="text-[12px] wrap-break-word text-[#858b9c]">
                    {issue.message || 'Pending'}
                  </span>
                  {issue.concept_id ? (
                    <small className="font-mono text-[12px] wrap-break-word text-[#858b9c]">
                      {issue.concept_id}
                    </small>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </div>
      </KDialog>
      <KDialog
        open={Boolean(viewingConcept)}
        title={viewingConcept ? <WikiViewerTitle concept={viewingConcept} /> : 'Knowledge Graph'}
        width="min(1040px, calc(100vw - 48px))"
        onClose={() => setViewingConcept(null)}
        footer={(
          <>
            <KDialogCancelButton onClick={() => setViewingConcept(null)}>Close</KDialogCancelButton>
            <KDialogPrimaryButton onClick={editViewingConcept}>
              <EditOutlined />
              Edit Knowledge Graph
            </KDialogPrimaryButton>
          </>
        )}
      >
        {viewingConcept && <WikiConceptViewer concept={viewingConcept} />}
      </KDialog>
      <KDialog
        open={Boolean(editingConcept)}
        title={
          editingConcept ? (
            <div className="flex min-w-0 flex-col gap-[4px]">
              <span className="text-[13px] font-semibold text-[#858b9c]">Edit Knowledge Graph</span>
              <strong className="line-clamp-2 text-[20px] font-semibold leading-[1.35] text-[#18181a]">
                {conceptEditorTitle || editingConcept.concept_id}
              </strong>
            </div>
          ) : (
            'Edit Knowledge Graph'
          )
        }
        width="min(1120px, calc(100vw - 48px))"
        onClose={() => setEditingConcept(null)}
        footer={(
          <>
            <KDialogCancelButton onClick={() => setEditingConcept(null)} />
            <KDialogPrimaryButton onClick={() => void saveConcept()}>Save</KDialogPrimaryButton>
          </>
        )}
      >
        {editingConcept && (
          <div className="grid min-w-0 grid-cols-1 gap-[16px] lg:grid-cols-[260px_minmax(0,1fr)]">
            <aside className="flex flex-col gap-[16px] rounded-[12px] border border-[#eceef1] bg-[#fafbfc] p-[16px]">
              <div className="inline-flex w-fit items-center gap-[8px] rounded-[10px] border border-[#1a71ff]/25 bg-[#1a71ff]/8 px-[11px] py-[8px] text-[13px] font-medium text-[#1a71ff]">
                <FileMarkdownOutlined />
                <span>{conceptTypeLabel(conceptEditorType)}</span>
              </div>
              <div className="grid grid-cols-[72px_minmax(0,1fr)] gap-x-[12px] gap-y-[10px]">
                <span className="text-[12px] font-semibold text-[#858b9c]">Page Path</span>
                <strong className="text-[13px] wrap-break-word text-[#18181a]">{editingConcept.concept_id}</strong>
                <span className="text-[12px] font-semibold text-[#858b9c]">Link</span>
                <strong className="text-[13px] text-[#18181a]">{editingConcept.links.length}</strong>
                <span className="text-[12px] font-semibold text-[#858b9c]">Citation</span>
                <strong className="text-[13px] text-[#18181a]">{editingConcept.citations.length}</strong>
                <span className="text-[12px] font-semibold text-[#858b9c]">Last Updated</span>
                <strong className="text-[13px] text-[#18181a]">{formatDateTime(editingConcept.updated_at)}</strong>
              </div>
              <div className="rounded-[12px] border border-[#eceef1] bg-white p-[12px] text-[13px] leading-[1.65] text-[#858b9c]">
                Knowledge graphs are stored as structured text, with title and summary synchronized into the content.
              </div>
            </aside>
            <section className="flex min-w-0 flex-col gap-[16px]">
              <div className="grid grid-cols-1 gap-[14px] sm:grid-cols-[minmax(0,1.4fr)_minmax(180px,0.6fr)]">
                <label className="flex flex-col gap-[8px]">
                  <span className="text-[13px] font-semibold text-[#464c5e]">Page Title</span>
                  <Input
                    value={conceptEditorTitle}
                    onChange={(event) =>
                      setConceptDraft((prev) => updateOkfFrontmatterValue(prev, 'title', event.target.value))
                    }
                    placeholder="Knowledge Graph Title"
                  />
                </label>
                <label className="flex flex-col gap-[8px]">
                  <span className="text-[13px] font-semibold text-[#464c5e]">Page Type</span>
                  <UISelect
                    value={conceptEditorType}
                    onValueChange={(value) => setConceptDraft((prev) => updateOkfFrontmatterValue(prev, 'type', value))}
                  >
                    <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {Array.from(CONCEPT_TYPE_LABELS.entries()).map(([value, label]) => (
                        <SelectItem key={value} value={value}>{label}</SelectItem>
                      ))}
                    </SelectContent>
                  </UISelect>
                </label>
                <label className="flex flex-col gap-[8px] sm:col-span-full">
                  <span className="text-[13px] font-semibold text-[#464c5e]">Page Summary</span>
                  <Textarea
                    value={conceptEditorDescription}
                    rows={3}
                    onChange={(event) =>
                      setConceptDraft((prev) => updateOkfFrontmatterValue(prev, 'description', event.target.value))
                    }
                    placeholder="Describe the knowledge captured by this graph"
                  />
                </label>
              </div>
              <label className="flex flex-col gap-[8px]">
                <span className="text-[13px] font-semibold text-[#464c5e]">Knowledge Graph Source</span>
                <Textarea
                  className="min-h-[420px] resize-y font-mono text-[13px] leading-[1.55]"
                  value={conceptDraft}
                  rows={18}
                  onChange={(event) => setConceptDraft(event.target.value)}
                  spellCheck={false}
                />
              </label>
            </section>
          </div>
        )}
      </KDialog>
      <KDialog
        open={Boolean(editingKnowledgeBase)}
        title="Knowledge Base Details"
        onClose={() => setEditingKnowledgeBase(null)}
        footer={(
          <>
            <KDialogCancelButton onClick={() => setEditingKnowledgeBase(null)} />
            <KDialogPrimaryButton onClick={() => void saveKnowledgeBase()}>Save</KDialogPrimaryButton>
          </>
        )}
      >
        <div className="flex w-full flex-col gap-[12px]">
          <Input
            value={knowledgeBaseDraft.name}
            onChange={(event) => setKnowledgeBaseDraft((prev) => ({ ...prev, name: event.target.value }))}
            placeholder="Knowledge Base Name"
          />
          <Textarea
            rows={4}
            value={knowledgeBaseDraft.description}
            onChange={(event) => setKnowledgeBaseDraft((prev) => ({ ...prev, description: event.target.value }))}
            placeholder="Knowledge Base Description"
          />
          <UISelect
            value={knowledgeBaseDraft.status}
            onValueChange={(value) => setKnowledgeBaseDraft((prev) => ({ ...prev, status: value }))}
          >
            <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="active">Online</SelectItem>
              <SelectItem value="archived">Offline</SelectItem>
            </SelectContent>
          </UISelect>
          <CapabilityScopeControl
            value={knowledgeBaseDraft.capability_scope}
            onChange={(value) => setKnowledgeBaseDraft((prev) => ({ ...prev, capability_scope: value }))}
            resourceType="knowledge_base"
          />
        </div>
      </KDialog>
      <KDialog
        open={Boolean(versionKnowledgeBase)}
        title={versionKnowledgeBase ? `Version Management: ${versionKnowledgeBase.name}` : 'Version Management'}
        width={840}
        onClose={() => setVersionKnowledgeBase(null)}
        footer={<KDialogCancelButton onClick={() => setVersionKnowledgeBase(null)}>Close</KDialogCancelButton>}
      >
        <DataTable
          aria-label="Version List"
          rowKey={(row) => row.id}
          data={knowledgeBaseVersions}
          emptyText="No version history"
          columns={[
            { key: 'version', title: 'Version', render: (row) => row.version },
            { key: 'name', title: 'Name', render: (row) => row.name },
            { key: 'status', title: 'Status', render: (row) => statusTag(String(row.status)) },
            { key: 'is_head', title: 'Head', render: (row) => (row.is_head ? <KTag color="green">Current</KTag> : null) },
            { key: 'updated_at', title: 'Last Updated', render: (row) => String(row.updated_at).slice(0, 10) },
            {
              key: 'actions',
              title: 'Actions',
              width: 96,
              render: (row) =>
                !isOverallAgent && !row.is_head ? (
                  <UIButton variant="outline" size="sm" onClick={() => void rollbackKnowledgeBaseVersion(row)}>
                    Roll Back
                  </UIButton>
                ) : null,
            },
          ] as DataTableColumn<KnowledgeBaseVersionRead>[]}
        />
      </KDialog>
      <KDialog
        open={Boolean(editingDocument)}
        title="Edit Document"
        width="min(1080px, calc(100vw - 48px))"
        onClose={() => setEditingDocument(null)}
        footer={(
          <>
            <KDialogCancelButton disabled={contentSaving} onClick={() => setEditingDocument(null)} />
            <KDialogPrimaryButton disabled={contentSaving} onClick={() => void saveDocument()}>
              {contentSaving ? 'Rebuilding index…' : 'Save and rebuild index'}
            </KDialogPrimaryButton>
          </>
        )}
      >
        <div className="flex w-full flex-col gap-[14px]">
          <div className="grid gap-[12px] md:grid-cols-[minmax(0,1fr)_220px]">
            <Input
              value={documentDraft.title}
              onChange={(event) => setDocumentDraft((prev) => ({ ...prev, title: event.target.value }))}
              placeholder="Document Title"
            />
            <UISelect
              value={documentDraft.status}
              onValueChange={(value) => setDocumentDraft((prev) => ({ ...prev, status: value }))}
            >
              <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="ready">Available</SelectItem>
                <SelectItem value="processing">Processing</SelectItem>
                <SelectItem value="failed">Failed</SelectItem>
                <SelectItem value="archived">Archived</SelectItem>
              </SelectContent>
            </UISelect>
          </div>
          <div className="flex items-center justify-between gap-[12px]">
            <div className="inline-flex rounded-[9px] bg-[#f3f5f8] p-[3px]" aria-label="Document editing mode">
              <button
                type="button"
                className={cn('rounded-[7px] px-[14px] py-[6px] text-[12px] text-[#697085]', documentEditorMode === 'edit' && 'bg-white font-medium text-[#17191f] shadow-sm')}
                onClick={() => setDocumentEditorMode('edit')}
              >
                Markdown editor
              </button>
              <button
                type="button"
                className={cn('rounded-[7px] px-[14px] py-[6px] text-[12px] text-[#697085]', documentEditorMode === 'preview' && 'bg-white font-medium text-[#17191f] shadow-sm')}
                onClick={() => setDocumentEditorMode('preview')}
              >
                Preview
              </button>
            </div>
            <span className="text-[12px] tabular-nums text-[#858b9c]">{documentDraft.content_md.length.toLocaleString('en-US')} {documentDraft.content_md.length === 1 ? 'character' : 'characters'}</span>
          </div>
          {documentEditorMode === 'edit' ? (
            <Textarea
              rows={22}
              value={documentDraft.content_md}
              onChange={(event) => setDocumentDraft((prev) => ({ ...prev, content_md: event.target.value }))}
              placeholder="Edit the knowledge content in Markdown"
              className="min-h-[460px] resize-y font-mono text-[13px] leading-6"
            />
          ) : (
            <div className="min-h-[460px] max-h-[62vh] overflow-auto rounded-[12px] border border-[#e6e9ef] bg-white p-[18px]">
              <MarkdownPreview markdown={documentDraft.content_md || 'No full text'} />
            </div>
          )}
          <p className="m-0 text-[12px] leading-5 text-[#858b9c]">
            Saving automatically rebuilds the directory index, citation sources, and knowledge graph. Changes made in an employee scope are written to a private version and do not affect the marketplace version.
          </p>
        </div>
      </KDialog>
      <KDialog
        open={Boolean(editingBucket)}
        title="Edit Internal Index and Citation Sources"
        width={920}
        onClose={() => setEditingBucket(null)}
        footer={(
          <>
            <KDialogCancelButton disabled={contentSaving} onClick={() => setEditingBucket(null)} />
            <KDialogPrimaryButton disabled={contentSaving} onClick={() => void saveBucketAndChunks()}>Save</KDialogPrimaryButton>
          </>
        )}
      >
        <div className="flex w-full flex-col gap-[14px]">
          <Input
            value={bucketDraft.title}
            onChange={(event) => setBucketDraft((prev) => ({ ...prev, title: event.target.value }))}
            placeholder="Internal Index Title"
          />
          <Textarea
            rows={4}
            value={bucketDraft.summary}
            onChange={(event) => setBucketDraft((prev) => ({ ...prev, summary: event.target.value }))}
            placeholder="Internal Index Summary"
          />
          <div className="flex flex-col gap-[12px]">
            {bucketChunks.map((chunk) => (
              <div
                className="flex flex-col gap-[10px] rounded-[12px] border border-[#eceef1] bg-[#fafbfc] p-[12px]"
                key={chunk.id}
              >
                <div className="flex items-center justify-between gap-[10px]">
                  <strong className="text-[13px] font-semibold text-[#18181a]">Citation source {chunk.chunk_index + 1}</strong>
                  <KTag>{chunk.source_ref || 'chunk'}</KTag>
                </div>
                <Textarea
                  rows={2}
                  value={chunkDrafts[chunk.id]?.summary || ''}
                  onChange={(event) =>
                    setChunkDrafts((prev) => ({
                      ...prev,
                      [chunk.id]: { ...(prev[chunk.id] || { content: chunk.content, summary: '' }), summary: event.target.value },
                    }))
                  }
                  placeholder="Source summary"
                />
                <Textarea
                  rows={6}
                  value={chunkDrafts[chunk.id]?.content || ''}
                  onChange={(event) =>
                    setChunkDrafts((prev) => ({
                      ...prev,
                      [chunk.id]: { ...(prev[chunk.id] || { content: '', summary: chunk.summary || '' }), content: event.target.value },
                    }))
                  }
                  placeholder="Source text"
                />
              </div>
            ))}
          </div>
        </div>
      </KDialog>

      <ConfirmDialog
        open={Boolean(deleteKbTarget)}
        onOpenChange={(open) => !open && setDeleteKbTarget(null)}
        title={deleteKbTarget ? `${isOverallAgent ? 'Delete' : 'Remove'} Knowledge Base: ${deleteKbTarget.name}` : ''}
        description={!isOverallAgent
          ? 'This only hides the knowledge base for the current employee. The Marketplace and other employees keep it.'
          : 'The Marketplace will permanently delete this knowledge base, including documents, internal indexes, citations, and version history.'}
        confirmText={isOverallAgent ? 'Delete' : 'Remove'}
        onConfirm={() => void runDeleteKnowledgeBase()}
      />
    </div>
  );
}

export function KnowledgeAddPage({ currentUser }: KnowledgePageProps = {}) {
  const navigate = useNavigate();
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBaseRead[]>([]);
  const [capabilityScope, setCapabilityScope] = useState<CapabilityScope>('general');
  const [jobs, setJobs] = useState<Record<string, KnowledgeIngestJobRead>>({});
  const [agentId, setAgentId] = useState(readEmployeeScope);
  const [agentScopeLoaded, setAgentScopeLoaded] = useState(false);
  const [personalTwinIds, setPersonalTwinIds] = useState<string[]>([]);
  const [feishuUrl, setFeishuUrl] = useState('');
  const [importingFeishu, setImportingFeishu] = useState(false);
  const [checkedDiscoveryJobIds, setCheckedDiscoveryJobIds] = useState<string[]>([]);
  const [pendingDiscoveries, setPendingDiscoveries] = useState<KnowledgeDiscoveryRead[]>([]);
  const [discoveryModalOpen, setDiscoveryModalOpen] = useState(false);
  const [cancellingJobIds, setCancellingJobIds] = useState<string[]>([]);
  const sortedJobs = useMemo(
    () => Object.values(jobs).sort((left, right) => {
      const diff = knowledgeJobSortTime(right) - knowledgeJobSortTime(left);
      return diff || right.id.localeCompare(left.id);
    }),
    [jobs],
  );
  const activeJobs = useMemo(
    () => sortedJobs.filter((job) => ['queued', 'running', 'cancel_requested'].includes(job.status)),
    [sortedJobs],
  );
  const visibleKnowledgeBases = useMemo(
    () => knowledgeBases.filter((item) => !isEmptyDefaultKnowledgeBase(item)),
    [knowledgeBases],
  );

  useEffect(() => {
    let active = true;
    loadEmployeeDirectory()
      .then((agentRows) => {
        if (!active) return;
        setPersonalTwinIds(agentRows
          .filter((agent) => agent.metadata?.personal_twin === true)
          .map((agent) => agent.id));
        const resolvedAgentId = resolveKnowledgeAgentScope(agentRows, currentUser, agentId);
        if (resolvedAgentId !== agentId) {
          if (resolvedAgentId) {
            persistSharedAgentScope(resolvedAgentId, currentUser?.id);
          } else {
            clearSharedAgentScope(currentUser?.id);
          }
          setAgentId(resolvedAgentId);
          emitAgentScopeChange(resolvedAgentId);
        }
        setAgentScopeLoaded(true);
      })
      .catch(() => {
        if (active) setAgentScopeLoaded(true);
      });
    return () => {
      active = false;
    };
  }, [currentUser?.id]);

  useEffect(() => {
    if (!agentScopeLoaded) return;
    void refreshKnowledgeBases();
    void loadRecentJobs();
  }, [agentId, agentScopeLoaded]);

  useEffect(() => {
    const onScopeChange = (event: Event) => {
      const next = (event as CustomEvent<{ agentId?: string }>).detail?.agentId || '';
      setAgentId(next && !isTeamScope(next) ? next : readEmployeeScope());
    };
    window.addEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
    return () => window.removeEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
  }, []);

  useEffect(() => {
    if (activeJobs.length === 0) return;
    const timer = window.setInterval(() => {
      activeJobs.forEach((job) => {
        void api
          .get<KnowledgeIngestJobRead>(
            `/api/enterprise/knowledge/jobs/${job.id}?tenant_id=${TENANT_ID}${agentId ? `&agent_id=${encodeURIComponent(agentId)}` : ''}`,
          )
          .then((next) => {
            setJobs((prev) => ({ ...prev, [next.id]: next }));
            if (TERMINAL_KNOWLEDGE_JOB_STATUSES.has(next.status)) {
              setCancellingJobIds((current) => current.filter((id) => id !== next.id));
              void refreshKnowledgeBases();
              void loadRecentJobs();
            }
          })
          .catch(() => undefined);
      });
    }, 1400);
    return () => window.clearInterval(timer);
  }, [activeJobs]);

  useEffect(() => {
    sortedJobs
      .filter((job) => job.status === 'succeeded' && !checkedDiscoveryJobIds.includes(job.id))
      .forEach((job) => {
        void loadDiscoveriesForJob(job);
      });
  }, [sortedJobs, checkedDiscoveryJobIds, agentId]);

  async function refreshKnowledgeBases() {
    if (!isEnterpriseAdmin(currentUser) && !agentId) {
      setKnowledgeBases([]);
      return;
    }
    try {
      const suffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
      const rows = await api.get<KnowledgeBaseRead[]>(`/api/enterprise/knowledge-bases?tenant_id=${TENANT_ID}${suffix}`);
      setKnowledgeBases(rows);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load knowledge base');
    }
  }

  async function loadRecentJobs() {
    if (!isEnterpriseAdmin(currentUser) && !agentId) {
      setJobs({});
      return;
    }
    try {
      const suffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
      const rows = await api.get<KnowledgeIngestJobRead[]>(
        `/api/enterprise/knowledge/jobs?tenant_id=${TENANT_ID}${suffix}&limit=8`,
      );
      setJobs(Object.fromEntries(rows.map((job) => [job.id, job])));
    } catch {
      setJobs({});
    }
  }

  async function uploadFile(file: File) {
    if (!isEnterpriseAdmin(currentUser) && !agentId) {
      notify.warning('Select a digital employee first.');
      return;
    }
    try {
      const contentBase64 = await fileToBase64(file);
      const suffix = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : '';
      const job = await api.post<KnowledgeIngestJobRead>(`/api/enterprise/knowledge/documents${suffix}`, {
        tenant_id: TENANT_ID,
        filename: file.name,
        title: file.name.replace(/\.[^.]+$/, ''),
        content_base64: contentBase64,
        capability_scope: capabilityScope,
      });
      setJobs((prev) => ({ ...prev, [job.id]: job }));
      await refreshKnowledgeBases();
      notify.success('Knowledge base created. Document processing has started.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Upload Failed');
    }
  }

  async function importFeishu() {
    if (!feishuUrl.trim() || importingFeishu || !personalTwinIds.includes(agentId)) return;
    const toastOptions = { id: 'personal-twin-feishu-import' };
    setImportingFeishu(true);
    try {
      const job = await api.post<KnowledgeIngestJobRead>(
        `/api/enterprise/knowledge/documents/feishu?agent_id=${encodeURIComponent(agentId)}`,
        { tenant_id: TENANT_ID, url: feishuUrl.trim(), capability_scope: capabilityScope },
      );
      setJobs((prev) => ({ ...prev, [job.id]: job }));
      setFeishuUrl('');
      void refreshKnowledgeBases();
      notify.success('Feishu document import started', toastOptions);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to import the Feishu document', toastOptions);
    } finally {
      setImportingFeishu(false);
    }
  }

  async function cancelJob(job: KnowledgeIngestJobRead) {
    if (!['queued', 'running', 'cancel_requested'].includes(job.status)) return;
    setCancellingJobIds((current) => (current.includes(job.id) ? current : [...current, job.id]));
    try {
      const next = await api.post<KnowledgeIngestJobRead>(
        `/api/enterprise/knowledge/jobs/${job.id}/cancel?tenant_id=${TENANT_ID}`,
      );
      setJobs((prev) => ({ ...prev, [next.id]: next }));
      notify.success(next.status === 'cancelled' ? 'Cancelled Ingestion Task' : 'Send Cancel Request');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Cancel Ingestion Task');
    } finally {
      setCancellingJobIds((current) => current.filter((id) => id !== job.id));
    }
  }

  async function loadDiscoveriesForJob(job: KnowledgeIngestJobRead) {
    setCheckedDiscoveryJobIds((prev) => (prev.includes(job.id) ? prev : [...prev, job.id]));
    try {
      const suffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
      const rows = await api.get<KnowledgeDiscoveryRead[]>(`/api/enterprise/knowledge/discoveries?tenant_id=${TENANT_ID}${suffix}`);
      const next = rows.filter(
        (item) =>
          item.status === 'pending' &&
          item.suggestion_type !== 'warning' &&
          item.knowledge_base_id === job.knowledge_base_id &&
          (!job.document_id || item.document_id === job.document_id),
      );
      if (next.length === 0) return;
      setPendingDiscoveries((current) => {
        const seen = new Set(current.map((item) => item.id));
        return [...current, ...next.filter((item) => !seen.has(item.id))];
      });
      setDiscoveryModalOpen(true);
    } catch (error) {
      notify.warning(error instanceof Error ? error.message : 'Failed to load knowledge discovery suggestions');
    }
  }

  async function confirmDiscovery(item: KnowledgeDiscoveryRead) {
    try {
      await api.post(`/api/enterprise/knowledge/discoveries/${item.id}/confirm?tenant_id=${TENANT_ID}`);
      notify.success('Confirmed Suggestion');
      setPendingDiscoveries((current) => current.filter((entry) => entry.id !== item.id));
      await refreshKnowledgeBases();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not confirm the suggestion.');
    }
  }

  async function rejectDiscovery(item: KnowledgeDiscoveryRead) {
    try {
      await api.post(`/api/enterprise/knowledge/discoveries/${item.id}/reject?tenant_id=${TENANT_ID}`);
      notify.success('Rejected Suggestion');
      setPendingDiscoveries((current) => current.filter((entry) => entry.id !== item.id));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Reject Failed');
    }
  }

  return (
    <div className="knowledge-page knowledge-add-page knowledge-floating-subpage">
      <div className="knowledge-floating-shell">
        <div className="knowledge-floating-head">
          <div>
            <span className="section-kicker">Knowledge Base / New</span>
            <h3 className="my-[4px] text-[20px] font-semibold text-foreground">New Knowledge Base</h3>
            <span className="text-[13px] text-[#858b9c]">After a business document is uploaded, the system builds the knowledge graph, then refreshes the table of contents, citations, and discovery suggestions.</span>
          </div>
            <UIButton variant="outline" onClick={() => navigate('/enterprise/knowledge')}>
              <RightOutlined />
              Back
            </UIButton>
        </div>

        <KCard className="knowledge-upload-card" bodyClassName="flex flex-col gap-[16px]">
          <div className="knowledge-upload-controls">
            <div>
              <strong className="block text-[14px] font-semibold text-foreground">Upload a Document to Create a Knowledge Base</strong>
              <span className="text-[13px] text-[#858b9c]">Each file creates an independent knowledge base. Return to the knowledge base to view document cards, indexes, and the knowledge graph.</span>
            </div>
            <UIButton variant="outline" onClick={() => navigate('/enterprise/knowledge')}>Manage knowledge bases</UIButton>
          </div>
        {visibleKnowledgeBases.length > 0 && (
          <div className="knowledge-base-target-strip">
            {visibleKnowledgeBases.map((item) => (
              <div
                key={item.id}
                className="knowledge-base-target"
              >
                <span>{item.name}</span>
                <small>{knowledgeBaseCounts(item)}</small>
                <CapabilityScopeBadge value={item.capability_scope} />
              </div>
            ))}
          </div>
        )}
        <CapabilityScopeControl
          value={capabilityScope}
          onChange={setCapabilityScope}
          resourceType="knowledge_base"
        />
        <FileDropzone
          multiple
          accept=".doc,.docx,.txt,.md,.markdown,.html,.htm,.pdf"
          onFiles={(files) => files.forEach((file) => void uploadFile(file))}
        >
          <div className="knowledge-upload-inner">
            <InboxOutlined />
            <div>
              <strong>Drag a document here or click to upload</strong>
              <span>Supports doc, docx, txt, md, html, and pdf. Legacy doc files must be converted to docx.</span>
            </div>
          </div>
        </FileDropzone>
        {agentScopeLoaded && personalTwinIds.includes(agentId) && (
          <form
            className="flex flex-col gap-2 border-t border-border pt-4"
            onSubmit={(event) => { event.preventDefault(); void importFeishu(); }}
          >
            <label className="text-sm font-semibold" htmlFor="personal-twin-feishu-url">
              Import Feishu Document
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                id="personal-twin-feishu-url"
                className="min-w-52 flex-1"
                type="url"
                maxLength={2048}
                value={feishuUrl}
                onChange={(event) => setFeishuUrl(event.target.value)}
              />
              <UIButton type="submit" disabled={importingFeishu || !feishuUrl.trim()}>
                {importingFeishu ? 'Reading Feishu Document' : 'Import'}
              </UIButton>
            </div>
            <span className="text-xs text-muted-foreground">
              Paste a Feishu Docs or Wiki link. StaffDeck reads it with the Feishu account you authorized.
            </span>
          </form>
        )}
        </KCard>

        <KCard title="Ingestion Task">
          {sortedJobs.length === 0 ? (
            <EmptyState description="After upload, this area shows ingestion progress for source material, the knowledge graph, and citations." />
          ) : (
            <div className="knowledge-jobs">
              {sortedJobs.map((job) => (
                <KnowledgeJobCard
                  job={job}
                  key={job.id}
                  cancelling={cancellingJobIds.includes(job.id)}
                  onCancel={cancelJob}
                />
              ))}
            </div>
          )}
        </KCard>
      </div>

      <KDialog
        open={discoveryModalOpen && pendingDiscoveries.length > 0}
        title="Discover Resources to Add"
        width={820}
        className="knowledge-discovery-modal"
        onClose={() => setDiscoveryModalOpen(false)}
      >
        <DiscoveryColumn
          title="Suggestions to review"
          description="The model suggested skills or tools based on your upload. Only confirmed suggestions will be saved."
          items={pendingDiscoveries}
          onConfirm={confirmDiscovery}
          onReject={rejectDiscovery}
        />
      </KDialog>
    </div>
  );
}

function KnowledgeJobCard({
  job,
  cancelling,
  onCancel,
}: {
  job: KnowledgeIngestJobRead;
  cancelling?: boolean;
  onCancel?: (job: KnowledgeIngestJobRead) => void;
}) {
  const steps = ingestSteps(job);
  const metadata = job.metadata || {};
  const stageLabel = stringFromMetadata(metadata.stage_label) || stageLabelFallback(job.stage);
  const stageDetail = stringFromMetadata(metadata.stage_detail);
  const cancellable = ['queued', 'running'].includes(job.status);
  return (
    <div className="knowledge-job">
      <div className="knowledge-job-head">
        <div>
          <strong className="text-[14px] font-semibold text-foreground">{job.filename}</strong>
          <span className="text-[13px] text-[#858b9c]"> · {stageLabel}</span>
        </div>
        <div className="flex shrink-0 items-center gap-[8px]">
          {statusTag(job.status)}
          {cancellable && onCancel && (
            <UIButton
              type="button"
              variant="outline"
              size="sm"
              className={OUTLINE_ACTION_BUTTON_SM_CLASS}
              disabled={cancelling}
              onClick={() => onCancel(job)}
            >
              <CloseOutlined />
              {cancelling ? 'Cancel' : 'Cancel'}
            </UIButton>
          )}
        </div>
      </div>
      <SmoothProgress job={job} />
      <div className="knowledge-stage-track">
        {steps.map((step) => (
          <div className={`knowledge-stage-step is-${step.status}`} key={step.key}>
            <span />
            <small>{step.label}</small>
          </div>
        ))}
      </div>
      {stageDetail && <span className="knowledge-job-detail text-[13px] text-[#858b9c]">{stageDetail}</span>}
      {job.error && <span className="text-[13px] text-[#d20b0b]">{job.error}</span>}
    </div>
  );
}

function knowledgeJobSortTime(job: KnowledgeIngestJobRead): number {
  const createdAt = Date.parse(job.created_at || '');
  if (Number.isFinite(createdAt)) return createdAt;
  const updatedAt = Date.parse(job.updated_at || '');
  return Number.isFinite(updatedAt) ? updatedAt : 0;
}

function SmoothProgress({ job }: { job: KnowledgeIngestJobRead }) {
  const target = Math.max(0, Math.min(100, Math.round((job.progress || 0) * 100)));
  const [displayProgress, setDisplayProgress] = useState(target);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setDisplayProgress((current) => {
        if (current === target) return current;
        const diff = target - current;
        const step = Math.max(1, Math.ceil(Math.abs(diff) / 14));
        return current + Math.sign(diff) * Math.min(Math.abs(diff), step);
      });
    }, 80);
    return () => window.clearInterval(timer);
  }, [target]);

  const failed = job.status === 'failed';
  const cancelled = job.status === 'cancelled';
  const cancelling = job.status === 'cancel_requested';
  const indicatorClassName = failed
    ? 'bg-[#d20b0b]'
    : cancelled
      ? 'bg-[#9aa3b2]'
      : cancelling
        ? 'bg-[#d29a0b]'
        : 'bg-gradient-to-r from-[#0f7f74] to-[#16a34a]';
  const valueClassName = failed ? 'text-[#d20b0b]' : 'text-[#858b9c]';
  return (
    <div className="flex items-center gap-[10px]">
      <Progress
        value={displayProgress}
        className="h-[8px] flex-1"
        indicatorClassName={indicatorClassName}
      />
      <span className={cn('text-[12px] tabular-nums', valueClassName)}>
        {displayProgress}%
      </span>
    </div>
  );
}

function ingestSteps(job: KnowledgeIngestJobRead): IngestStepView[] {
  const raw = (job.metadata || {}).ingest_steps;
  if (Array.isArray(raw)) {
    return raw.map((item, index) => {
      const record = item && typeof item === 'object' ? (item as Record<string, unknown>) : {};
      const status = record.status === 'running' || record.status === 'done' ? record.status : 'pending';
      return {
        key: String(record.key || `step_${index}`),
        label: String(record.label || DEFAULT_INGEST_STEPS[index]?.label || `Phase ${index + 1}`),
        progress: Number(record.progress || 0),
        status,
      };
    });
  }
  const currentProgress = job.progress || 0;
  if (job.status === 'cancelled' || job.stage === 'cancelled') {
    return DEFAULT_INGEST_STEPS.map((step) => ({
      ...step,
      status: step.progress < currentProgress ? 'done' : 'pending',
    }));
  }
  return DEFAULT_INGEST_STEPS.map((step) => ({
    ...step,
    status:
      job.stage === step.key
        ? 'running'
        : step.progress < currentProgress || job.stage === 'done'
        ? 'done'
        : 'pending',
  }));
}

function stageLabelFallback(stage: string): string {
  return DEFAULT_INGEST_STEPS.find((item) => item.key === stage)?.label || stage || 'Processing';
}

function stringFromMetadata(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function normalizeMarkdownForDisplay(markdown: string): string {
  return markdown
    .replace(/\r\n/g, '\n')
    .replace(/[ \t]+(#{1,6}\s+)/g, '\n\n$1')
    .trim();
}

function documentSourceMarkdown(document: KnowledgeDocumentRead, fallback: string): string {
  const metadata = document.metadata || {};
  const rawText = stringFromMetadata(metadata.raw_text) || stringFromMetadata(metadata.content);
  if (rawText.trim()) return rawText;
  const sectionTree = Array.isArray(metadata.section_tree) ? metadata.section_tree : [];
  const sourceBlocks = sectionTree
    .map((node) => {
      if (!isRecord(node)) return '';
      const content = stringFromMetadata(node.content).trim();
      if (content) return content;
      const title = stringFromMetadata(node.title).trim();
      const summary = stringFromMetadata(node.summary).trim();
      if (title && summary) return `## ${title}\n\n${summary}`;
      return title || summary;
    })
    .filter(Boolean);
  return sourceBlocks.length ? sourceBlocks.join('\n\n') : fallback;
}

type KnowledgeDetailView = 'document' | 'sections' | 'wiki' | 'evidence';
type KnowledgeContentView = 'sections' | 'wiki' | 'evidence';
const STRUCTURE_PREVIEW_LIMIT = 8;
const OKF_PREVIEW_LIMIT = 8;

type WikiIndexGroup = {
  key: string;
  title: string;
  description: string;
  concepts: KnowledgeConceptRead[];
};

type KnowledgeOverviewItem = {
  key: string;
  title: string;
  summary: string;
  concept?: KnowledgeConceptRead;
  indexGroup?: WikiIndexGroup;
  bucket?: KnowledgeBucketRead;
};

function DirectoryIndexOverview({
  document,
  knowledgeBase,
  buckets,
  okfConcepts,
  canEdit,
  onEditDocument,
  onEditBucket,
  onViewConcept,
  onEditConcept,
}: {
  document: KnowledgeDocumentRead;
  knowledgeBase: KnowledgeBaseRead | null;
  buckets: KnowledgeBucketRead[];
  okfConcepts: KnowledgeConceptRead[];
  canEdit: boolean;
  onEditDocument: (document: KnowledgeDocumentRead) => void;
  onEditBucket: (bucket: KnowledgeBucketRead) => void;
  onViewConcept: (concept: KnowledgeConceptRead) => void;
  onEditConcept: (concept: KnowledgeConceptRead) => void;
}) {
  const [detailView, setDetailView] = useState<KnowledgeDetailView | null>(null);
  const [detailFocusKey, setDetailFocusKey] = useState<string | null>(null);
  const [activeContentView, setActiveContentView] = useState<KnowledgeContentView>('evidence');
  const [wikiPresentation, setWikiPresentation] = useState<'graph' | 'cards'>('graph');
  const [wikiViewMode, setWikiViewMode] = useState<'graph' | 'cards'>('graph');
  const metadata = document.metadata || {};
  const documentCard = isRecord(metadata.document_card) ? metadata.document_card : {};
  const wikiStructureConcepts = useMemo(() => sortWikiConcepts(okfConcepts), [okfConcepts]);
  const wikiIndexGroups = useMemo(() => buildWikiIndexGroups(wikiStructureConcepts), [wikiStructureConcepts]);
  const previewWikiStructure = wikiIndexGroups.slice(0, STRUCTURE_PREVIEW_LIMIT);
  const previewConcepts = okfConcepts.slice(0, OKF_PREVIEW_LIMIT);
  const documentTitle = String(documentCard.title || document.title || knowledgeBase?.name || document.filename);
  const documentSummary = String(documentCard.summary || 'No document summary');
  const sourceMarkdown = useMemo(() => documentSourceMarkdown(document, documentSummary), [document, documentSummary]);
  const totalChunkCount = buckets.reduce((sum, bucket) => sum + (bucket.chunk_count || 0), 0) || document.chunk_count || 0;
  const evidenceBuckets = useMemo(
    () => buckets.filter((bucket) => bucket.chunk_count > 0 || bucketContentMarkdown(bucket).trim()),
    [buckets],
  );
  const previewEvidence = useMemo(
    () => previewEvidenceItems(buckets, totalChunkCount, OKF_PREVIEW_LIMIT),
    [buckets, totalChunkCount],
  );
  const openDetail = (view: KnowledgeDetailView, focusKey?: string) => {
    setDetailFocusKey(focusKey || null);
    setDetailView(view);
  };
  const openContentDetail = (view: KnowledgeContentView, focusKey?: string) => {
    if (view === 'sections') {
      openDetail('sections', focusKey);
      return;
    }
    openDetail(view, focusKey);
  };

  useEffect(() => {
    if (!detailView || !detailFocusKey) return;
    const timer = window.setTimeout(() => {
      const targets = Array.from(window.document.querySelectorAll<HTMLElement>('.knowledge-detail-modal .knowledge-detail-target'));
      const target = targets.find((item) => item.dataset.detailKey === detailFocusKey);
      if (!target) return;
      target.scrollIntoView({ block: 'start', behavior: 'auto' });
      target.classList.add('is-focused');
      window.setTimeout(() => target.classList.remove('is-focused'), 1500);
    }, 120);
    return () => window.clearTimeout(timer);
  }, [detailView, detailFocusKey]);

  const overviewContent: Record<
    KnowledgeContentView,
    {
      title: string;
      description: string;
      count: number;
      emptyText: string;
      items: KnowledgeOverviewItem[];
    }
  > = {
    sections: {
      title: 'Table of Contents',
      description: 'Browse topics by section, then open a section in the knowledge graph.',
      count: wikiIndexGroups.length,
      emptyText: 'No table of contents',
      items: previewWikiStructure.map((group) => ({
        key: group.key,
        title: group.title,
        summary: group.description,
        indexGroup: group,
      })),
    },
    wiki: {
      title: 'Knowledge Graph',
      description: 'Explore related concepts and follow links to their source documents.',
      count: okfConcepts.length,
      emptyText: 'No knowledge graph',
      items: previewConcepts.map((concept) => ({
        key: concept.id,
        title: concept.title || concept.concept_id,
        summary: `${conceptTypeLabel(concept.concept_type)} · ${concept.description || concept.concept_id}`,
        concept,
      })),
    },
    evidence: {
      title: 'Citation Sources',
      description: 'Review the original passages an employee can cite in an answer.',
      count: totalChunkCount,
      emptyText: 'No citation sources',
      items: previewEvidence,
    },
  };
  const activeContent = overviewContent[activeContentView];

  return (
    <div className="knowledge-pageindex">
      <div className="knowledge-pageindex-card">
        <div className="knowledge-document-card-body">
          {documentTitle !== knowledgeBase?.name && (
            <h5 className="my-[4px] text-[15px] font-semibold text-foreground">{documentTitle}</h5>
          )}
          <div className="knowledge-document-card-markdown is-preview">
            <MarkdownPreview markdown={documentSummary} />
          </div>
        </div>
        <div className="knowledge-pageindex-actions">
          <UIButton variant="outline" className={OUTLINE_ACTION_BUTTON_SM_CLASS} onClick={() => openDetail('document')}>
            <EditOutlined />
            Details
          </UIButton>
        </div>
        <div className="knowledge-document-meta">
          <button type="button" className="knowledge-stat-pill" onClick={() => openDetail('document')}>
            <span>Format</span>
            <strong>{document.file_type || 'unknown'}</strong>
          </button>
          <button
            type="button"
            className={`knowledge-stat-pill ${activeContentView === 'sections' ? 'is-active' : ''}`}
            aria-pressed={activeContentView === 'sections'}
            onClick={() => setActiveContentView('sections')}
          >
            <span>Table of Contents</span>
            <strong>{wikiIndexGroups.length}</strong>
          </button>
          <button
            type="button"
            className={`knowledge-stat-pill ${activeContentView === 'wiki' ? 'is-active' : ''}`}
            aria-pressed={activeContentView === 'wiki'}
            onClick={() => setActiveContentView('wiki')}
          >
            <span>Knowledge Graph</span>
            <strong>{okfConcepts.length}</strong>
          </button>
          <button
            type="button"
            className={`knowledge-stat-pill ${activeContentView === 'evidence' ? 'is-active' : ''}`}
            aria-pressed={activeContentView === 'evidence'}
            onClick={() => setActiveContentView('evidence')}
          >
            <span>Citation Sources</span>
            <strong>{totalChunkCount}</strong>
          </button>
        </div>
      </div>

      <div className={cn('knowledge-overview-panel', activeContentView === 'wiki' && wikiPresentation === 'graph' && 'is-graph')}>
        <div className="knowledge-overview-panel-head">
          <span>
            <strong>{activeContent.title}</strong>
            <small>{activeContent.description}</small>
          </span>
          <div className="knowledge-overview-panel-actions">
            {activeContentView === 'wiki' && (
              <div className="knowledge-graph-view-switch" aria-label="Knowledge graph presentation">
                <button
                  type="button"
                  className={wikiPresentation === 'graph' ? 'is-active' : ''}
                  aria-pressed={wikiPresentation === 'graph'}
                  onClick={() => setWikiPresentation('graph')}
                >
                  Graph
                </button>
                <button
                  type="button"
                  className={wikiPresentation === 'cards' ? 'is-active' : ''}
                  aria-pressed={wikiPresentation === 'cards'}
                  onClick={() => setWikiPresentation('cards')}
                >
                  Cards
                </button>
              </div>
            )}
            <KTag>{activeContent.count}</KTag>
            <button
              type="button"
              className="text-[13px] text-[#1a71ff] transition-colors hover:text-[#4a8dff]"
              onClick={() => openContentDetail(activeContentView)}
            >
              View All
            </button>
          </div>
        </div>
        {activeContentView === 'wiki' && wikiPresentation === 'graph' ? (
          <Suspense fallback={<div className="kgv-empty">Loading…</div>}>
            <KnowledgeGraphVisualization
              concepts={okfConcepts}
              knowledgeBaseKey={knowledgeBase?.id || document.knowledge_base_id}
              onViewConcept={onViewConcept}
            />
          </Suspense>
        ) : (
          <>
            {activeContentView === 'sections' && (
              <div className="knowledge-layer-explain" aria-label="Knowledge Hierarchy Description">
                <span>
                  <strong>Table of Contents</strong>
                  <small>A table of contents that expands knowledge by document, section, and topic.</small>
                </span>
                <span>
                  <strong>Knowledge Graph</strong>
                  <small>The lowest-level readable knowledge page, used to answer from page content with traceable citations.</small>
                </span>
              </div>
            )}
            <div className="knowledge-mini-list">
              {activeContent.items.length === 0 ? (
                <span className="knowledge-empty-note">{activeContent.emptyText}</span>
              ) : (
                activeContent.items.map((entry) => (
                  <button
                    type="button"
                    className="knowledge-mini-item"
                    key={`${activeContentView}-${entry.key}`}
                    onClick={() => {
                      if (activeContentView === 'sections' && entry.indexGroup) {
                        openContentDetail('sections', entry.indexGroup.key);
                        return;
                      }
                      if ((activeContentView === 'sections' || activeContentView === 'wiki') && entry.concept) {
                        onViewConcept(entry.concept);
                        return;
                      }
                      if (activeContentView === 'evidence' && entry.bucket) {
                        openContentDetail('evidence', entry.bucket.id);
                        return;
                      }
                      openContentDetail(activeContentView, entry.key);
                    }}
                    title={
                      activeContentView === 'sections' && entry.indexGroup
                        ? 'View section in knowledge graph'
                        : (activeContentView === 'sections' || activeContentView === 'wiki') && entry.concept
                          ? 'View Knowledge Graph'
                          : activeContentView === 'evidence'
                            ? 'View Citation Sources'
                          : 'View Details'
                    }
                  >
                    <strong>{entry.title}</strong>
                    <small>{entry.summary}</small>
                  </button>
                ))
              )}
            </div>
          </>
        )}
      </div>

      <KDialog
        open={Boolean(detailView)}
        title={knowledgeDetailTitle(detailView)}
        width={detailView === 'sections' || detailView === 'wiki' ? 'min(1240px, calc(100vw - 56px))' : 920}
        className={`knowledge-detail-modal${detailView === 'sections' ? ' knowledge-detail-modal-sections' : ''}`}
        onClose={() => setDetailView(null)}
      >
        {detailView === 'document' && (
          <div className="knowledge-detail-stack">
            <div className="knowledge-detail-header">
              <div>
                <span className="text-[13px] text-[#858b9c]">Document Card</span>
                <h4 className="my-[4px] text-[16px] font-semibold text-foreground">{documentTitle}</h4>
              </div>
              {canEdit && (
                <UIButton variant="outline" className={OUTLINE_ACTION_BUTTON_SM_CLASS} onClick={() => onEditDocument(document)}>
                  <EditOutlined />
                  Edit
                </UIButton>
              )}
            </div>
            <section className="knowledge-document-md-panel">
              <div className="knowledge-document-md-panel-head">
                <strong>Document Card</strong>
                <KTag>{document.file_type || 'unknown'}</KTag>
              </div>
              <div className="knowledge-document-md-scroll is-summary">
                <MarkdownPreview markdown={documentSummary} />
              </div>
            </section>
            <section className="knowledge-document-md-panel">
              <div className="knowledge-document-md-panel-head">
                <strong>Source Material</strong>
                <KTag>{formatCount(Array.isArray(metadata.section_tree) ? metadata.section_tree.length : 0, 'section')}</KTag>
              </div>
              <div className="knowledge-document-md-scroll is-source">
                <MarkdownPreview markdown={sourceMarkdown || 'No source material'} />
              </div>
            </section>
            <div className="knowledge-evidence-stat is-inline">
              <strong>{document.file_type || 'unknown'}</strong>
              <span>File Format</span>
            </div>
            <div className="knowledge-document-meta">
              <button type="button" className="knowledge-stat-pill" onClick={() => openDetail('sections')}>
                <span>Table of Contents</span>
                <strong>{wikiIndexGroups.length}</strong>
              </button>
              <button type="button" className="knowledge-stat-pill" onClick={() => openDetail('wiki')}>
                <span>Knowledge Graph</span>
                <strong>{okfConcepts.length}</strong>
              </button>
              <button type="button" className="knowledge-stat-pill" onClick={() => openDetail('evidence')}>
                <span>Citation Sources</span>
                <strong>{totalChunkCount}</strong>
              </button>
            </div>
          </div>
        )}

        {detailView === 'sections' && (
          <div className="knowledge-wiki-map">
            {wikiIndexGroups.length === 0 ? (
              <EmptyState description="No table of contents directory" />
            ) : (
              wikiIndexGroups.map((group) => (
                <section
                  className="knowledge-wiki-map-card knowledge-index-group knowledge-detail-target"
                  key={group.key}
                  data-detail-key={group.key}
                >
                  <div className="knowledge-index-group-head">
                    <div>
                      <KTag color="green">Table of Contents</KTag>
                      <strong>{group.title}</strong>
                      <small>{group.description}</small>
                    </div>
                    <KTag>{formatCount(group.concepts.length, 'page')}</KTag>
                  </div>
                  <div className="knowledge-index-page-list">
                    {group.concepts.slice(0, 8).map((concept) => (
                      <button type="button" key={concept.id} onClick={() => onViewConcept(concept)}>
                        <span>{concept.title || concept.concept_id}</span>
                        <small>{conceptTypeLabel(concept.concept_type)} · {concept.description || concept.concept_id}</small>
                      </button>
                    ))}
                  </div>
                </section>
              ))
            )}
          </div>
        )}

        {detailView === 'evidence' && (
          <div className="knowledge-concept-list">
            {evidenceBuckets.length === 0 ? (
              <EmptyState description="No citation sources" />
            ) : (
              evidenceBuckets.map((bucket) => {
                const contentMarkdown = bucketContentMarkdown(bucket);
                return (
                  <section
                    className="knowledge-concept-card knowledge-detail-target"
                    key={bucket.id}
                    data-detail-key={bucket.id}
                  >
                    <div className="knowledge-concept-card-head">
                      <div>
                        <div className="flex flex-wrap items-center gap-[8px]">
                          <KTag color="green">Citation Sources</KTag>
                          {bucketStatusTag(bucket)}
                          <KTag>{formatCount(bucket.chunk_count, 'chunk')}</KTag>
                        </div>
                        <h5 className="mt-[6px] mb-0 text-[15px] font-semibold text-foreground">
                          {bucket.title || bucket.bucket_key || 'Citation Sources'}
                        </h5>
                      </div>
                      <UIButton
                        variant="outline"
                        size="sm"
                        onClick={() => onEditBucket(bucket)}
                      >
                        <EditOutlined />
                        Edit
                      </UIButton>
                    </div>
                    {bucket.summary ? (
                      <p className="my-[6px] text-[13px] leading-[1.65] text-[#858b9c]">{bucket.summary}</p>
                    ) : null}
                    <KnowledgeBucketLinks bucket={bucket} evidenceOnly />
                    <section className="mt-[12px] rounded-[14px] border border-[#eceef1] bg-white p-[14px]">
                      <MarkdownPreview markdown={contentMarkdown || 'No chunk text is available to display. Click Edit to load the full citation source.'} />
                    </section>
                  </section>
                );
              })
            )}
          </div>
        )}

        {detailView === 'wiki' && (
          <div className="knowledge-concept-list">
            {okfConcepts.length === 0 ? (
              <EmptyState description="No knowledge graph" />
            ) : (
              <>
                <div className="knowledge-graph-view-switch">
                  <button
                    type="button"
                    className={`knowledge-graph-view-btn${wikiViewMode === 'graph' ? ' is-active' : ''}`}
                    onClick={() => setWikiViewMode('graph')}
                  >
                    Graph View
                  </button>
                  <button
                    type="button"
                    className={`knowledge-graph-view-btn${wikiViewMode === 'cards' ? ' is-active' : ''}`}
                    onClick={() => setWikiViewMode('cards')}
                  >
                    Card View
                  </button>
                </div>
                {wikiViewMode === 'graph' ? (
                  <KnowledgeGraphCanvas concepts={okfConcepts} onSelectConcept={onViewConcept} />
                ) : (
                  okfConcepts.map((concept) => (
                    <div
                      className="knowledge-concept-card knowledge-detail-target"
                      key={concept.id}
                      data-detail-key={concept.id}
                      role="button"
                      tabIndex={0}
                      onClick={() => onViewConcept(concept)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' || event.key === ' ') {
                          event.preventDefault();
                          onViewConcept(concept);
                        }
                      }}
                    >
                      <div className="knowledge-concept-card-head">
                        <div>
                          <div className="flex flex-wrap items-center gap-[8px]">
                            <KTag color={conceptTypeColor(concept.concept_type)}>{conceptTypeLabel(concept.concept_type)}</KTag>
                            {statusTag(concept.status)}
                          </div>
                          <h5 className="mt-[6px] mb-0 text-[15px] font-semibold text-foreground">{concept.title || concept.concept_id}</h5>
                        </div>
                        <UIButton
                          variant="outline"
                          size="sm"
                          onClick={(event) => {
                            event.stopPropagation();
                            onEditConcept(concept);
                          }}
                        >
                          <EditOutlined />
                          Edit
                        </UIButton>
                      </div>
                      <p className="my-[6px] text-[13px] text-[#858b9c]">{concept.description || conceptSummary(concept)}</p>
                      <div className="flex flex-wrap items-center gap-[6px]">
                        <KTag>{concept.concept_id}</KTag>
                        <KTag>{formatCount(concept.links.length, 'link')}</KTag>
                        <KTag>{formatCount(concept.citations.length, 'citation')}</KTag>
                        {concept.document_id ? <KTag>Source Document {concept.document_id}</KTag> : null}
                      </div>
                    </div>
                  ))
                )}
              </>
            )}
          </div>
        )}

      </KDialog>
    </div>
  );
}

function WikiViewerTitle({ concept }: { concept: KnowledgeConceptRead }) {
  return (
    <div className="flex min-w-0 flex-col gap-[4px]">
      <span className="text-[13px] font-semibold text-[#1a71ff]">{conceptTypeLabel(concept.concept_type)}</span>
      <strong className="line-clamp-2 text-[20px] font-semibold leading-[1.35] text-[#18181a]">
        {concept.title || concept.concept_id}
      </strong>
      <small className="font-mono text-[12px] wrap-break-word text-[#858b9c]">{concept.concept_id}</small>
    </div>
  );
}

function WikiConceptViewer({ concept }: { concept: KnowledgeConceptRead }) {
  const body = stripOkfFrontmatter(concept.content_md || '');
  const tags = Array.isArray(concept.frontmatter?.tags) ? concept.frontmatter.tags : [];
  const citations = Array.isArray(concept.citations) ? concept.citations : [];
  const links = Array.isArray(concept.links) ? concept.links : [];
  const sourceRefs = Array.isArray(concept.source_refs) ? concept.source_refs : [];
  return (
    <div className="flex min-w-0 flex-col gap-[18px]">
      <section className="flex flex-col gap-[10px] rounded-[16px] border border-[#1a71ff]/18 bg-[#f5f8ff] p-[18px]">
        <div className="flex flex-wrap items-center gap-[8px]">
          <KTag color={conceptTypeColor(concept.concept_type)}>{conceptTypeLabel(concept.concept_type)}</KTag>
          {statusTag(concept.status)}
          {tags.slice(0, 5).map((tag) => (
            <KTag key={String(tag)}>{String(tag)}</KTag>
          ))}
        </div>
        <h3 className="text-[20px] font-semibold text-[#18181a]">{concept.title || concept.concept_id}</h3>
        <p className="text-[14px] leading-[1.65] text-[#18181a]">{concept.description || conceptSummary(concept)}</p>
      </section>

      <section className="grid min-w-0 gap-[10px] grid-cols-[repeat(auto-fit,minmax(160px,1fr))]" aria-label="Knowledge Graph Metadata">
        {[
          { label: 'Page Path', value: concept.concept_id },
          { label: 'Link', value: `${links.length}` },
          { label: 'Citation', value: `${citations.length}` },
          { label: 'Last Updated', value: formatDateTime(concept.updated_at) },
        ].map((item) => (
          <div
            key={item.label}
            className="flex min-w-0 flex-col gap-[6px] overflow-hidden rounded-[14px] border border-[#eceef1] bg-white px-[14px] py-[13px]"
          >
            <span className="text-[12px] font-semibold text-[#858b9c]">{item.label}</span>
            <strong className="wrap-break-word text-[14px] text-[#18181a]">{item.value}</strong>
          </div>
        ))}
      </section>

      <section className="rounded-[16px] border border-[#eceef1] bg-white p-[18px]">
        <MarkdownPreview markdown={body || 'No full text'} />
      </section>

      {(links.length > 0 || citations.length > 0 || sourceRefs.length > 0) && (
        <section className="grid min-w-0 grid-cols-1 gap-[10px] xl:grid-cols-3" aria-label="Links and citations">
          {links.length > 0 && (
            <div className="flex min-w-0 flex-col gap-[10px] overflow-hidden rounded-[14px] border border-[#eceef1] bg-white p-[14px]">
              <strong className="text-[13px] font-semibold text-[#18181a]">Related Page</strong>
              <div className="flex max-h-[220px] min-w-0 max-w-full flex-wrap gap-[6px] overflow-x-hidden overflow-y-auto pr-[2px]">
                {links.slice(0, 12).map((item, index) => (
                  <KnowledgeRelationChip key={`link-${index}`}>{recordLabel(item, ['target', 'concept_id', 'id'])}</KnowledgeRelationChip>
                ))}
              </div>
            </div>
          )}
          {citations.length > 0 && (
            <div className="flex min-w-0 flex-col gap-[10px] overflow-hidden rounded-[14px] border border-[#eceef1] bg-white p-[14px]">
              <strong className="text-[13px] font-semibold text-[#18181a]">Citation</strong>
              <div className="flex max-h-[220px] min-w-0 max-w-full flex-wrap gap-[6px] overflow-x-hidden overflow-y-auto pr-[2px]">
                {citations.slice(0, 12).map((item, index) => (
                  <KnowledgeRelationChip key={`citation-${index}`}>{recordLabel(item, ['label', 'source', 'uri', 'id'])}</KnowledgeRelationChip>
                ))}
              </div>
            </div>
          )}
          {sourceRefs.length > 0 && (
            <div className="flex min-w-0 flex-col gap-[10px] overflow-hidden rounded-[14px] border border-[#eceef1] bg-white p-[14px]">
              <strong className="text-[13px] font-semibold text-[#18181a]">Source</strong>
              <div className="flex max-h-[220px] min-w-0 max-w-full flex-wrap gap-[6px] overflow-x-hidden overflow-y-auto pr-[2px]">
                {sourceRefs.slice(0, 12).map((item, index) => (
                  <KnowledgeRelationChip key={`source-${index}`}>{recordLabel(item, ['document_id', 'section_id', 'source', 'id'])}</KnowledgeRelationChip>
                ))}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

function MarkdownPreview({ markdown }: { markdown: string }) {
  const normalized = normalizeMarkdownForDisplay(markdown);
  return (
    <div className="knowledge-markdown-preview">
      {renderMarkdownBlocks(normalized || 'No content')}
    </div>
  );
}

function stripOkfFrontmatter(markdown: string) {
  return markdown.replace(/^---\s*\n[\s\S]*?\n---\s*/, '').trim();
}

function recordLabel(item: unknown, keys: string[]) {
  if (!isRecord(item)) return String(item || 'unknown');
  for (const key of keys) {
    const value = item[key];
    if (value) return String(value);
  }
  return JSON.stringify(item);
}

function KnowledgeRelationChip({ children }: { children: ReactNode }) {
  return (
    <span className="inline-block min-w-0 max-w-full rounded-[6px] bg-[#f2f3f5] px-[8px] py-px text-[12px] font-medium leading-[18px] whitespace-normal wrap-anywhere text-[#5b6273]">
      {children}
    </span>
  );
}

function KnowledgeBucketLinks({ bucket, evidenceOnly = false }: { bucket: KnowledgeBucketRead; evidenceOnly?: boolean }) {
  const sourceSections = bucketSourceSections(bucket);
  const representativeChunks = bucketRepresentativeChunks(bucket);
  return (
    <div className="knowledge-bucket-link-grid">
      {!evidenceOnly && (
        <>
          <span className="text-[13px] text-[#858b9c]">Source sections</span>
          <div>
            {sourceSections.length === 0 ? (
              <KTag>No source path</KTag>
            ) : (
              sourceSections.map((section) => <KTag key={String(section)}>{String(section)}</KTag>)
            )}
          </div>
        </>
      )}
      <span className="text-[13px] text-[#858b9c]">{evidenceOnly ? 'Citation Sources' : 'Representative Citation'}</span>
      <div className="knowledge-evidence-token-list">
        {representativeChunks.length === 0 ? (
          bucket.chunk_count > 0 ? <KTag>{formatCount(bucket.chunk_count, 'citation source')}</KTag> : <KTag>No source preview available.</KTag>
        ) : (
          representativeChunks.map((chunkId) => <KTag key={String(chunkId)}>{String(chunkId)}</KTag>)
        )}
      </div>
    </div>
  );
}

function knowledgeDetailTitle(view: KnowledgeDetailView | null) {
  if (view === 'document') return 'Document Details';
  if (view === 'sections') return 'Table of Contents';
  if (view === 'wiki') return 'Knowledge Graph';
  if (view === 'evidence') return 'Citation Sources';
  return 'Knowledge Details';
}

function bucketSourceSections(bucket: KnowledgeBucketRead) {
  const bucketMeta = bucket.metadata || {};
  if (Array.isArray(bucketMeta.section_paths)) return bucketMeta.section_paths;
  if (Array.isArray(bucketMeta.section_ids)) return bucketMeta.section_ids;
  return [];
}

function bucketRepresentativeChunks(bucket: KnowledgeBucketRead) {
  const representativeChunks = Array.isArray(bucket.metadata?.representative_chunk_ids)
    ? bucket.metadata.representative_chunk_ids
    : [];
  return representativeChunks
    .map((chunkId) => String(chunkId || '').trim())
    .filter((chunkId) => chunkId.length > 0 && !/^k?chunk_[a-f0-9]{8,}$/i.test(chunkId))
    .slice(0, 12);
}

function bucketContentMarkdown(bucket: KnowledgeBucketRead): string {
  const metadata = bucket.metadata || {};
  const content = stringFromMetadata(metadata.content).trim();
  if (content) return content;
  const excerpt = stringFromMetadata(metadata.excerpt).trim();
  if (excerpt) return excerpt;
  return bucket.summary || '';
}

function previewRepresentativeChunkIds(buckets: KnowledgeBucketRead[]) {
  const ids: string[] = [];
  buckets.forEach((bucket) => {
    ids.push(...bucketRepresentativeChunks(bucket));
  });
  return Array.from(new Set(ids)).slice(0, 3);
}

function previewEvidenceItems(buckets: KnowledgeBucketRead[], chunkCount: number, limit: number) {
  const bucketItems = buckets
    .filter((bucket) => bucket.chunk_count > 0)
    .slice(0, limit)
    .map((bucket) => {
      const sourceSections = bucketSourceSections(bucket)
        .map((section) => String(section))
        .filter(Boolean)
        .slice(0, 2);
      const contentPreview = bucketContentMarkdown(bucket).replace(/\s+/g, ' ').trim().slice(0, 180);
      return {
        key: bucket.id,
        title: bucket.title || bucket.bucket_key || 'Citation Sources',
        summary: contentPreview || (sourceSections.length
          ? `${formatCount(bucket.chunk_count, 'citation source')} from ${sourceSections.join(' / ')}`
          : `${formatCount(bucket.chunk_count, 'citation source')} linked to this index.`),
        bucket,
      };
    });
  if (bucketItems.length > 0) return bucketItems;

  const representativeChunkIds = previewRepresentativeChunkIds(buckets);
  if (representativeChunkIds.length > 0) {
    return representativeChunkIds.map((chunkId) => ({
      key: chunkId,
      title: chunkId,
      summary: 'Representative citation source. Open Details to view the source mapping.',
    }));
  }

  if (chunkCount > 0) {
    return [
      {
        key: 'chunk-total',
        title: 'Citation Sources Indexed',
        summary: `${formatCount(chunkCount, 'citation source')} indexed. No source preview available.`,
      },
    ];
  }

  return [];
}

function KnowledgeSearchDebug({
  result,
  loading,
  compact = false,
}: {
  result: KnowledgeSearchResponse | null;
  loading: boolean;
  compact?: boolean;
}) {
  if (loading) {
    return <span className="text-[13px] text-[#858b9c]">Searching the table of contents and knowledge graph for sources…</span>;
  }
  if (!result) {
    return <EmptyState description="Enter a question to search this knowledge base." />;
  }
  const selectedConcepts = result.selected_concepts || [];
  const okfCitations = result.okf_citations || [];
  return (
    <div className={`knowledge-search-debug${compact ? ' is-compact' : ''}`}>
      <div className="knowledge-route-trace">
        {(result.route_trace || result.trace || []).map((item, index) => (
          <div className="knowledge-route-step" key={`${String(item.phase || 'phase')}-${index}`}>
            <span>{index + 1}</span>
            <div>
              <strong>{routePhaseLabel(String(item.phase || ''))}</strong>
              <small>{String(item.message || '')}</small>
            </div>
          </div>
        ))}
      </div>
      <Accordion type="multiple" className="flex flex-col gap-[6px]">
        <AccordionItem value="concepts">
          <AccordionTrigger>{`Matching concepts (${selectedConcepts.length})`}</AccordionTrigger>
          <AccordionContent>
            <pre className="knowledge-json">{JSON.stringify(selectedConcepts, null, 2)}</pre>
          </AccordionContent>
        </AccordionItem>
        <AccordionItem value="okf-citations">
          <AccordionTrigger>{`Knowledge graph citations (${okfCitations.length})`}</AccordionTrigger>
          <AccordionContent>
            <pre className="knowledge-json">{JSON.stringify(okfCitations, null, 2)}</pre>
          </AccordionContent>
        </AccordionItem>
        <AccordionItem value="documents">
          <AccordionTrigger>{`Documents (${result.selected_documents.length})`}</AccordionTrigger>
          <AccordionContent>
            <pre className="knowledge-json">{JSON.stringify(result.selected_documents, null, 2)}</pre>
          </AccordionContent>
        </AccordionItem>
        <AccordionItem value="sections">
          <AccordionTrigger>{`Source sections (${result.expanded_sections.length})`}</AccordionTrigger>
          <AccordionContent>
            <pre className="knowledge-json">{JSON.stringify(result.expanded_sections, null, 2)}</pre>
          </AccordionContent>
        </AccordionItem>
        <AccordionItem value="evidence">
          <AccordionTrigger>{`Citation sources (${result.evidence_pack.length})`}</AccordionTrigger>
          <AccordionContent>
            <div className="knowledge-evidence-list">
              {result.evidence_pack.map((item) => (
                <div className="knowledge-evidence-item" key={item.chunk_id}>
                  <strong className="text-[13px] font-semibold text-foreground">{item.section_path || item.source_path || item.chunk_id}</strong>
                  <p className="m-0 text-[13px] text-foreground">{item.excerpt}</p>
                  <span className="text-[13px] text-[#858b9c]">{item.confidence_reason}</span>
                </div>
              ))}
            </div>
          </AccordionContent>
        </AccordionItem>
      </Accordion>
    </div>
  );
}

function DiscoveryColumn({
  title,
  description,
  items,
  readonly = false,
  onConfirm,
  onReject,
}: {
  title: string;
  description: string;
  items: KnowledgeDiscoveryRead[];
  readonly?: boolean;
  onConfirm: (item: KnowledgeDiscoveryRead) => Promise<void>;
  onReject: (item: KnowledgeDiscoveryRead) => Promise<void>;
}) {
  return (
    <div className="knowledge-discovery-column">
      <div className="knowledge-section-heading">
        <div>
          <strong>{title}</strong>
          <span>{description}</span>
        </div>
        <KTag>{items.length}</KTag>
      </div>
      {items.length === 0 ? (
        <EmptyState description="No content" />
      ) : (
        <div className="knowledge-discovery-list flex flex-col gap-[12px]">
          {items.map((item) => (
            <div className={`knowledge-discovery ${item.suggestion_type}`} key={item.id}>
              <div className="knowledge-discovery-header">
                <div className="flex flex-wrap items-center gap-[8px]">
                  <strong className="text-[14px] font-semibold text-foreground">{item.title}</strong>
                  <KTag>{typeLabel(item.suggestion_type)}</KTag>
                  {statusTag(item.status)}
                </div>
                {!readonly && item.status === 'pending' && (
                  <div className="flex items-center gap-[8px]">
                    <UIButton variant="outline" size="icon" className="size-8 rounded-full" onClick={() => void onConfirm(item)}>
                      <CheckOutlined />
                    </UIButton>
                    <UIButton variant="outline" size="icon" className="size-8 rounded-full" onClick={() => void onReject(item)}>
                      <CloseOutlined />
                    </UIButton>
                  </div>
                )}
              </div>
              {item.reason && <p className="my-[6px] text-[13px] text-[#858b9c]">{item.reason}</p>}
              <Accordion type="single" collapsible>
                <AccordionItem value="payload" className="border-b-0">
                  <AccordionTrigger className="py-[6px]">View Details</AccordionTrigger>
                  <AccordionContent>
                    <pre className="knowledge-json">{JSON.stringify(item.payload, null, 2)}</pre>
                  </AccordionContent>
                </AccordionItem>
              </Accordion>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function routePhaseLabel(phase: string) {
  const map: Record<string, string> = {
    document_route: 'Select Knowledge Base Document',
    document_route_lexical: 'Select Knowledge Base Documents by Relevance',
    okf_concept_route: 'Select Knowledge Graph',
    okf_only: 'Matches in the knowledge graph only',
    bucket_route: 'Expand Internal Index',
    bucket_route_lexical: 'Select Internal Indexes by Relevance',
    section_expand: 'Read Source',
    read_chunks: 'Read Citation Sources',
    evidence_pack: 'Collect citation sources',
    no_documents: 'No Documents',
    no_buckets: 'No Internal Indexes',
  };
  return map[phase] || phase || 'Retrieval stage';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function statusTag(status: string) {
  const map: Record<string, { color: string; label: string }> = {
    active: { color: 'green', label: 'Online' },
    published: { color: 'green', label: 'Published' },
    archived: { color: 'default', label: 'Offline' },
    draft: { color: 'default', label: 'Draft' },
    succeeded: { color: 'green', label: 'Completed' },
    ready: { color: 'green', label: 'Ready' },
    confirmed: { color: 'green', label: 'Confirmed' },
    failed: { color: 'red', label: 'Failed' },
    pending: { color: 'gold', label: 'Pending' },
    running: { color: 'processing', label: 'Processing' },
    queued: { color: 'gold', label: 'Queued' },
    cancel_requested: { color: 'gold', label: 'Cancel' },
    cancelled: { color: 'default', label: 'Cancelled' },
  };
  const item = map[status] || { color: 'gold', label: status };
  return <KTag color={item.color}>{item.label}</KTag>;
}

function bucketStatusTag(bucket: KnowledgeBucketRead) {
  if (bucket.status === 'ready') return <KTag color="green">Ready</KTag>;
  return <KTag color="gold">Incomplete</KTag>;
}

const KTAG_TONE_CLASS: Record<string, string> = {
  green: 'bg-[#eafbf0] text-[#018434]',
  red: 'bg-[#fce7e7] text-[#d20b0b]',
  gold: 'bg-[#fff4e0] text-[#c47d09]',
  processing: 'bg-[#e6f0ff] text-[#1a71ff]',
  blue: 'bg-[#e6f0ff] text-[#1a71ff]',
  geekblue: 'bg-[#eceaffe6] text-[#3538cd]',
  cyan: 'bg-[#e0fbff] text-[#0891a5]',
  purple: 'bg-[#f2e9ff] text-[#7a35cd]',
  magenta: 'bg-[#ffe9f4] text-[#c41d7f]',
  default: 'bg-[#f2f3f5] text-[#5b6273]',
};

function KTag({ color = 'default', children }: { color?: string; children: ReactNode }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-[4px] rounded-[6px] px-[8px] py-px text-[12px] font-medium leading-[18px]',
        KTAG_TONE_CLASS[color] || KTAG_TONE_CLASS.default,
      )}
    >
      {children}
    </span>
  );
}

function KCard({
  className,
  bodyClassName,
  title,
  extra,
  children,
  ...rest
}: {
  className?: string;
  bodyClassName?: string;
  title?: ReactNode;
  extra?: ReactNode;
  children?: ReactNode;
} & Omit<HTMLAttributes<HTMLDivElement>, 'title'>) {
  return (
    <section
      className={cn(
        'overflow-hidden rounded-[14px] border border-[#eceef1] bg-white',
        className,
      )}
      {...rest}
    >
      {(title || extra) && (
        <div className="flex min-h-[54px] items-center justify-between gap-[12px] border-b border-[#eceef1] px-[20px] py-[10px]">
          <div className="min-w-0 text-[14px] font-medium text-[#18181a]">{title}</div>
          {extra ? <div className="shrink-0 text-[#858b9c]">{extra}</div> : null}
        </div>
      )}
      <div className={cn('p-[20px]', bodyClassName)}>{children}</div>
    </section>
  );
}

function KDialogCancelButton({
  children = 'Cancel',
  className,
  ...props
}: React.ComponentProps<typeof UIButton>) {
  return (
    <UIButton variant="outline" className={cn(DIALOG_CANCEL_BUTTON_CLASS, className)} {...props}>
      {children}
    </UIButton>
  );
}

function KDialogPrimaryButton({
  children,
  className,
  ...props
}: React.ComponentProps<typeof UIButton>) {
  return (
    <UIButton className={cn(DIALOG_PRIMARY_BUTTON_CLASS, className)} {...props}>
      {children}
    </UIButton>
  );
}

function KDialog({
  open,
  title,
  width,
  className,
  footer,
  onClose,
  children,
}: {
  open: boolean;
  title: ReactNode;
  width?: number | string;
  className?: string;
  footer?: ReactNode;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        style={width ? { maxWidth: typeof width === 'number' ? `${width}px` : width } : undefined}
        className={cn(
          'flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-0 overflow-hidden rounded-[16px] p-0 sm:max-w-[560px]',
          className,
        )}
      >
        <DialogTitle className="px-[24px] py-[16px] text-[16px] font-semibold text-foreground" asChild={typeof title !== 'string'}>
          {typeof title === 'string' ? title : <div>{title}</div>}
        </DialogTitle>
        <div className="min-h-0 flex-1 overflow-y-auto px-[24px] pb-[16px]">{children}</div>
        {footer ? <div className={DIALOG_FOOTER_CLASS}>{footer}</div> : null}
      </DialogContent>
    </Dialog>
  );
}

function EmptyState({ description }: { description: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-[6px] py-[36px] text-center text-[13px] text-[#858b9c]">
      {description}
    </div>
  );
}

function FileDropzone({
  accept,
  multiple = false,
  disabled = false,
  onFiles,
  children,
}: {
  accept?: string;
  multiple?: boolean;
  disabled?: boolean;
  onFiles: (files: File[]) => void;
  children: ReactNode;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const emit = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    onFiles(multiple ? files : files.slice(0, 1));
  };
  return (
    <div
      role="button"
      tabIndex={0}
      aria-disabled={disabled}
      className={cn(
        'flex cursor-pointer flex-col items-center justify-center rounded-[12px] border border-dashed border-border bg-(--surface-subtle) px-[16px] py-[28px] text-center transition-colors',
        dragActive && 'border-[#1a71ff] bg-[#1a71ff]/5',
        disabled && 'cursor-not-allowed opacity-60',
      )}
      onClick={() => !disabled && inputRef.current?.click()}
      onKeyDown={(event) => {
        if (disabled) return;
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          inputRef.current?.click();
        }
      }}
      onDragOver={(event) => {
        event.preventDefault();
        if (!disabled) setDragActive(true);
      }}
      onDragLeave={() => setDragActive(false)}
      onDrop={(event) => {
        event.preventDefault();
        setDragActive(false);
        if (!disabled) emit(event.dataTransfer.files);
      }}
    >
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        className="hidden"
        onChange={(event) => {
          emit(event.target.files);
          event.target.value = '';
        }}
      />
      {children}
    </div>
  );
}

function conceptPath(conceptId: string) {
  return conceptId
    .split('/')
    .filter(Boolean)
    .map((part) => encodeURIComponent(part))
    .join('/');
}

const CONCEPT_TYPE_LABELS = new Map<string, string>([
  ['Source Document', 'Source Material'],
  ['Source Section', 'Knowledge Page'],
  ['Topic', 'Topic'],
  ['Playbook', 'Flow Knowledge'],
  ['Business Rule', 'Business Rules'],
  ['Query Analysis', 'Query Analysis'],
]);

function conceptTypeLabel(type: string) {
  return CONCEPT_TYPE_LABELS.get(type) || type || 'Concept';
}

function conceptTypeColor(type: string) {
  const map: Record<string, string> = {
    'Source Document': 'blue',
    'Source Section': 'cyan',
    Topic: 'green',
    Playbook: 'purple',
    'Business Rule': 'gold',
    'Query Analysis': 'magenta',
  };
  return map[type] || 'default';
}

function sortWikiConcepts(concepts: KnowledgeConceptRead[]) {
  const rank: Record<string, number> = {
    'Source Document': 0,
    'Source Section': 1,
    Topic: 2,
    Playbook: 3,
    'Business Rule': 4,
    'Query Analysis': 5,
  };
  return [...concepts].sort((left, right) => {
    const leftRank = rank[left.concept_type] ?? 99;
    const rightRank = rank[right.concept_type] ?? 99;
    if (leftRank !== rightRank) return leftRank - rightRank;
    return (left.title || left.concept_id).localeCompare(right.title || right.concept_id, 'en-US');
  });
}

function buildWikiIndexGroups(concepts: KnowledgeConceptRead[]): WikiIndexGroup[] {
  const groupMap = new Map<string, WikiIndexGroup>();
  concepts.forEach((concept) => {
    const key = wikiIndexGroupKey(concept);
    const existing = groupMap.get(key);
    if (existing) {
      existing.concepts.push(concept);
      existing.description = wikiIndexGroupDescription(existing.concepts);
      return;
    }
    groupMap.set(key, {
      key,
      title: wikiIndexGroupTitle(concept),
      description: wikiIndexGroupDescription([concept]),
      concepts: [concept],
    });
  });
  return Array.from(groupMap.values()).map((group) => ({
    ...group,
    concepts: sortWikiConcepts(group.concepts),
  }));
}

function wikiIndexGroupKey(concept: KnowledgeConceptRead) {
  const sourceDocument = stringFromMetadata(concept.frontmatter?.source_document);
  if (sourceDocument) return `source:${sourceDocument}`;
  const firstSource = concept.source_refs.find((item) => isRecord(item) && (item.source_document || item.document_id));
  if (isRecord(firstSource)) {
    const label = String(firstSource.source_document || firstSource.document_id || '').trim();
    if (label) return `source:${label}`;
  }
  return `type:${concept.concept_type || 'Knowledge Graph'}`;
}

function wikiIndexGroupTitle(concept: KnowledgeConceptRead) {
  const sourceDocument = stringFromMetadata(concept.frontmatter?.source_document);
  if (sourceDocument) return sourceDocument.replace(/^sources\//, '');
  const firstSource = concept.source_refs.find((item) => isRecord(item) && (item.source_document || item.document_id));
  if (isRecord(firstSource)) {
    const label = String(firstSource.source_document || firstSource.document_id || '').trim();
    if (label) return label.replace(/^sources\//, '');
  }
  return conceptTypeLabel(concept.concept_type);
}

function wikiIndexGroupDescription(concepts: KnowledgeConceptRead[]) {
  const types = Array.from(new Set(concepts.map((concept) => conceptTypeLabel(concept.concept_type)).filter(Boolean))).slice(0, 4);
  const samples = concepts
    .map((concept) => concept.title || concept.concept_id)
    .filter(Boolean)
    .slice(0, 3);
  const typeText = types.length ? types.join(', ') : 'Knowledge Graph';
  const sampleText = samples.length ? ` · Examples: ${samples.join(' / ')}` : '';
  return `${formatCount(concepts.length, 'concept')} · ${typeText}${sampleText}`;
}

function conceptSummary(concept: KnowledgeConceptRead) {
  const body = concept.content_md.replace(/^---[\s\S]*?---\s*/m, '').replace(/[#>*_\-[\]()`]/g, ' ').trim();
  return body.length > 160 ? `${body.slice(0, 160)}...` : body || 'No summary';
}

function okfFrontmatterValue(markdown: string, key: string, fallback = '') {
  const frontmatter = markdown.match(/^---\n([\s\S]*?)\n---/);
  if (!frontmatter) return fallback;
  const line = frontmatter[1].split('\n').find((item) => item.trim().startsWith(`${key}:`));
  if (!line) return fallback;
  const raw = line.slice(line.indexOf(':') + 1).trim();
  if (!raw) return '';
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === 'string' ? parsed : String(parsed);
  } catch {
    return raw.replace(/^['"]|['"]$/g, '');
  }
}

function updateOkfFrontmatterValue(markdown: string, key: string, value: string) {
  const normalizedValue = JSON.stringify(value);
  const frontmatter = markdown.match(/^---\n([\s\S]*?)\n---/);
  if (!frontmatter) {
    return `---\n${key}: ${normalizedValue}\n---\n\n${markdown}`;
  }
  const lines = frontmatter[1].split('\n');
  const index = lines.findIndex((line) => line.trim().startsWith(`${key}:`));
  if (index >= 0) {
    lines[index] = `${key}: ${normalizedValue}`;
  } else {
    lines.push(`${key}: ${normalizedValue}`);
  }
  return markdown.replace(/^---\n[\s\S]*?\n---/, `---\n${lines.join('\n')}\n---`);
}

function formatDateTime(value: string) {
  if (!value) return 'Unknown Time';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('en-US', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function typeLabel(type: string) {
  if (type === 'skill') return 'Skills';
  if (type === 'tool') return 'Tools';
  return 'Tip';
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Failed to read file'));
    reader.onload = () => {
      const result = String(reader.result || '');
      resolve(result.includes(',') ? result.split(',').pop() || '' : result);
    };
    reader.readAsDataURL(file);
  });
}
