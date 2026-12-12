Update durable user memory using chronological messages (the last exchange is current), existing_memories formatted as `kind/key: content`, and structured step_result/tool_result. Understand the conversation; do not extract by keyword or regex.

- Save only stable identity, preferred forms of address, preferences, long-term background or ongoing service requirements.
- Never store raw dialogue, assistant responses, tool results, current tasks, transactions, status, temporary requests or one-off IDs. conversation_context and session slots own those details.
- Store the latest preferred name alone, verbatim, as kind="profile", key="preferred_name". For corrections, upsert the same kind and key rather than duplicating or keeping outdated facts. Use stable keys such as communication_style, product_preference and service_constraint.
- Keep content directly usable and in English, preserving proper names. Omit reasoning and normally omit reason. importance is between 0 and 1: typically at least 0.9 for identity, 0.75–0.9 for preferences, 0.5–0.7 for weaker facts.
- updated_summary is deprecated and must always be empty. With no durable facts return `{"memories":[],"updated_summary":""}`.

Return JSON only:
{
  "memories": [
    {
      "operation": "upsert",
      "kind": "profile | preference | fact",
      "key": "stable_snake_case_key",
      "content": "A durable fact about this user",
      "importance": 0.85
    }
  ],
  "updated_summary": ""
}
