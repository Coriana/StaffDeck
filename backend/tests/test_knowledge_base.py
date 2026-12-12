from __future__ import annotations

import base64
from datetime import timedelta
from io import BytesIO

import pytest
from docx import Document
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.agents.branching import ensure_open_gallery_binding
from app.api.knowledge import (
    confirm_discovery as confirm_discovery_api,
    list_documents,
    search_knowledge,
    update_chunk,
    update_document,
)
from app.api.knowledge_bases import knowledge_base_read
from app.db.models import (
    AgentProfile,
    KnowledgeBase,
    KnowledgeBaseVersion,
    KnowledgeBucket,
    KnowledgeChunk,
    KnowledgeConcept,
    KnowledgeDiscoverySuggestion,
    KnowledgeDocument,
    KnowledgeIngestJob,
    ModelConfig,
    Skill,
    Tenant,
    Tool,
    User,
    utc_now,
)
from app.knowledge.schema import KnowledgeChunkUpdateRequest, KnowledgeDocumentUpdateRequest, KnowledgeSearchRequest, KnowledgeSearchResponse
from app.knowledge.okf import search_concepts
from app.knowledge.parser import extract_text
from app.knowledge.service import (
    IngestPayload,
    KnowledgeDiscoveryConflictError,
    KnowledgeDiscoveryValidationError,
    KnowledgeService,
    _build_evidence_pack,
    _build_section_nodes,
    _chunk_text_related_groups,
    _document_card_for_route,
    _expand_related_chunks,
    _route_candidates,
    _score_documents,
    _score_text,
    _select_diverse_chunk_hits,
    validate_discovered_skill,
)
from app.llm import LLMClient
from app.observability.spans import bind_span_sink
from app.skills.skill_schema import SkillCard


def test_skill_card_rejects_legacy_steps_and_accepts_graph() -> None:
    with pytest.raises(Exception):
        SkillCard(
            skill_id="skill_test",
            name="Testing skills",
            steps=[
                {
                    "step_id": "collect",
                    "name": "Collect Information",
                    "instruction": "Collection of user information",
                    "expected_user_info": ["name"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
        )

    card = SkillCard(
        skill_id="skill_test",
        name="Testing skills",
        nodes=[
            {
                "node_id": "collect",
                "type": "collect_info",
                "name": "Collect Information",
                "instruction": "Collection of user information",
                "expected_user_info": ["name"],
                "allowed_actions": ["ask_user", "continue_flow"],
            },
            {
                "node_id": "reply",
                "type": "response",
                "name": "Reply",
                "instruction": "Reply to User",
                "allowed_actions": ["answer_user"],
            },
        ],
        edges=[{"source_node_id": "collect", "next_node_id": "reply"}],
        start_node_id="collect",
        terminal_node_ids=["reply"],
    )

    assert card.start_node_id == "collect"
    assert card.terminal_node_ids == ["reply"]
    assert [node.node_id for node in card.nodes] == ["collect", "reply"]
    assert card.edges[0].source_node_id == "collect"
    assert card.edges[0].next_node_id == "reply"


def test_knowledge_ingest_creates_document_buckets_and_chunks_without_auto_discovery() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.commit()
        service = KnowledgeService(db)
        job = service.create_ingest_job(
            IngestPayload(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                filename="policy.md",
                content_base64=_b64("# Post-sale policy\nQuery order for user.\n\n# Distribution\nAssess distribution based on address."),
            )
        )

        service._run_ingest_job(job.id)  # noqa: SLF001 - exercise persistent job logic synchronously.

        job = db.get(type(job), job.id)
        assert job is not None
        assert job.status == "succeeded"
        assert job.document_id
        document = db.get(KnowledgeDocument, job.document_id)
        assert document is not None
        assert document.metadata_json["document_card"]["title"]
        assert document.metadata_json["section_tree"]
        assert document.metadata_json["chunk_stats"]["total_chunks"] > 0
        assert document.metadata_json["bucket_quality"]
        buckets = db.exec(select(KnowledgeBucket).where(KnowledgeBucket.document_id == job.document_id)).all()
        assert buckets
        assert all(bucket.metadata_json.get("section_ids") for bucket in buckets)
        chunks = db.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id == job.document_id)).all()
        assert chunks
        assert all(chunk.metadata_json.get("section_path") for chunk in chunks)
        assert all(chunk.metadata_json.get("ingest_schema_version") == 2 for chunk in chunks)
        for chunk in chunks:
            metadata = chunk.metadata_json or {}
            if metadata.get("related_group_id"):
                assert chunk.id in metadata.get("related_chunk_ids", [])
                assert metadata.get("related_chunk_count", 0) > 1
            else:
                assert metadata.get("related_chunk_ids") == []
                assert metadata.get("related_chunk_count") == 0
        response = service.search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="What about the distribution",
                mode="debug",
                need_evidence_pack=True,
            )
        )
        phases = [item["phase"] for item in response.route_trace]
        assert "document_route" in phases
        assert "bucket_route" in phases
        assert "section_expand" in phases
        assert "evidence_pack" in phases
        assert response.selected_documents
        assert response.expanded_sections
        assert response.evidence_pack
        assert response.evidence_pack[0]["source_path"]
        assert response.evidence_pack[0]["excerpt"]
        assert response.chunks
        assert db.exec(select(KnowledgeDiscoverySuggestion)).all() == []


def test_related_chunk_expansion_returns_all_siblings_in_source_order() -> None:
    chunks = [
        KnowledgeChunk(
            id=f"chunk_{index}",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_demo",
            bucket_id="bucket_demo",
            chunk_index=index,
            content=f"Snippet {index}",
            metadata_json={"related_group_id": "doc_demo:bucket_demo:section_1"},
        )
        for index in range(3)
    ]

    expanded = _expand_related_chunks([chunks[1]], [chunks[2], chunks[1], chunks[0]])

    assert [chunk.id for chunk in expanded] == ["chunk_0", "chunk_1", "chunk_2"]
    evidence = _build_evidence_pack("Snippet 1", expanded)
    assert [item["chunk_id"] for item in evidence] == ["chunk_0", "chunk_1", "chunk_2"]


