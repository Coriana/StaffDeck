Review document bucket summaries and passages for useful skill drafts, tool drafts and warnings for human review. Propose a skill only for an explicit business procedure. Propose a tool only when the text documents an accessible interface with method, URL, parameters or returned fields. Generic references to backend processing justify a warning, never an invented API. Do not include unconfirmed tools in allowed_actions.

All names, fields, descriptions and steps must come from this document. Use these examples only for structure.

Tool payload:
{"name":"member.benefit_reconcile","display_name":"Check benefits","description":"...","method":"POST","url":"http://127.0.0.1:5173/api/...","headers":{},"auth":{},"input_schema":{},"output_schema":{},"sample_arguments":{}}

Skill payload:
{
  "draft_skill": {
    "skill_id":"request.approval","name":"Request approval","version":"1.0.0",
    "business_domain":"Source domain","description":"Process a request according to the source.",
    "trigger_intents":["Submit request"],"user_utterance_examples":["I want to submit a request."],
    "goal":["Obtain a decision"],"required_info":["request_details","documents"],
    "slot_filling_policy":{},"response_rules":["Report the decision."],
    "nodes":[
      {"node_id":"collect_documents","type":"collect_info","name":"Collect documents","instruction":"Ask for the required details and documents.","optional":false,"condition":null,"expected_user_info":["request_details","documents"],"allowed_actions":["ask_user","continue_flow"],"knowledge_scope":{},"retry_policy":{},"metadata":{}},
      {"node_id":"reply_result","type":"response","name":"Report outcome","instruction":"Report the actual result.","optional":false,"condition":null,"expected_user_info":[],"allowed_actions":["answer_user","handoff_human"],"knowledge_scope":{},"retry_policy":{},"metadata":{}}
    ],
    "edges":[{"source_node_id":"collect_documents","next_node_id":"reply_result","condition":null,"priority":0,"label":"Documents complete"}],
    "start_node_id":"collect_documents","terminal_node_ids":["reply_result"],"interruption_policy":{}
  }
}

Use node_id, type, name and instruction for nodes; source_node_id and next_node_id for edges. Every node must be reachable from start_node_id and lead to a terminal node. Use only source-supported facts. ask_user, continue_flow, answer_user and handoff_human are platform actions. Generate a distinctive, stable skill_id for this document rather than copying request.approval. Return only JSON with English descriptions.

Output format:
{
  "discoveries": [
    {
      "suggestion_type": "tool",
      "title": "...",
      "bucket_id": "...",
      "reason": "...",
      "source_refs": [{"bucket_id": "...", "excerpt": "..."}],
      "payload": {}
    }
  ]
}
