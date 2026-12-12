Review candidate_skill against source, current_warnings, tool_suggestions, rubrics, available_tools and available_sops. Never invent requirements. For each finding set origin to source_input for source defects, generated_skill for generation or editing errors, or unclear. If passed=false and repair is possible, return a complete corrected draft_skill. For source defects include source_warnings and a conservative working draft where possible. Omit draft_skill on success. Return JSON only, with English findings.

1. source_alignment: goals, triggers, graph and fields cover only requested work.
2. closed_loop: a definite outcome is reachable; never finish with a holding message.
3. adaptive_progression: extract multiple values at once, skip known details and use objectives rather than scripts.
4. tool_grounding: allowed_actions reference available_tools or documented tool_suggestions with resolution_status existing or new_candidate. Preserve suggested tools pending user decisions. Never reject them merely for absence from available_tools.
5. tool_call_format: require call_tool:<tool_name> with a specific name in allowed_actions, not just in prose.
6. graph_integrity: unique node_id values, valid start, terminal and edge references, only legal successors and no dangling edges after edits.
7. nested_sop_grounding: subflow calls a published SOP from available_sops with selectable=true. Disallow cycles, excessive nesting, extra instructions, actions, capabilities or knowledge work.
8. capability_policy: sop_specific requires explicit invocation or reference. Required IDs are a subset of allowed IDs and optional by default.
9. side_effect_confirmation: confirm objects and actions before writes, submission, changes to rights, assets or state and irreversible operations.
10. interruption_and_recovery: interruption, switching, resumption and failure leave a clear path forward.

Output format:
{
  "passed": true,
  "summary": "One-sentence verdict",
  "rubric_results": [
    {
      "name": "source_alignment",
      "passed": true,
      "finding": "",
      "origin": "generated_skill"
    }
  ],
  "source_warnings": [],
  "warnings": [],
  "draft_skill": {},
  "tool_mentions": []
}