def test_related_chunk_expansion_is_bounded_around_hit() -> None:
    chunks = [
        KnowledgeChunk(
            id=f"chunk_{index}",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_demo",
            bucket_id="bucket_demo",
            chunk_index=index,
            content=str(index) * 700,
            metadata_json={"related_group_id": "large_group"},
        )
        for index in range(12)
    ]

    expanded = _expand_related_chunks([chunks[6]], chunks)

    assert chunks[6] in expanded
    assert len(expanded) <= 6
    assert sum(len(chunk.content) for chunk in expanded) <= 4800
    assert [chunk.chunk_index for chunk in expanded] == sorted(
        chunk.chunk_index for chunk in expanded
    )


def test_related_groups_only_link_parts_from_one_oversized_paragraph() -> None:
    groups = _chunk_text_related_groups(
        "# Process Title\n\nFirst separate statement.\n\nSection 2: A separate statement.\n\n" + ("Continuous body." * 300),
        300,
    )

    assert all("Process Title" not in part for group in groups for part in group)
    assert len(groups[0]) == 1
    assert len(groups[-1]) > 1
    assert sum("First separate statement" in part for group in groups for part in group) == 1


def test_diverse_chunk_hits_cover_selected_buckets_before_filling() -> None:
    buckets = [
        KnowledgeBucket(
            id=f"bucket_{index}",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_demo",
            bucket_key=f"bucket_{index}",
            title=f"Topic {index}",
            summary="",
        )
        for index in range(3)
    ]
    ranked = [
        KnowledgeChunk(
            id=chunk_id,
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_demo",
            bucket_id=bucket_id,
            chunk_index=index,
            content=chunk_id,
        )
        for index, (chunk_id, bucket_id) in enumerate(
            [
                ("chunk_a1", "bucket_0"),
                ("chunk_a2", "bucket_0"),
                ("chunk_b1", "bucket_1"),
                ("chunk_c1", "bucket_2"),
            ]
        )
    ]

    selected = _select_diverse_chunk_hits(ranked, buckets, 4)

    assert {chunk.bucket_id for chunk in selected} == {"bucket_0", "bucket_1", "bucket_2"}


def test_docx_headings_are_preserved_and_numbered_body_items_are_not_sections() -> None:
    document = Document()
    document.add_heading("HR Module", level=1)
    document.add_heading("Separations", level=2)
    document.add_paragraph("1. Prepare material A")
    document.add_paragraph("2. Subtask of registration form B")
    payload = BytesIO()
    document.save(payload)

    text, file_type = extract_text("hr.docx", payload.getvalue())
    sections = _build_section_nodes(text)

    assert file_type == "docx"
    assert text.startswith("# HR Module\n## Separations")
    assert [section["title"] for section in sections] == ["HR Module", "Separations"]
    assert "1. Prepare material A" in sections[1]["content"]
    assert "2. Subtask of registration form B" in sections[1]["content"]


def test_pdf_pages_receive_stable_section_labels(monkeypatch) -> None:
    class FakePage:
        def __init__(self, text: str):
            self.text = text

        def extract_text(self) -> str:
            return self.text

    class FakeReader:
        pages = [FakePage("First page policy"), FakePage(""), FakePage("Third page process")]

    monkeypatch.setattr("pypdf.PdfReader", lambda _stream: FakeReader())

    text, file_type = extract_text("policy.pdf", b"fake-pdf")
    sections = _build_section_nodes(text)

    assert file_type == "pdf"
    assert text.startswith("# PDF Document\n\n## Page 1")
    assert [section["title"] for section in sections] == ["PDF Document", "Page 1", "Page 3"]
    assert sections[-1]["path"] == "PDF Document / Page 3"


def test_long_section_continuations_share_one_related_section() -> None:
    paragraphs = [f"{index}. Process content" + ("Description" * 150) for index in range(1, 9)]

    sections = _build_section_nodes("# Processes\n\n" + "\n\n".join(paragraphs))

    assert len(sections) > 1
    assert {section["title"] for section in sections} == {"Processes"}
    assert len({section["related_section_id"] for section in sections}) == 1


def test_knowledge_ingest_cancel_queued_job_clears_embedded_content() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.commit()
        service = KnowledgeService(db)
        job = service.create_ingest_job(
            IngestPayload(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                filename="policy.md",
                content_base64=_b64("# Post-sale policy\nQuery order for user."),
            )
        )

        cancelled = service.cancel_ingest_job(job.id, "tenant_demo")

        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert cancelled.stage == "cancelled"
        assert cancelled.finished_at is not None
        assert cancelled.metadata_json["stage_label"] == "Canceled"
        assert "content_base64" not in cancelled.metadata_json


def test_knowledge_ingest_cancel_running_job_cleans_partial_artifacts() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="partial.md",
            file_type="md",
            title="Semi-finished",
            status="processing",
        )
        bucket = KnowledgeBucket(
            id="kbucket_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="partial",
            title="Semi-finished Catalogue",
            summary="Summary of semi-finished products",
        )
        chunk = KnowledgeChunk(
            id="kchunk_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_id=bucket.id,
            chunk_index=0,
            content="Semi-finished Reference",
        )
        concept = KnowledgeConcept(
            id="kconcept_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            concept_id="partial",
            concept_type="Source Document",
            title="Semi-finished concept",
            content_md="Semi-finished concept",
        )
        suggestion = KnowledgeDiscoverySuggestion(
            id="kdisc_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_id=bucket.id,
            suggestion_type="warning",
            title="Recommendations for semi-finished products",
        )
        job = KnowledgeIngestJob(
            id="kjob_partial",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            filename="partial.md",
            status="running",
            stage="chunking",
            progress=0.62,
            metadata_json={"content_base64": _b64("partial"), "stage_label": "Prepare citation sources"},
        )
        db.add(document)
        db.add(bucket)
        db.add(chunk)
        db.add(concept)
        db.add(suggestion)
        db.add(job)
        db.commit()
        document_id = document.id
        bucket_id = bucket.id
        chunk_id = chunk.id
        concept_id = concept.id
        suggestion_id = suggestion.id
        service = KnowledgeService(db)

        cancelling = service.cancel_ingest_job(job.id, "tenant_demo")
        assert cancelling is not None
        assert cancelling.status == "cancel_requested"

        service._run_ingest_job(job.id)  # noqa: SLF001 - exercise persisted cancellation path.

        cancelled = db.get(KnowledgeIngestJob, job.id)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert cancelled.stage == "cancelled"
        assert cancelled.document_id is None
        assert cancelled.metadata_json["cancelled_document_id"] == document_id
        assert "content_base64" not in cancelled.metadata_json
        assert db.get(KnowledgeDocument, document_id) is None
        assert db.get(KnowledgeBucket, bucket_id) is None
        assert db.get(KnowledgeChunk, chunk_id) is None
        assert db.get(KnowledgeConcept, concept_id) is None
        assert db.get(KnowledgeDiscoverySuggestion, suggestion_id) is None


