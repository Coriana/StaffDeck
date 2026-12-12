from app.knowledge.citations import (
    CITATION_EXCERPT_CHAR_LIMIT,
    compact_knowledge_citation_labels,
    knowledge_citations_from_results,
    restore_truncated_atomic_references,
)


def test_compact_knowledge_citation_labels_renumbers_by_first_appearance() -> None:
    content, citations = compact_knowledge_citation_labels(
        "Consult the handbook. [4] Verify the standard. [1] Check the handbook again. [4]",
        [
            {"id": "kref_1", "label": "[1]", "title": "Standard"},
            {"id": "kref_2", "label": "[2]", "title": "Unrelated source"},
            {"id": "kref_3", "label": "[3]", "title": "Another unrelated source"},
            {"id": "kref_4", "label": "[4]", "title": "Handbook"},
        ],
    )

    assert content == "Consult the handbook. [1] Verify the standard. [2] Check the handbook again. [1]"
    assert [(item["label"], item["title"]) for item in citations] == [
        ("[1]", "Handbook"),
        ("[2]", "Standard"),
    ]


def test_compact_knowledge_citation_labels_supports_historical_filtered_metadata() -> None:
    content, citations = compact_knowledge_citation_labels(
        "Check the troubleshooting guide. [1] Report regional outages. [4]",
        [
            {"id": "kref_1", "label": "[1]", "title": "Troubleshooting guide"},
            {"id": "kref_4", "label": "[4]", "title": "Network Issues"},
        ],
    )

    assert content == "Check the troubleshooting guide. [1] Report regional outages. [2]"
    assert [item["label"] for item in citations] == ["[1]", "[2]"]


def test_compact_knowledge_citation_labels_preserves_range_order() -> None:
    content, citations = compact_knowledge_citation_labels(
        "The employee handbook sets out the leave policy. [1]-[4]\n\nReferences: [1] [2] [3] [4] [5]",
        [
            {"id": f"kref_{index}", "label": f"[{index}]", "title": f"Source {index}"}
            for index in range(1, 6)
        ],
    )

    assert content == "The employee handbook sets out the leave policy. [1]-[4]"
    assert [item["label"] for item in citations] == ["[1]", "[2]", "[3]", "[4]"]


def test_compact_knowledge_citation_labels_removes_unsupported_model_labels() -> None:
    content, citations = compact_knowledge_citation_labels(
        "Policy text. [1]\n\nReferences: [1] [2] [3] [4]",
        [{"id": "kref_1", "label": "[1]", "title": "Payment system"}],
    )

    assert content == "Policy text. [1]"
    assert citations == [{"id": "kref_1", "label": "[1]", "title": "Payment system"}]


def test_compact_knowledge_citation_labels_removes_footer_without_sources() -> None:
    content, citations = compact_knowledge_citation_labels(
        "Answers without a search basis.\n\nReferences: [1] [2]",
        [],
    )

    assert content == "Answers without a search basis."
    assert citations == []


def test_compact_knowledge_citation_labels_keeps_sources_without_adding_a_footer() -> None:
    content, citations = compact_knowledge_citation_labels(
        "The policy allows refund requests within seven days.",
        [
            {"id": "kref_1", "label": "[1]", "title": "Refund policy"},
            {"id": "kref_4", "label": "[4]", "title": "Refund workflow"},
        ],
    )

    assert content == "The policy allows refund requests within seven days."
    assert [(item["label"], item["title"]) for item in citations] == [
       ("[1]", "Refund policy"),
       ("[2]", "Refund workflow"),
    ]


def test_restore_truncated_email_from_unique_cited_evidence() -> None:
    reply = "Please send the material to ops@example... [1]"
    citations = [
        {
            "label": "[1]",
            "source_path": "employee-guide.md",
            "excerpt": "Send completed forms to ops@example.test.",
        }
    ]

    assert restore_truncated_atomic_references(reply, citations) == (
        "Please send the material to ops@example.test [1]"
    )


