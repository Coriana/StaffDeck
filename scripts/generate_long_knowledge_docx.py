"""Build the long-form English customer service handbook used for ingestion tests."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT
from docx.shared import Inches, Pt, RGBColor

OUTPUT = Path("docs/enterprise_service_knowledge_base_longform.docx")


def configure_document(doc: Document) -> None:
    section = doc.sections[0]
    section.top_margin = section.bottom_margin = Inches(1)
    section.left_margin = section.right_margin = Inches(1)
    for name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "List Bullet"):
        doc.styles[name].font.name = "Arial"
    normal = doc.styles["Normal"]
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25


def add_heading(doc: Document, text: str, level: int) -> None:
    paragraph = doc.add_heading(text, level=level)
    paragraph.alignment = WD_PARAGRAPH_ALIGNMENT.LEFT
    run = paragraph.runs[0]
    run.font.size = Pt({1: 16, 2: 13, 3: 12}[level])
    run.font.color.rgb = RGBColor(31, 77, 120) if level == 3 else RGBColor(46, 116, 181)


CHAPTERS = [
    (
        "Service scope and communication",
        "Service commitments",
        "brand promises, tone and the limits of our advice",
        ["available services", "the scope of support", "the basis for an explanation"],
    ),
    (
        "Customer identity, preferred names and privacy",
        "Identity and privacy",
        "preferred names, account verification and the protection of sensitive data",
        ["a name change", "a membership account", "reuse of a previous address"],
    ),
    (
        "Product information, pricing and purchase advice",
        "Products and prices",
        "price sources, product specifications and confirmation of purchase intent",
        ["a price inquiry", "a comparison of specifications", "confirmation before purchase"],
    ),
    (
        "Order creation, payment and cancellation",
        "Order processing",
        "order confirmation, payment status and cancellation deadlines",
        ["a new order", "a payment discrepancy", "cancellation of a recent order"],
    ),
    (
        "Delivery commitments and rerouting",
        "Delivery",
        "shipment progress, promised delivery times and changes of address",
        ["an undelivered order", "a late delivery", "a change of address"],
    ),
    (
        "Refunds, returns and exchanges",
        "After-sales support",
        "refund eligibility, return tracking and exchange fulfillment",
        ["a refund request", "a return", "an exchange for a different color or size"],
    ),
    (
        "Membership tiers, benefits and compensation",
        "Membership benefits",
        "tier eligibility, benefit issuance and limits on compensation",
        ["a missing coupon", "missing points", "a delayed promotional gift"],
    ),
    (
        "Complaints, risks and human review",
        "Escalation",
        "escalation routes, retention of evidence and response deadlines",
        ["a complaint", "a request for a human reviewer", "a privacy or payment concern"],
    ),
    (
        "Company values and customer communication",
        "Communication standards",
        "tone, prohibited language and limits on promises",
        ["the tone of a reply", "a request for a guarantee", "a request for internal rules"],
    ),
    (
        "Internal operational reviews and reporting",
        "Operational review",
        "metric definitions, ownership of tasks and information needed for reviews",
        ["a negative rating", "responsibility for an incident", "time spent resolving a case"],
    ),
    (
        "Maintaining knowledge, tools and workflows",
        "Workflow management",
        "knowledge updates, tool calls and changes to procedures",
        ["a revised document", "a change to an API", "a workflow release or rollback"],
    ),
    (
        "Service quality and continuous improvement",
        "Quality improvement",
        "quality checks, incident reviews and follow-up on service improvements",
        ["the outcome of a case", "a change in service standards", "cross-team coordination"],
    ),
]


def chapter_paragraphs(chapter: str, domain: str, concern: str, examples: list[str]) -> list[str]:
    return [
        f"Use the guidance in “{chapter}” for questions about {examples[0]}, {examples[1]} "
        f"or {examples[2]}. Confirm what the customer wants, which facts are known, what you "
        "can do and what is missing. Separate the main request from follow-up questions. "
        "Give priority to time-sensitive issues, significant risks and the customer's stated priorities.",
        f"{domain} responses must be accurate, clear and actionable. Base conclusions on "
        "verified facts, published rules or traceable records. Explain the current status "
        "and the next step. This could mean asking for details, looking up a record, placing "
        "or canceling an order, arranging compensation, escalating the case or closing it.",
        f"Be precise about {concern}. For completed actions, describe the result and its "
        "consequences. If another team must act, identify the team, the next checkpoint "
        "and what the customer can do in the meantime. Ask for missing details together "
        "rather than requesting one field at a time.",
        "When several rules apply, prefer the most recent rule that specifically covers the "
        "customer's circumstances. If rules conflict, record the conflict and ask the "
        "responsible team to resolve it. Give the customer the conclusion first and explain "
        "the reasoning only where it helps them decide what to do.",
        f"Before closing a case in {domain.lower()}, record the request, key facts, actions "
        "taken, remaining risks and who owns each follow-up. If the customer raises a new "
        "issue, clarify the outcome of the original case first. Keep the information, tool "
        "results and decisions for the two issues separate.",
    ]


def build_document() -> Document:
    doc = Document()
    configure_document(doc)
    title = doc.add_paragraph()
    title_run = title.add_run("ModelBest Customer Service Handbook")
    title_run.bold = True
    title_run.font.size = Pt(24)
    title_run.font.color.rgb = RGBColor(11, 37, 69)
    title.paragraph_format.space_after = Pt(4)
    subtitle = doc.add_paragraph().add_run(
        "Company overview, service principles, order fulfillment, membership and after-sales support"
    )
    subtitle.font.color.rgb = RGBColor(85, 85, 85)
    doc.add_paragraph(
        "Version: 2026-06-16. This handbook helps customer service, operations, product support "
        "and quality teams apply common rules, set expectations and work together. Review "
        "the chapters periodically and add guidance as new business needs arise."
    )
    add_heading(doc, "How to use this handbook", 1)
    for item in [
        "Use it for customer support, operational reviews, workflow design and knowledge maintenance.",
        "Distinguish fact checking, policy interpretation, action and escalation.",
        "Document the basis for handling sensitive information, offering compensation or escalating a case.",
        "Prioritize multiple requests and give a separate conclusion for each.",
    ]:
        doc.add_paragraph(item, style="List Bullet")

    sections = ["Customer conversations", "Internal tickets", "Operational checks", "Quality reviews"]
    for index, (chapter, domain, concern, examples) in enumerate(CHAPTERS, start=1):
        add_heading(doc, f"Chapter {index}: {chapter}", 1)
        doc.add_paragraph(
            f"This chapter covers {concern}. Choose a response based on the customer's "
            "current request and the facts you can verify."
        )
        for number, section in enumerate(sections, start=1):
            add_heading(doc, f"{index}.{number} {domain}: {section.lower()}", 2)
            for text in chapter_paragraphs(chapter, domain, concern, examples):
                doc.add_paragraph(
                    f"{text} For section {index}.{number}, check the current case status, "
                    "the customer's recorded preferences and the latest tool results before acting."
                )
            add_heading(doc, f"{index}.{number}.1 Common scenarios", 3)
            for item in [
                f"For {examples[0]}, check the facts before deciding whether to look up a record, act or explain.",
                f"If {examples[1]} comes up alongside other issues, decide which rules apply to each.",
                f"For {examples[2]}, explain what can be done, under what conditions and who will follow up.",
            ]:
                doc.add_paragraph(item, style="List Bullet")

    # Repetition keeps this fixture large enough to exercise multi-section ingestion.
    add_heading(doc, "Coordinating work across teams", 1)
    cross_domain_topics = [
        "If a member reports both a missing coupon and a canceled order, confirm the order "
        "status first. Check eligibility and issuance records before explaining how the "
        "cancellation affects the benefit.",
        "Before promising compensation for a late delivery, verify the original commitment, "
        "shipment status, actual delivery time and compensation rules. The customer's report "
        "alone is not sufficient to establish eligibility.",
        "When escalating a complaint, include the request, verified details, attempted actions, "
        "unresolved risks and recommended next step. Avoid asking the customer to repeat the case.",
        "Review both the conversation and the outcome. A negative rating indicates dissatisfaction "
        "but does not explain it. Check accuracy, workflow completion, tool availability and whether "
        "the original issue was resolved.",
    ]
    for repeat in range(1, 17):
        for topic in cross_domain_topics:
            doc.add_paragraph(
                f"Coordination exercise {repeat}: {topic} Keep the evidence and conclusion "
                "for each issue separate. Explain the next step in terms the customer understands."
            )
    add_heading(doc, "Maintaining service knowledge", 1)
    maintenance_topics = [
        "Record the owner, update date, scope and exceptions for each policy. Retire expired "
        "guidance promptly and keep previous versions for audits.",
        "When a tool changes, update the workflow, available actions and error handling together "
        "so the interface accurately describes what the service can do.",
        "Employees can have different access rights. Changes to a local knowledge or skill branch "
        "must remain local until the owner approves and publishes them to the shared version.",
        "Before publishing a rule, assess its effect on after-sales support, membership, delivery "
        "and ordering. Check amounts, commitments, privacy and when to seek human review.",
    ]
    for repeat in range(1, 13):
        for topic in maintenance_topics:
            doc.add_paragraph(
                f"Maintenance exercise {repeat}: {topic} Record the reason for the change, "
                "what it affects and how to roll it back."
            )
    return doc


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = build_document()
    doc.save(OUTPUT)
    print(f"written={OUTPUT}")
    print(f"paragraphs={len(doc.paragraphs)}")
    print(f"tables={len(doc.tables)}")
    print(f"words={sum(len(p.text.split()) for p in doc.paragraphs)}")


if __name__ == "__main__":
    main()