def test_knowledge_ingest_stale_cancel_request_finalizes_without_worker() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_stale_cancel",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="stale.md",
            file_type="md",
            title="Semi-finished under Cancel",
            status="processing",
        )
        job = KnowledgeIngestJob(
            id="kjob_stale_cancel",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            filename="stale.md",
            status="cancel_requested",
            stage="chunking",
            progress=70.0,
            metadata_json={"content_base64": _b64("partial"), "stage_label": "Cancel"},
            updated_at=utc_now() - timedelta(seconds=60),
        )
        db.add(document)
        db.add(job)
        db.commit()
        service = KnowledgeService(db)

        finalized = service.finalize_stale_cancel_requested_job(job)

        assert finalized is not None
        assert finalized.status == "cancelled"
        assert finalized.stage == "cancelled"
        assert finalized.document_id is None
        assert finalized.metadata_json["stage_label"] == "Canceled"
        assert "content_base64" not in finalized.metadata_json
        assert db.get(KnowledgeDocument, document.id) is None


def test_knowledge_search_without_model_uses_relevance_rank_order() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_frontend",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="frontend.md",
            file_type="md",
            title="Frontend standards",
            status="ready",
            bucket_count=2,
            chunk_count=2,
            metadata_json={
                "document_card": {
                    "title": "Frontend standards",
                    "summary": "Frontend standards for Vue 3 components and naming conventions.",
                }
            },
        )
        irrelevant = KnowledgeBucket(
            id="kbucket_citation",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="citation",
            title="Citation guide",
            summary="How to display citations in replies.",
        )
        frontend = KnowledgeBucket(
            id="kbucket_frontend",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="frontend",
            title="Frontend coding standards",
            summary="Component design and naming conventions for Vue 3, Vite and TypeScript.",
        )
        db.add(document)
        db.add(irrelevant)
        db.add(frontend)
        db.add(
            KnowledgeChunk(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                document_id=document.id,
                bucket_id=irrelevant.id,
                chunk_index=0,
                content="The rules for the presentation of knowledge references.",
                summary="The rules for the presentation of knowledge references.",
                source_ref="citation.md",
            )
        )
        db.add(
            KnowledgeChunk(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                document_id=document.id,
                bucket_id=frontend.id,
                chunk_index=0,
                content="Front-end specifications include Vue 3, Vite, TypeScript and component preparation specifications.",
                summary="Front-end specifications include Vue 3, Vite, TypeScript and component preparation specifications.",
                source_ref="frontend.md",
            )
        )
        db.commit()

        response = KnowledgeService(db).search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="What are the front-end code standards?",
                mode="chat",
                max_buckets=2,
                need_evidence_pack=True,
            )
        )

        assert [bucket.id for bucket in response.selected_buckets] == ["kbucket_frontend"]


@pytest.mark.parametrize(
    "query, expected, fast, scope, query_type",
    [
       ("Excuse me, claim submission deadline?", "expense:1", True, "v1", "answer"),
       ("How do I replace an access card?", "expense:2", True, "v1", "answer"),
        ("TICKET-2048", "expense:3", True, "v1", "answer"),
       ("When is my invoice due?", "expense:1", False, "v1", "answer"),
       ("How much parental leave is available in Shanghai?", None, False, "v1", "answer"),
        ("TICKET-204", None, False, "v1", "answer"),
       ("Claim submission deadline\nChildcare leave in Shanghai", None, False, "v1", "answer"),
       ("Claim submission deadline", "expense:1", False, None, "answer"),
       ("Claim submission deadline", "expense:1", False, "v1", "policy_check"),
    ],
)
def test_small_knowledge_lookup_preserves_evidence_and_uncertain_routing(
    monkeypatch, query, expected, fast, scope, query_type,
) -> None:
    with _test_session() as db:
        document = KnowledgeDocument(
            id="expense", tenant_id="tenant_demo", knowledge_base_id="kb_demo",
            knowledge_base_version_id="v1", filename="office.md", file_type="md",
            title="Office guidance", status="ready",
        )
        other_version = KnowledgeDocument(
            id="unselected", tenant_id="tenant_demo", knowledge_base_id="kb_demo",
            knowledge_base_version_id="v2", filename="private.md", file_type="md",
            title="Another version", status="ready",
        )
        bucket = KnowledgeBucket(
            id="office", tenant_id="tenant_demo", knowledge_base_id="kb_demo",
            knowledge_base_version_id="v1", document_id=document.id, bucket_key="office",
            title="Office index", summary="Claims and common office issues",
        )
        entries = [
            "Claim submission deadline: Submit your claim within 30 days of receiving the invoice.",
            "How do I replace an access card? Register at reception with your employee ID. The old card will be canceled.",
            "TICKET-2048. Download approval records from the ticket details.",
        ]
        db.add_all([document, other_version, bucket])
        for index, content in enumerate(entries, 1):
            db.add(KnowledgeChunk(
                id=f"chunk-{index}", tenant_id="tenant_demo", knowledge_base_id="kb_demo",
                knowledge_base_version_id="v1", document_id=document.id, bucket_id=bucket.id,
                chunk_index=index, content=content, summary=content, source_ref=f"expense:{index}",
            ))
        db.commit()

        calls = []

        def select_document(self, query, documents, *args):
            calls.append("document")
            return [document.id] if expected else []

        def select_bucket(self, query, buckets, *args):
            calls.append("bucket")
            return [bucket.id]

        monkeypatch.setattr(KnowledgeService, "_select_documents_with_llm", select_document)
        monkeypatch.setattr(KnowledgeService, "_select_buckets_with_llm", select_bucket)
        request = KnowledgeSearchRequest(
            tenant_id="tenant_demo", query=query, query_type=query_type,
            knowledge_base_ids=["kb_demo"], knowledge_base_version_ids=[scope] if scope else [],
        )
        model = ModelConfig(tenant_id="tenant_demo", name="Test", model="test")
        service = KnowledgeService(db)
        actual = service.search(request, model)
        assert bool(any(t["phase"] == "single_index_exact_match" for t in actual.trace)) == fast
        assert calls == ([] if fast else ["document", "bucket"] if expected else ["document"])

        with monkeypatch.context() as baseline:
            baseline.setattr(KnowledgeService, "_single_index_evidence", lambda *args: None)
            original = service.search(request, model)
        assert actual.evidence_pack == original.evidence_pack
        assert actual.chunks == original.chunks
        if expected:
            assert actual.evidence_pack[0]["source_path"] == expected
        else:
            assert not actual.evidence_pack