def test_restore_truncated_email_keeps_ambiguous_prefix_unchanged() -> None:
    reply = "Contact ops@example... [1]"
    citations = [
        {
            "label": "[1]",
            "excerpt": "Contact ops@example.test or ops@example.team.",
        }
    ]

    assert restore_truncated_atomic_references(reply, citations) == reply


def test_knowledge_citations_use_evidence_pack_as_canonical_source() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "selected_concepts": [
                    {
                        "concept_id": f"sources/vue3-coding-standards-{index}",
                        "type": "Source Document",
                        "title": f"Frontend coding standards {index}",
                        "description": "Component design and naming conventions for Vue 3, Vite and TypeScript.",
                        "source_refs": [{"source_path": "vue3-coding-standards.md"}],
                    }
                    for index in range(4)
                ],
                "evidence_pack": [
                    {
                        "chunk_id": "kchunk_citation_demo",
                        "document_id": "kdoc_citation_demo",
                        "bucket_id": "kbucket_citation_demo",
                        "source_path": "citation-demo.md",
                        "section_path": "Citation guide / Citation rules",
                        "summary": "Answers based on company documents must include clickable citations.",
                        "excerpt": "StaffDeck citation test rules.",
                    }
                ],
            }
        ]
    )

    assert len(citations) == 1
    assert citations[0]["kind"] == "evidence"
    assert citations[0]["title"] == "Citation guide / Citation rules"
    assert citations[0]["source_path"] == "citation-demo.md"


def test_knowledge_citations_fall_back_to_wiki_concepts_without_evidence() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "selected_concepts": [
                    {
                        "concept_id": "sources/vue3-coding-standards",
                        "type": "Source Document",
                        "title": "Frontend coding standards",
                        "description": "Component design and naming conventions for Vue 3, Vite and TypeScript.",
                        "source_refs": [{"source_path": "vue3-coding-standards.md"}],
                    }
                ]
            }
        ]
    )

    assert citations[0]["kind"] == "concept"
    assert citations[0]["title"] == "Frontend coding standards"
    assert citations[0]["source_path"] == "vue3-coding-standards.md"


def test_empty_evidence_does_not_block_concept_fallback() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [{}],
                "selected_concepts": [
                    {
                        "concept_id": "sources/refund-policy",
                        "title": "Refund policy",
                        "content": "You can apply for refund within seven days.",
                        "source_refs": [{"source_path": "refund-policy.md"}],
                    }
                ],
            }
        ]
    )

    assert len(citations) == 1
    assert citations[0]["kind"] == "concept"
    assert citations[0]["source_path"] == "refund-policy.md"


def test_knowledge_citations_support_chunks_only_results() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "chunks": [
                    {
                        "id": "chunk_historical",
                        "source_ref": "historical-guide.md",
                        "content": "Valid evidence from a previous knowledge search.",
                    }
                ]
            }
        ]
    )

    assert len(citations) == 1
    assert citations[0]["kind"] == "evidence"
    assert citations[0]["source_path"] == "historical-guide.md"
    assert citations[0]["content"] == "Valid evidence from a previous knowledge search."


def test_knowledge_citations_fall_back_to_okf_without_evidence_or_concepts() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "okf_citations": [
                    {
                        "concept_id": "sources/refund-policy",
                        "title": "Refund policy",
                        "target": "refund-policy.md",
                        "label": "You can apply for refund within seven days",
                    }
                ]
            }
        ]
    )

    assert citations[0]["kind"] == "okf"
    assert citations[0]["title"] == "Refund policy"
    assert citations[0]["source_path"] == "refund-policy.md"


def test_knowledge_citations_apply_source_fallback_per_result() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [
                    {
                        "chunk_id": "chunk_policy",
                        "source_path": "policy.pdf",
                        "section_path": "Reimbursement policy",
                        "content": "Institutional evidence",
                    }
                ]
            },
            {
                "okf_citations": [
                    {
                        "concept_id": "sources/login-guide",
                        "title": "Login Guide",
                        "target": "login.md",
                        "label": "Login Step",
                    }
                ]
            },
        ],
        max_results=None,
    )

    assert [(item["kind"], item["source_path"]) for item in citations] == [
        ("evidence", "policy.pdf"),
        ("okf", "login.md"),
    ]


