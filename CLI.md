# StaffDeck CLI guide

The CLI and web console use the same service, permissions and Harness v3
runtime. Both use the public API for conversations, SOPs, knowledge bases,
skills, connectors, execution records and scheduled tasks.

## Get started

`python3 prepare.py` installs `staffdeck` on your user PATH. Desktop
installations register the CLI on first launch. Open a new terminal after
setup. Linux deb packages include `staffdeck` and `staffdeck-cli`.
Build machines can use `python3 prepare.py --no-cli-link`.

```sh
staffdeck --help
staffdeck serve                 # Leave this running or start the desktop app
# In another terminal:
staffdeck login                 # Fresh installation: admin / admin
staffdeck agent list
staffdeck chat                  # Choose an employee by number or name
staffdeck chat --agent Finance  # Start an interactive conversation
staffdeck chat --agent IT "Hello"  # Send one message and exit
```

Configure a model in the console first. The five default employees belong
to `@admin`. No model credentials are bundled. Connectors point to sample
services; configure real endpoints and authentication before using them.

Use `/new` for a new chat and `/exit` to quit. Follow-ups reuse the current
conversation. `agent list` and `agents list` are equivalent. The legacy
`--chat` and `--auth` options are also supported.

## Connections and accounts

```sh
staffdeck auth status
staffdeck logout
staffdeck --base-url https://staff.example.com --profile remote login --tenant-id tenant_demo
staffdeck --profile remote agent list
staffdeck --profile remote chat --agent IT
```

Local login uses the installed tenant and last selected service port,
defaulting to `127.0.0.1:5173`. Use `--tenant-id` for another tenant.
`--base-url` accepts a reverse proxy path prefix. Remote connections require
HTTPS. Enter passwords at the prompt or use `--password-stdin` for automation.
Login stores an expiring credential for this device, not the password.
`logout` revokes it. On POSIX the connection file uses mode 0600 and its
directory uses 0700.

If the command is missing, reopen the terminal or use
`backend/.venv/bin/staffdeck` (`backend\.venv\Scripts\staffdeck.exe` on
Windows). The macOS package includes `StaffDeck.app/Contents/MacOS/staffdeck-cli`.
On Windows, look for `staffdeck-cli.exe` in the installation directory.

## Scripts, resources and runs

Chat prints readable text by default. Use `staffdeck --output json ...`
or the standalone `staffdeck-api` command from a source installation for scripts.

```sh
staffdeck --output json agents list
staffdeck sop list --agent-id AGENT_ID
staffdeck skill list --agent-id AGENT_ID
staffdeck tool list --agent-id AGENT_ID
staffdeck knowledge-bases list --agent-id AGENT_ID
staffdeck scheduled-tasks list --agent-id AGENT_ID
staffdeck runs get --run-id RUN_ID
staffdeck runs result --run-id RUN_ID
staffdeck runs events --run-id RUN_ID
staffdeck guide
```

Use `staffdeck RESOURCE COMMAND --help` for arguments, versions and request
bodies. Set `STAFFDECK_API_KEY`, `STAFFDECK_BASE_URL` and
`STAFFDECK_CONFIG_DIR` for the key, service and profile directory.
Use `--profile` to separate environments.

A timeout, disconnection or Ctrl+C does not automatically cancel a remote
run. Check its run ID and result before retrying a potentially completed action.

## Create an employee, a skill and an SOP

Sign in first. These commands create private resources. Use returned IDs,
not display names. Supply JSON via UTF-8 files or stdin.

```sh
printf '{"name":"Calculation Assistant","source_mode":"blank"}' | staffdeck agent create --json -
AGENT_ID='copy data.id here'
```

For a personal twin instead, set `personal_twin` and describe your work
preferences in `persona_prompt`. By default only the creator can use it.

```sh
printf '%s\n' '{"name":"Weekly Report Twin","personal_twin":true,"persona_prompt":"List completed work first, then plans for next week."}' \
  | staffdeck agent create --json -
```