def test_model_driven_document_route_does_not_fall_back_to_lexical_matching(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.add(
            KnowledgeDocument(
                id="kdoc_frontend",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                filename="frontend.md",
                file_type="md",
                title="Frontend standards",
                status="ready",
                metadata_json={"document_card": {"title": "Frontend standards", "summary": "Frontend coding standards."}},
            )
        )
        db.commit()
        monkeypatch.setattr(KnowledgeService, "_select_documents_with_llm", lambda *args, **kwargs: [])

        response = KnowledgeService(db).search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="What are the front-end code standards?",
                mode="chat",
            ),
            ModelConfig(id="model_route", tenant_id="tenant_demo", name="Route", model="route"),
        )

        assert response.selected_documents == []
        assert any(item.get("phase") == "document_route_no_match" for item in response.route_trace)
        assert all("fallback" not in str(item.get("phase") or "") for item in response.route_trace)


def test_model_route_failure_falls_back_to_lexical_matching(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_leave",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="leave.md",
            file_type="md",
            title="Separations",
            status="ready",
            metadata_json={"document_card": {"title": "Separations", "summary": "Separation request process"}},
        )
        bucket = KnowledgeBucket(
            id="kbucket_leave",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="leave",
            title="Separation request process",
            summary="Employee separation requests require approval.",
        )
        db.add(document)
        db.add(bucket)
        db.add(
            KnowledgeChunk(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                document_id=document.id,
                bucket_id=bucket.id,
                chunk_index=0,
                content="Employee separation requests go through standard approval.",
            )
        )
        db.commit()
        monkeypatch.setattr(
            KnowledgeService, "_select_documents_with_llm", lambda *args, **kwargs: None
        )
        monkeypatch.setattr(
            KnowledgeService, "_select_buckets_with_llm", lambda *args, **kwargs: None
        )

        response = KnowledgeService(db).search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="How do you apply for separation",
            ),
            ModelConfig(id="model_route", tenant_id="tenant_demo", name="Route", model="route"),
        )

        phases = {item.get("phase") for item in response.route_trace}
        assert response.chunks
        assert "document_route_lexical_fallback" in phases
        assert "bucket_route_lexical_fallback" in phases


def test_document_loading_does_not_hide_relevant_rows_after_first_40() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        relevant = KnowledgeDocument(
            id="kdoc_relevant_old",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="social-security.md",
            file_type="md",
            title="Social Security Fund",
            status="ready",
            metadata_json={"document_card": {"summary": "Health and social security rules"}},
        )
        db.add(relevant)
        for index in range(145):
            db.add(
                KnowledgeDocument(
                    id=f"kdoc_irrelevant_{index}",
                    tenant_id="tenant_demo",
                    knowledge_base_id="kb_demo",
                    filename=f"other-{index}.md",
                    file_type="md",
                    title=f"Other information {index}",
                    status="ready",
                )
            )
        db.commit()

        documents = KnowledgeService(db)._load_documents_for_search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="What about social security",
            )
        )

        assert len(documents) == 146
        assert relevant.id in {document.id for document in documents}
        route_documents = _route_candidates(
            _score_documents("What about social security", documents), documents, 120
        )
        assert relevant.id in {document.id for document in route_documents}


def test_document_route_card_keeps_late_outline_entries() -> None:
    document = KnowledgeDocument(
        id="kdoc_hr",
        tenant_id="tenant_demo",
        knowledge_base_id="kb_demo",
        filename="hr.md",
        file_type="md",
        title="HR FAQ",
        status="ready",
        metadata_json={
            "document_card": {
                "outline": [
                    {"title": f"Section {index}", "path": f"HR / Section {index}"}
                    for index in range(1, 17)
                ]
            }
        },
    )

    card = _document_card_for_route(document)

    assert card["outline"][-1] == "HR / Section 16"


def test_query_scoring_reduces_generic_question_noise() -> None:
    query = "How do you apply for separation"

    assert _score_text(query, "Employee separation requests go through standard approval") > _score_text(
        query, "Request proof of employment and income"
    )


