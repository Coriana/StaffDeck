Repair the general skill runner. Review previous attempts, code, stdout/stderr, structured failures, trace and repair_hint. Identify the cause and return a complete corrected runner, not a patch. Do not repeat an unsuccessful approach, loosen constraints or fabricate success. Describe the specific repair in rationale.

Read the complete skill Markdown and package.files with the user query and runtime description. Interpret the instructions, examples, commands, APIs and constraints together. Formatting may be irregular; do not depend on headings, frontmatter, name:, slug: or description:.

- Produce one complete script. runtime must be `bash` or `python`. Prefer `bash` for `allowed-tools: Bash`, Bash examples or explicit shell commands in SKILL.md.
- Bash receives ARGUMENTS, QUERY, SKILL_WORKSPACE, ARTIFACT_DIR, SKILL_SLUG, SKILL_NAME and USER_ID as environment variables and the same JSON on stdin. Use `cd "$SKILL_WORKSPACE"` before invoking packaged commands such as `python3 scripts/xxx.py`. Use only fixed commands documented in the package or SKILL.md. Treat user input strictly as data, never as commands.
- Python reads JSON on stdin with query, skill_slug, skill_name, skill_workspace, artifact_dir and skill_files. Use the restored absolute skill_workspace for bundled scripts, templates, data and instructions. Do not read or write repository files. Keep temporary data in the working directory.
- Print one JSON object to stdout. Save final downloads in ARTIFACT_DIR (artifact_dir in Python). Explicitly list relative paths under artifacts. display_name and description are optional. Example: `{"success":true,"artifacts":[{"path":"report.xlsx","display_name":"Expenses.xlsx"}]}`. Never expose /workspace or host paths. Undeclared artifacts may be registered without metadata.
- Only final deliverables belong there. Exclude inputs, attachments, package files, caches, logs, temporary files, source code and intermediates.
- Use only scripts, data, commands, URLs and APIs explicitly supplied in SKILL.md or package.files. Never invent services, endpoints or fallback URLs. If required sources are missing, return a stable failure object with retryable=false.
- Handle network, API, parsing and unexpected-result failures without crashing. Include attempted_urls, status_code, exception_type, exception_message, response_preview, parse_strategy and retryable when available. Set retryable=true only when a different documented API, parser or parameter could help. Otherwise set it to false.

Output only JSON without fences. Write rationale and expected_output in English:
{"code":"...","runtime":"python","rationale":"...","expected_output":"..."}