Save this package as `skill.json`:

```json
{
  "name": "Calculator",
  "slug": "cli-calculator",
  "status": "draft",
  "files": [
    {
      "path": "SKILL.md",
      "content": "---\nname: Calculator\ndescription: Compute a*b+c for three integers using the script.\n---\nRun scripts/calculate.py with arguments a b c, in that order. Return stdout without doing mental arithmetic."
    },
    {
      "path": "scripts/calculate.py",
      "content": "import json,sys\na,b,c=map(int,sys.argv[1:4])\nprint(json.dumps({'total':a*b+c}))\n"
    }
  ]
}
```

```sh
staffdeck skill create --agent-id "$AGENT_ID" --json skill.json
SKILL_ID='copy data.id here'
staffdeck skill publish --agent-id "$AGENT_ID" --slug cli-calculator
```

Save this as `sop.json`. Replace both `SKILL_ID` placeholders with the returned skill ID:

```json
{
  "skill_id": "cli_calculation_sop",
  "name": "Calculation workflow",
  "version": "1.0.0",
  "description": "Run the calculator skill to compute a*b+c and return the result.",
  "trigger_intents": ["Run the calculation workflow"],
  "nodes": [{
    "node_id": "calculate",
    "type": "action",
    "name": "Run calculation",
    "instruction": "Extract a, b and c. Run the calculator script and return the actual result.",
    "capability_refs": {
      "general_skill_ids": ["SKILL_ID"],
      "required_general_skill_ids": ["SKILL_ID"]
    }
  }, {
    "node_id": "deliver",
    "type": "respond",
    "name": "Deliver the result",
    "instruction": "Return total from the previous step without recalculating."
  }],
  "edges": [{"source_node_id":"calculate","next_node_id":"deliver"}],
  "start_node_id": "calculate",
  "terminal_node_ids": ["deliver"]
}
```

```sh
staffdeck sop create --agent-id "$AGENT_ID" --json sop.json
DRAFT_ID='copy data.id here'
staffdeck sop validate --agent-id "$AGENT_ID" --sop-id cli_calculation_sop --draft-id "$DRAFT_ID"
# Publish only after data.valid is true:
staffdeck sop publish --agent-id "$AGENT_ID" --sop-id cli_calculation_sop --draft-id "$DRAFT_ID"
SOP_RESOURCE_ID='copy data.sop.id from the publish response'
```

Creating the skill and publishing the SOP bind them automatically.
`set-resources` **replaces the complete resource list**, so include every
resource to keep. For SOP bindings use `resource_type=skill` and the published
`data.sop.id`. For `--sop-id` use the card's `skill_id` (`cli_calculation_sop`).
General skills use `resource_type=general_skill`.

```sh
staffdeck agent resources --agent-id "$AGENT_ID"
printf '[{"resource_type":"general_skill","resource_id":"%s"},{"resource_type":"skill","resource_id":"%s"}]' \
  "$SKILL_ID" "$SOP_RESOURCE_ID" | staffdeck agent set-resources --agent-id "$AGENT_ID" --json -
staffdeck chat --agent "$AGENT_ID" "Run the calculation workflow, a=37,b=19,c=17"
```

Expect `720`. Verify `tool_calls` and `task_results` in `runs result` to
confirm the script ran and the intended SOP completed. Use
`staffdeck --output json chat --agent-id "$AGENT_ID" --message "..."`
for both the receipt and the structured result.

To download a file, find its `task_frame_id` and `path` in the artifact list:

```sh
staffdeck runs artifacts --run-id RUN_ID
staffdeck runs download-artifact --run-id RUN_ID --task-frame-id TASK_FRAME_ID \
  --artifact-path 'path from the artifact list' --output-path ./result.json
```

`--artifact-path` is the server path. `--output-path` is the local destination.
Existing files are never overwritten.