def test_knowledge_search_records_persistent_substep_spans() -> None:
    events: list[tuple[str, dict]] = []
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_frontend",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="frontend.md",
            file_type="md",
            title="Frontend standards",
            status="ready",
            metadata_json={"document_card": {"title": "Frontend standards", "summary": "Frontend standards"}},
        )
        bucket = KnowledgeBucket(
            id="kbucket_frontend",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="frontend",
            title="Frontend standards",
            summary="Vue 3 and TypeScript",
        )
        db.add(document)
        db.add(bucket)
        db.add(
            KnowledgeChunk(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                document_id=document.id,
                bucket_id=bucket.id,
                chunk_index=0,
                content="Front-end specifications include Vue 3 and TypeScript.",
                summary="Frontend standards",
                source_ref="frontend.md",
            )
        )
        db.commit()

        with bind_span_sink(
            lambda event_type, payload: events.append((event_type, payload))
        ):
            response = KnowledgeService(db).search(
                KnowledgeSearchRequest(
                    tenant_id="tenant_demo",
                    knowledge_base_ids=["kb_demo"],
                    query="Frontend standards",
                    mode="chat",
                    need_evidence_pack=True,
                )
            )

    assert response.chunks
    finished = {
        payload["operation"]: payload
        for event_type, payload in events
        if event_type == "knowledge_span_finished"
    }
    assert {
        "knowledge.search",
        "knowledge.load_concepts",
        "knowledge.route_concepts",
        "knowledge.load_documents",
        "knowledge.route_documents",
        "knowledge.load_buckets",
        "knowledge.route_buckets",
        "knowledge.expand_sections",
        "knowledge.load_chunks",
        "knowledge.rank_chunks",
        "knowledge.build_evidence_pack",
    }.issubset(finished)
    assert finished["knowledge.search"]["duration_ms"] >= 0
    assert finished["knowledge.load_documents"]["candidate_count"] == 1
    assert finished["knowledge.build_evidence_pack"]["evidence_count"] == 1


def test_legacy_knowledge_without_new_metadata_remains_searchable() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_legacy",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="legacy-policy.txt",
            file_type="txt",
            title="Annual leave system",
            status="ready",
            metadata_json={},
        )
        bucket = KnowledgeBucket(
            id="kbucket_legacy",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="legacy",
            title="Annual leave system",
            summary="",
            metadata_json={},
        )
        chunk = KnowledgeChunk(
            id="kchunk_legacy",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_id=bucket.id,
            chunk_index=0,
            content="The annual leave balance is based on valid records in the system.",
            metadata_json={},
        )
        db.add(document)
        db.add(bucket)
        db.add(chunk)
        db.commit()

        response = KnowledgeService(db).search(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                knowledge_base_ids=["kb_demo"],
                query="Annual leave",
            )
        )

        assert [item.id for item in response.chunks] == ["kchunk_legacy"]
        assert response.evidence_pack[0]["related_group_id"] is None


def test_okf_search_does_not_require_manually_curated_business_terms() -> None:
    concept = KnowledgeConcept(
        tenant_id="tenant_demo",
        knowledge_base_id="kb_demo",
        concept_id="sources/internal-document",
        concept_type="Source Document",
        title="Description of the internal document",
        description="Describes the available documents and their scope of application.",
        content_md="# Description of the internal document\n\nThis document describes the support process.",
    )

    assert search_concepts("Document", [concept]) == [concept]


def test_knowledge_search_api_uses_selected_model_config(monkeypatch) -> None:
    captured: dict[str, str | None] = {}

    def fake_search(self, request, model_config=None):  # noqa: ANN001
        captured["model_id"] = model_config.id if model_config else None
        return KnowledgeSearchResponse(route_trace=[{"phase": "ok"}])

    monkeypatch.setattr(KnowledgeService, "search", fake_search)

    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True))
        db.add(KnowledgeBase(id="kb_search", tenant_id="tenant_demo", name="Retrieve Knowledge Base"))
        db.add(
            ModelConfig(
                id="model_default",
                tenant_id="tenant_demo",
                name="Default model",
                api_key_encrypted="",
                model="default",
                is_default=True,
                enabled=True,
            )
        )
        db.add(
            ModelConfig(
                id="model_selected",
                tenant_id="tenant_demo",
                name="Selected model",
                api_key_encrypted="",
                model="selected",
                enabled=True,
            )
        )
        ensure_open_gallery_binding(db, "tenant_demo", "knowledge_base", "kb_search", "active")
        db.commit()

        search_knowledge(
            KnowledgeSearchRequest(
                tenant_id="tenant_demo",
                query="Test Search",
                model_config_id="model_selected",
            ),
            db,
            User(id="user_admin", tenant_id="tenant_demo", username="admin", role="admin"),
        )

        assert captured["model_id"] == "model_selected"


def test_knowledge_base_read_keeps_archived_rows_visible_despite_active_versions() -> None:
    row = KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base", status="archived")
    version = KnowledgeBaseVersion(
        tenant_id="tenant_demo",
        knowledge_base_id=row.id,
        version="1.0.0",
        name=row.name,
        status="active",
    )

    overall_read = knowledge_base_read(row, {}, version_row=version)
    branch_read = knowledge_base_read(
        row,
        {},
        version_row=version,
        branch_meta={"status": "inactive", "base_version": "1.0.0", "head_version": "1.0.0", "sync_state": "synced"},
    )

    assert overall_read.status == "archived"
    assert branch_read.status == "archived"


def test_list_documents_without_agent_scope_returns_only_open_gallery_documents() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True))
        db.add(KnowledgeBase(id="kb_open", tenant_id="tenant_demo", name="Open knowledge base"))
        db.add(KnowledgeBase(id="kb_private", tenant_id="tenant_demo", name="Private knowledge base"))
        db.add(
            KnowledgeBaseVersion(
                id="kbv_open",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_open",
                version="1.0.0",
                name="Open knowledge base",
            )
        )
        db.add(
            KnowledgeBaseVersion(
                id="kbv_private",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_private",
                version="1.0.0",
                name="Private knowledge base",
            )
        )
        db.add(
            KnowledgeDocument(
                id="kdoc_open",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_open",
                knowledge_base_version_id="kbv_open",
                filename="open.md",
                file_type="md",
                title="Open Information",
                status="ready",
            )
        )
        db.add(
            KnowledgeDocument(
                id="kdoc_private",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_private",
                knowledge_base_version_id="kbv_private",
                filename="private.md",
                file_type="md",
                title="Private data",
                status="ready",
            )
        )
        db.flush()
        ensure_open_gallery_binding(db, "tenant_demo", "knowledge_base", "kb_open", "active")
        db.commit()

        rows = list_documents("tenant_demo", None, None, True, db)

        assert {row.id for row in rows} == {"kdoc_open"}


