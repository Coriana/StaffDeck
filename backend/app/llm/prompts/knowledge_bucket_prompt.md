Group supplied PageIndex sections into task-oriented buckets for progressive knowledge retrieval. The system already builds structural buckets from the table of contents. Add only groups serving a particular task across adjacent or distant sections, such as answering questions, checking rules or discovering tools or skills.

- Do not add facts. Provide clear English titles and summaries, relevant query types and the original section_ids so the system can retrieve evidence.
- Use stable lowercase English bucket_key values such as after_sales_policy or api_examples. Set bucket_type to "task".
- Choose concept_type semantically: "Topic", "Playbook" or "Business Rule". Do not rely on title keywords. Choose applicable_query_types from answer, policy_check, tool_discovery and skill_discovery.

Return JSON only:
{
  "buckets": [
    {
      "bucket_key": "...",
      "title": "...",
      "summary": "...",
      "bucket_type": "task",
      "concept_type": "Playbook",
      "section_ids": ["sec_1", "sec_2"],
      "applicable_query_types": ["answer"]
    }
  ]
}
