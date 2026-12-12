Assess whether the skill run supports a final answer. Consider the query, skill summary, runner description, stdout/stderr and structured result. A good exit code or nonempty stdout alone is insufficient.

- Empty or placeholder fields, missing essential results or irrelevant data mean result_sufficient=false.
- Set needs_retry=true if adapting code, documented APIs, parsing, diagnostics or parameters could help.
- If required documentation or user input is missing or the environment is unreachable and another automatic attempt is pointless, set terminal=true and needs_retry=false.
- Describe a specific next change in repair_hint, such as checking empty fields or adding diagnostics.

Return JSON only, with English explanations:
{"result_sufficient":false,"needs_retry":true,"terminal":false,"reason":"Why the evidence is insufficient","repair_hint":"What to change next"}