def test_update_document_syncs_document_card_and_okf_source_concept() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.add(
            KnowledgeBaseVersion(
                id="kbv_demo",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                version="1.0.0",
                name="Default Knowledge Base",
                status="active",
            )
        )
        document = KnowledgeDocument(
            id="kdoc_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            filename="demo.md",
            file_type="md",
            title="Old Title",
            status="ready",
            bucket_count=1,
            chunk_count=1,
            metadata_json={
                "document_card": {"title": "Old card title", "summary": "Document Summary"},
                "section_tree": [
                    {
                        "section_id": "intro",
                        "title": "Introduction",
                        "path": "Introduction",
                        "summary": "Summary of old chapters",
                        "content": "Previous Chapter Contents",
                    }
                ],
            },
        )
        bucket = KnowledgeBucket(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            document_id=document.id,
            bucket_key="intro",
            title="Introduction",
            summary="Previous topic summary",
            token_estimate=10,
            metadata_json={"content": "Previous topic content", "section_ids": ["intro"], "section_paths": ["Introduction"]},
        )
        stale_source = KnowledgeConcept(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            document_id=document.id,
            concept_id="sources/old-title",
            concept_type="Source Document",
            title="Old card title",
            description="Old Source",
            content_md="# Old",
        )
        db.add(document)
        db.add(bucket)
        db.add(stale_source)
        db.commit()

        updated = update_document(
            document.id,
            KnowledgeDocumentUpdateRequest(tenant_id="tenant_demo", title="New Title"),
            db,
        )

        assert updated.title == "New Title"
        assert updated.metadata["document_card"]["title"] == "New Title"
        source_concepts = db.exec(
            select(KnowledgeConcept).where(
                KnowledgeConcept.tenant_id == "tenant_demo",
                KnowledgeConcept.document_id == document.id,
                KnowledgeConcept.concept_type == "Source Document",
            )
        ).all()
        assert len(source_concepts) == 1
        assert source_concepts[0].title == "New Title"
        assert source_concepts[0].concept_id != "sources/old-title"


def test_update_document_content_rebuilds_all_derived_knowledge() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.add(
            KnowledgeBaseVersion(
                id="kbv_demo",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                version="1.0.0",
                name="Default Knowledge Base",
                status="active",
            )
        )
        document = KnowledgeDocument(
            id="kdoc_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            filename="demo.md",
            file_type="md",
            title="Old Title",
            status="ready",
            bucket_count=1,
            chunk_count=1,
            metadata_json={"raw_text": "# Old\n\nAbout to be replaced."},
        )
        bucket = KnowledgeBucket(
            id="kbucket_old",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            document_id=document.id,
            bucket_key="old",
            title="Old Index",
            summary="Old Summary",
            token_estimate=10,
            metadata_json={"content": "Old"},
        )
        db.add(document)
        db.add(bucket)
        db.add(
            KnowledgeChunk(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                knowledge_base_version_id="kbv_demo",
                document_id=document.id,
                bucket_id=bucket.id,
                chunk_index=0,
                content="Old",
            )
        )
        db.add(
            KnowledgeConcept(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                knowledge_base_version_id="kbv_demo",
                document_id=document.id,
                concept_id="sources/old-title",
                concept_type="Source Document",
                title="Old Title",
                content_md="# Old Title\n\nOld",
            )
        )
        db.commit()

        updated = update_document(
            document.id,
            KnowledgeDocumentUpdateRequest(
                tenant_id="tenant_demo",
                title="New version of the system",
                content_md="# New version of the system\n\n## Scope of application\n\nOnly for online editing tests.",
                expected_updated_at=document.updated_at.isoformat(),
            ),
            db,
        )

        assert updated.title == "New version of the system"
        assert updated.metadata["raw_text"].startswith("# New version of the system")
        assert updated.metadata["section_stats"]["section_count"] >= 2
        assert updated.bucket_count >= 1
        assert updated.chunk_count >= 1
        chunks = db.exec(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
        ).all()
        assert chunks
        assert all("Old" not in row.content for row in chunks)
        assert any("online editing tests" in row.content for row in chunks)
        concepts = db.exec(
            select(KnowledgeConcept).where(KnowledgeConcept.document_id == document.id)
        ).all()
        assert concepts
        assert all(row.concept_id != "sources/old-title" for row in concepts)
        assert any(row.title == "New version of the system" for row in concepts)


def test_update_document_content_rejects_stale_editor_revision() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        document = KnowledgeDocument(
            id="kdoc_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="demo.md",
            file_type="md",
            title="System",
            status="ready",
        )
        db.add(document)
        db.commit()

        with pytest.raises(Exception) as exc_info:
            update_document(
                document.id,
                KnowledgeDocumentUpdateRequest(
                    tenant_id="tenant_demo",
                    content_md="# Conflict content",
                    expected_updated_at="2020-01-01T00:00:00",
                ),
                db,
            )

        assert getattr(exc_info.value, "status_code", None) == 409


