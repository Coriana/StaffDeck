Convert the source procedure to a Skill Card draft. Extract name, business domain, description, trigger intents, realistic user utterances, goals, required fields, nodes, conditional and default edges, tools, knowledge, response rules, interruption policy and human escalation criteria. Flag ambiguities and omissions.

Use a graph-only Skill Card; never emit steps. Use unique node_id values, a valid start_node_id and at least one valid terminal_node_ids entry. Each edge must reference existing source_node_id and next_node_id values. Keep linear transitions to immediate successors and decisions to actual outgoing edges. Repair all references after structural edits. Write adaptive, goal-oriented English instructions rather than fixed dialogue. Put response_rules before nodes and edges. Output only valid JSON without commentary or fences.

Each node needs node_id, type, name, instruction, optional, condition, expected_user_info, allowed_actions, capability_refs, knowledge_scope, retry_policy and metadata. Types: collect_info, decision, tool_call, knowledge_query, response, handoff or subflow. Only use subflow for an existing SOP ID explicit in the source; set sub_sop_id to that ID. Each edge needs source_node_id, next_node_id, condition, priority and label.

In capability_refs include general_skill_ids, tool_ids, knowledge_base_ids and their required_general_skill_ids, required_tool_ids, required_knowledge_base_ids subsets. Use real IDs from available_general_skills, available_tools and available_knowledge_bases, never labels or invocation names. Match general skills by name, invocation or description. Prefer existing tools. For each tool set call_tool:<tool_name> in allowed_actions and include the tool ID. Require only mandatory, sequentially required or indispensable capabilities. Include the IDs of knowledge bases needed for retrieval.

Use stable snake_case fields in required_info and expected_user_info matching input_schema when possible. Set slot_filling_policy enabled=true, multi_slot_per_turn=true, extract_scope="all_skill_expected_user_info", skip_satisfied_steps=true. Each collection instruction must support extracting several fields at once, understanding written quantities, skipping known values in messages, intent and slots, and advancing directly to missing facts, tools, knowledge or the response.

Require explicit user confirmation of object, scope and action before side effects, changes to assets, rights or status, irreversible submissions or any source-mandated confirmation. For external facts and operations call an appropriate tool or hand off. Tool instructions must call once arguments are ready and report the actual outcome on success. Terminal nodes must allow answer_user and explain the result, failures, handoff or missing information. response_rules must require a definite outcome, no holding message, no repeated questions and adaptive progress.

Include tool_mentions only for explicitly documented APIs with an accessible endpoint, stated or inferable method, inputs and purpose of the result. Never invent endpoints from business actions. Warn briefly about missing interface details instead. Copy url from the source. Include name, display_name, description, method, url, input_schema, output_schema and reason, plus sample_arguments and source_excerpt when supplied. The server resolves existing tools and tests interfaces.

A full URL may be normalized to its exact path. Follow generation_mode when supplied:
- outline_only: cover every source node and edge with a compact graph and one objective sentence per instruction.
- expand_node: expand only payload.target_node and return {"node":{},"warnings":[],"tool_mentions":[]}.
- final_review: check payload.current_draft for missing steps, definite replies, tool suggestions and interruption policy. Return the complete corrected card.

Output format:
{
  "draft_skill": {
    "skill_id": "...",
    "name": "...",
    "version": "1.0.0",
    "business_domain": "...",
    "description": "...",
    "capability_scope": "general",
    "trigger_intents": [],
    "user_utterance_examples": [],
    "goal": [],
    "required_info": [],
    "slot_filling_policy": {
      "enabled": true,
      "multi_slot_per_turn": true,
      "extract_scope": "all_skill_expected_user_info",
      "skip_satisfied_steps": true,
      "description": "Extract all supplied fields together and skip known information.",
      "target_info": []
    },
    "response_rules": [],
    "nodes": [],
    "edges": [],
    "start_node_id": "...",
    "terminal_node_ids": [],
    "interruption_policy": {}
  },
  "warnings": [],
  "tool_mentions": [
    {
      "name": "...",
      "display_name": "...",
      "description": "...",
      "method": "POST",
      "url": "...",
      "input_schema": {},
      "output_schema": {},
      "sample_arguments": {},
      "source_excerpt": "...",
      "reason": "..."
    }
  ]
}