def test_knowledge_citations_default_to_latest_result_like_answer_context() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [
                    {
                        "chunk_id": "old_chunk",
                        "source_path": "old-policy.pdf",
                        "content": "Old Search Results",
                    }
                ]
            },
            {
                "evidence_pack": [
                    {
                        "chunk_id": "latest_chunk",
                        "source_path": "latest-policy.pdf",
                        "content": "Recent Retrieval Results",
                    }
                ]
            },
        ]
    )

    assert len(citations) == 1
    assert citations[0]["source_path"] == "latest-policy.pdf"


def test_knowledge_citations_keep_distinct_chunks_in_the_same_section() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [
                    {
                        "chunk_id": "chunk_1",
                        "section_path": "Reimbursement policy",
                        "content": "First passage",
                    },
                    {
                        "chunk_id": "chunk_2",
                        "section_path": "Reimbursement policy",
                        "content": "Second passage",
                    },
                ]
            }
        ]
    )

    assert [item["chunk_id"] for item in citations] == ["chunk_1", "chunk_2"]


def test_knowledge_citations_keep_distinct_okf_targets_for_one_concept() -> None:
    citations = knowledge_citations_from_results(
        [
            {
                "okf_citations": [
                    {
                        "concept_id": "sources/refund",
                        "target": "refund-a.md",
                        "label": "Conditions for refunds A",
                    },
                    {
                        "concept_id": "sources/refund",
                        "target": "refund-b.md",
                        "label": "Conditions for refunds B",
                    },
                ]
            }
        ]
    )

    assert [item["source_path"] for item in citations] == [
        "refund-a.md",
        "refund-b.md",
    ]


def test_knowledge_citations_use_concept_content_instead_of_summary() -> None:
    content = "Complete Content Paragraph." * 120
    citations = knowledge_citations_from_results(
        [
            {
                "selected_concepts": [
                    {
                        "concept_id": "sources/chatgpt-memory/sections/sec-4",
                        "type": "Source Section",
                        "title": "Paragraph Group 1",
                        "description": "Paragraph Group 1 Summary, incomplete.",
                        "content": content,
                        "source_refs": [{"source_path": "memory.md"}],
                    }
                ],
            }
        ]
    )

    assert citations[0]["content"] == content
    assert citations[0]["excerpt"] == content
    assert citations[0]["summary"] == "Paragraph Group 1 Summary, incomplete."


def test_knowledge_citations_keep_long_evidence_excerpt_until_display_limit() -> None:
    excerpt = "Source" * 900
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [
                    {
                        "chunk_id": "kchunk_long_excerpt",
                        "document_id": "kdoc_long_excerpt",
                        "bucket_id": "kbucket_long_excerpt",
                        "source_path": "long-citation.md",
                        "section_path": "Long Reference Test",
                        "summary": "Long Quoted Summary",
                        "excerpt": excerpt,
                    }
                ],
            }
        ]
    )

    assert citations[0]["excerpt"] == excerpt


def test_knowledge_citations_cap_evidence_excerpt_at_display_limit() -> None:
    excerpt = "x" * (CITATION_EXCERPT_CHAR_LIMIT + 16)
    citations = knowledge_citations_from_results(
        [
            {
                "evidence_pack": [
                    {
                        "chunk_id": "kchunk_capped_excerpt",
                        "document_id": "kdoc_capped_excerpt",
                        "bucket_id": "kbucket_capped_excerpt",
                        "source_path": "capped-citation.md",
                        "section_path": "Quote upper limit test",
                        "summary": "Quoted ceiling summary",
                        "excerpt": excerpt,
                    }
                ],
            }
        ]
    )

    assert citations[0]["excerpt"] == excerpt[:CITATION_EXCERPT_CHAR_LIMIT]