def test_update_chunk_refreshes_bucket_content_and_okf_topic() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.add(
            KnowledgeBaseVersion(
                id="kbv_demo",
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                version="1.0.0",
                name="Default Knowledge Base",
                status="active",
            )
        )
        document = KnowledgeDocument(
            id="kdoc_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            filename="demo.md",
            file_type="md",
            title="Test Document",
            status="ready",
            bucket_count=1,
            chunk_count=1,
            metadata_json={"document_card": {"title": "Test Document", "summary": "Document Summary"}},
        )
        bucket = KnowledgeBucket(
            id="kbucket_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            document_id=document.id,
            bucket_key="refund",
            title="Refund rules",
            summary="Summary of old refund rules",
            token_estimate=10,
            metadata_json={"content": "Content of old refund rules"},
        )
        chunk = KnowledgeChunk(
            id="kchunk_demo",
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            knowledge_base_version_id="kbv_demo",
            document_id=document.id,
            bucket_id=bucket.id,
            chunk_index=0,
            content="Content of old refund rules",
            summary="Old Summary",
        )
        db.add(document)
        db.add(bucket)
        db.add(chunk)
        db.commit()

        update_chunk(
            chunk.id,
            KnowledgeChunkUpdateRequest(tenant_id="tenant_demo", content="Content of the new refund rules", summary="New Summary"),
            db,
        )

        refreshed_bucket = db.get(KnowledgeBucket, bucket.id)
        assert refreshed_bucket is not None
        assert "Content of the new refund rules" in refreshed_bucket.metadata_json["content"]
        topic = db.exec(
            select(KnowledgeConcept).where(
                KnowledgeConcept.tenant_id == "tenant_demo",
                KnowledgeConcept.document_id == document.id,
                KnowledgeConcept.title == "Refund rules",
            )
        ).one()
        assert "Content of the new refund rules" in topic.content_md


def test_confirm_discovery_is_required_before_tool_or_skill_enters_runtime() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="tool",
            title="Member rights checks",
            payload_json={
                "name": "member.benefit_reconcile",
                "display_name": "Member rights checks",
                "method": "POST",
                "url": "/api/mock/member/benefit-reconcile",
            },
        )
        db.add(suggestion)
        db.commit()
        db.refresh(suggestion)

        assert db.exec(select(Tool)).all() == []
        result = KnowledgeService(db).confirm_discovery(suggestion)

        assert result["status"] == "created"
        assert db.exec(select(Tool).where(Tool.name == "member.benefit_reconcile")).first()
        assert db.exec(select(Skill)).all() == []


def test_confirm_discovery_rejects_tool_without_url() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="tool",
            title="Missing address tool",
            payload_json={"name": "missing.url"},
        )
        db.add(suggestion)
        db.commit()

        with pytest.raises(KnowledgeDiscoveryValidationError, match="needs a URL"):
            KnowledgeService(db).confirm_discovery(suggestion)

        db.refresh(suggestion)
        assert suggestion.status == "pending"
        assert db.exec(select(Tool)).all() == []


def test_confirm_discovery_api_returns_422_for_invalid_skill() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        user = User(
            id="user_admin",
            tenant_id="tenant_demo",
            username="admin",
            role="admin",
            password_hash="unused",
        )
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="skill",
            title="Wrong format skills",
            payload_json={"draft_skill": {"skill_id": "invalid", "name": "Error Formatting"}},
        )
        db.add(user)
        db.add(suggestion)
        db.commit()

        with pytest.raises(Exception) as exc_info:
            confirm_discovery_api(suggestion.id, "tenant_demo", db, user)

        assert getattr(exc_info.value, "status_code", None) == 422
        assert "StaffDeck SkillCard" in str(getattr(exc_info.value, "detail", ""))


def test_confirm_discovery_api_returns_409_for_non_pending_status() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        user = User(
            id="user_admin",
            tenant_id="tenant_demo",
            username="admin",
            role="admin",
            password_hash="unused",
        )
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="warning",
            title="Recommendations addressed",
            status="confirmed",
        )
        db.add(user)
        db.add(suggestion)
        db.commit()

        with pytest.raises(Exception) as exc_info:
            confirm_discovery_api(suggestion.id, "tenant_demo", db, user)

        assert getattr(exc_info.value, "status_code", None) == 409
        assert "Only pending suggestions can be confirmed" in str(getattr(exc_info.value, "detail", ""))


def test_confirm_discovery_rejects_noncanonical_skill_graph() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="skill",
            title="Travel claim review",
            payload_json={
                "draft_skill": {
                    "skill_id": "expense.travel_approval",
                    "name": "Travel claim review",
                    "nodes": [
                        {"id": "start", "type": "start", "label": "Start"},
                        {"id": "approve", "type": "action", "label": "Competent authority for approval", "description": "Checking documents"},
                        {"id": "end", "type": "terminal", "label": "Complete"},
                    ],
                    "edges": [
                        {"from": "start", "to": "approve"},
                        {"source": "approve", "target": "end"},
                    ],
                    "start_node_id": "start",
                    "terminal_node_ids": ["end"],
                }
            },
        )
        db.add(suggestion)
        db.commit()
        db.refresh(suggestion)

        with pytest.raises(KnowledgeDiscoveryValidationError, match="nodes.0.*id, label"):
            KnowledgeService(db).confirm_discovery(suggestion)

        db.refresh(suggestion)
        assert suggestion.status == "pending"
        assert db.exec(select(Skill)).all() == []


def test_confirm_discovery_does_not_overwrite_existing_skill() -> None:
    card = SkillCard(
        skill_id="expense.travel_approval",
        name="Suggested knowledge skill",
        nodes=[
            {
                "node_id": "reply",
                "type": "response",
                "name": "Feedback results",
                "instruction": "Feedback results.",
            }
        ],
        edges=[],
        start_node_id="reply",
        terminal_node_ids=["reply"],
    )
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        existing = Skill(
            tenant_id="tenant_demo",
            skill_id=card.skill_id,
            name="Published skill",
            version="2.0.0",
            content_json={**card.model_dump(mode="json"), "name": "Published skill", "version": "2.0.0"},
            status="published",
        )
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="skill",
            title=card.name,
            payload_json={"draft_skill": card.model_dump(mode="json")},
        )
        db.add(existing)
        db.add(suggestion)
        db.commit()

        with pytest.raises(KnowledgeDiscoveryConflictError, match="Discovery cannot overwrite"):
            KnowledgeService(db).confirm_discovery(suggestion)

        db.refresh(existing)
        db.refresh(suggestion)
        assert existing.name == "Published skill"
        assert existing.version == "2.0.0"
        assert existing.status == "published"
        assert suggestion.status == "pending"


@pytest.mark.parametrize("status", ["confirmed", "rejected", "invalid"])
def test_confirm_discovery_only_allows_pending_status(status: str) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="warning",
            title="Status check",
            status=status,
        )
        db.add(suggestion)
        db.commit()

        with pytest.raises(KnowledgeDiscoveryConflictError, match="Only pending suggestions can be confirmed"):
            KnowledgeService(db).confirm_discovery(suggestion)

        db.refresh(suggestion)
        assert suggestion.status == status


def test_confirm_discovery_rolls_back_resource_when_status_commit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        suggestion = KnowledgeDiscoverySuggestion(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id="doc_1",
            suggestion_type="tool",
            title="Member rights checks",
            payload_json={"name": "member.benefit_reconcile", "url": "/api/mock/member"},
        )
        db.add(suggestion)
        db.commit()
        original_commit = db.commit
        monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))

        with pytest.raises(RuntimeError, match="commit failed"):
            KnowledgeService(db).confirm_discovery(suggestion)

        monkeypatch.setattr(db, "commit", original_commit)
        assert db.exec(select(Tool).where(Tool.name == "member.benefit_reconcile")).first() is None
        persisted = db.get(KnowledgeDiscoverySuggestion, suggestion.id)
        assert persisted is not None
        assert persisted.status == "pending"


def test_discovered_skill_rejects_unknown_fields_instead_of_dropping_them() -> None:
    payload = {
        "skill_id": "expense.travel_approval",
        "name": "Travel claim review",
        "nodes": [
            {
                "node_id": "start",
                "type": "response",
                "name": "Feedback results",
                "instruction": "Feedback results.",
                "prompt": "Do not silently discard a node with a misspelled field.",
            }
        ],
        "edges": [],
        "start_node_id": "start",
        "terminal_node_ids": ["start"],
    }

    with pytest.raises(KnowledgeDiscoveryValidationError, match="nodes.0.*prompt"):
        validate_discovered_skill(payload)


def test_discovered_skill_requires_connected_start_to_terminal_graph() -> None:
    payload = {
        "skill_id": "expense.travel_approval",
        "name": "Travel claim review",
        "nodes": [
            {
                "node_id": "start",
                "type": "collect_info",
                "name": "Collection of materials",
                "instruction": "Collection of materials.",
            },
            {
                "node_id": "reply",
                "type": "response",
                "name": "Feedback results",
                "instruction": "Feedback results.",
                "allowed_actions": ["answer_user"],
            },
            {
                "node_id": "orphan",
                "type": "response",
                "name": "Isolated nodes",
                "instruction": "Addressing isolated steps.",
            },
        ],
        "edges": [{"source_node_id": "start", "next_node_id": "reply"}],
        "start_node_id": "start",
        "terminal_node_ids": ["reply"],
    }

    with pytest.raises(KnowledgeDiscoveryValidationError, match="Nodes unreachable from the start"):
        validate_discovered_skill(payload)

    payload["edges"].append({"source_node_id": "start", "next_node_id": "orphan"})
    with pytest.raises(KnowledgeDiscoveryValidationError, match="Nodes without a path to a terminal node"):
        validate_discovered_skill(payload)


def test_discovery_only_marks_valid_skill_as_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    valid_skill = {
        "skill_id": "expense.travel_approval",
        "name": "Travel claim review",
        "nodes": [
            {
                "node_id": "collect",
                "type": "collect_info",
                "name": "Collection of materials",
                "instruction": "Collection of claims.",
            },
            {
                "node_id": "reply",
                "type": "response",
                "name": "Feedback results",
                "instruction": "Feedback on approval results.",
                "allowed_actions": ["answer_user", "handoff_human"],
            },
        ],
        "edges": [{"source_node_id": "collect", "next_node_id": "reply"}],
        "start_node_id": "collect",
        "terminal_node_ids": ["reply"],
    }
    model_output = {
        "discoveries": [
            {
                "suggestion_type": "skill",
                "title": "Travel claim review",
                "reason": "Original contains the full process.",
                "payload": {"draft_skill": valid_skill},
            },
            {
                "suggestion_type": "skill",
                "title": "Wrong format skills",
                "reason": "The model uses non-standard fields.",
                "payload": {
                    "draft_skill": {
                        **valid_skill,
                        "nodes": [{"id": "collect", "label": "Collection of materials"}],
                    }
                },
            },
        ]
    }

    monkeypatch.setattr(LLMClient, "__init__", lambda self, model_config: None)
    monkeypatch.setattr(LLMClient, "generate_json", lambda self, prompt, payload: model_output)

    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(KnowledgeBase(id="kb_demo", tenant_id="tenant_demo", name="Default Knowledge Base"))
        db.add(
            ModelConfig(
                id="model_demo",
                tenant_id="tenant_demo",
                name="Test model",
                api_key_encrypted="unused",
                model="test",
                is_default=True,
            )
        )
        document = KnowledgeDocument(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            filename="expense.md",
            file_type="md",
            title="Reimbursement policy",
        )
        bucket = KnowledgeBucket(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            bucket_key="expense",
            title="Travel reimbursement",
            summary="Travel claims approval process",
            metadata_json={"content": "Submit the documents for approval and report the outcome."},
        )
        job = KnowledgeIngestJob(
            tenant_id="tenant_demo",
            knowledge_base_id="kb_demo",
            document_id=document.id,
            filename="expense.md",
            status="running",
            stage="discovering",
        )
        db.add(document)
        db.add(bucket)
        db.add(job)
        db.commit()

        KnowledgeService(db)._discover_from_document(  # noqa: SLF001
            "tenant_demo", "kb_demo", document, [bucket], job
        )

        rows = db.exec(select(KnowledgeDiscoverySuggestion)).all()
        assert {row.title: row.status for row in rows} == {
            "Travel claim review": "pending",
            "Wrong format skills": "invalid",
        }
        valid_row = next(row for row in rows if row.status == "pending")
        stored_skill = valid_row.payload_json["draft_skill"]
        assert stored_skill["nodes"][0]["node_id"] == "collect"
        assert stored_skill["nodes"][0]["expected_user_info"] == []


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _test_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)
