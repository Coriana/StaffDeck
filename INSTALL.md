# Install and upgrade StaffDeck OSS

## Fresh source installation

Install Python 3.11 or later, npm and Node.js 22.19+ (22.x) or 24+.
The preparation script uses npm to run the pinned pnpm version. A global
pnpm installation and Corepack are optional.

```sh
git clone https://github.com/OpenBMB/StaffDeck.git
cd StaffDeck
python3 prepare.py
staffdeck serve
```

Open [the employee gallery](http://127.0.0.1:5173/workspace/gallery).
On a fresh installation, both the username and password are `admin`.
Configure a model in the console before chatting. The initial setup includes
IT, HR, Administration, Finance and Legal, with workflows, knowledge bases,
skills and sample connectors. Credentials, existing databases and chat history
are not distributed.

See [the CLI guide](CLI.md). For a background deployment, run
`backend/.venv/bin/python launch.py`. On Windows use `python prepare.py`
and `backend\.venv\Scripts\python.exe launch.py`.

## Upgrade an existing installation

Upgrades preserve accounts and passwords, employees, resource assignments,
SOP versions, knowledge bases, conversations, scheduled tasks and attachments.
Default employees are seeded once. An existing database is never reseeded.

1. Back up the complete data directory, `.env` and `APP_SECRET`. Services
   managed with `dev_up.sh` can keep running until preparation succeeds.
2. Update the source in place. StaffDeck recognizes `backend/.env` and
   `backend/skill_agent_loop.db`. Relative SQLite paths still resolve against
   the original backend directory regardless of the working directory.
3. Run `scripts/dev_up.sh --detach` (Windows: `scripts/dev_up.ps1 --detach`).
   This builds the console and prepares missing Harness v3 artifacts,
   dependencies and the local Python SDK. Existing engine builds are reused.
   If preparation fails, the old service keeps running. For `launch.py` or
   self-managed uvicorn, run `python3 prepare.py` first. Startup checks that
   existing model keys can be decrypted and creates a restricted SQLite
   backup under `backups/pre-upgrade-*.db` in the data directory.
4. Sign in with your existing credentials and verify employees, conversations,
   knowledge bases and scheduled tasks. Keep your existing password.

**First upgrade to the English edition:** `dev_up.sh` and `dev_up.ps1` reuse
a complete engine build. After updating the source, run
`python3 prepare.py --no-cli-link` (Windows: `python prepare.py --no-cli-link`)
once before restarting with either script. This rebuilds the bundled English
runtime. Updating [existing starter content](#translate-existing-starter-content)
is a separate, optional step.

Desktop installations reuse their original data directory:

| Platform | Default directory |
| --- | --- |
| macOS | `~/Library/Application Support/StaffDeck` |
| Windows | `%APPDATA%\StaffDeck` |
| Linux | `~/.local/share/StaffDeck` |

Setting `ULTRARAG_DATA_DIR` explicitly isolates an instance from other
source directories. For data elsewhere, set the original `DATABASE_URL`
and `APP_SECRET` and keep the attachments and working directories. If the
database is ambiguous or keys do not match, the upgrade stops rather than
creating a replacement database.

Existing installations that used the historical default key retain it for
decryption. New installations generate random signing material locally in
a restricted binary file. Keep `.installation-seed` private and intact.
Legacy `installation-secrets.json` is still readable. New installations do
not copy an external `APP_SECRET` or initial password to JSON. Preserve the
environment configuration that supplied them.

The default tenant is `tenant_demo`. For a custom tenant, set
`installation.tenant_id` in `distribution/manifest.json` to the original
value and rerun `prepare.py` to synchronize the console and CLI. Keep
existing tenant and user IDs in the database.

To roll back, stop the new version, restore the pre-upgrade database,
configuration and keys, then start the matching older version. Never run
two versions against the same database at once. Migration leaves attachment
files in place.

### Translate existing starter content

Fresh installations already use English. To translate unchanged built-ins from
the previous OSS release, stop StaffDeck and run these commands from a source
checkout. Substitute the path to the existing SQLite database.

```sh
backend/.venv/bin/python scripts/translate_starters.py /path/to/staffdeck.db
backend/.venv/bin/python scripts/translate_starters.py /path/to/staffdeck.db --apply
```

The first command previews the changes. `eligible` lists matching originals,
`current` lists English resources and `skipped` identifies missing, conflicting
or customized resources. Each SOP and each knowledge base is checked together
with its versions and related records. Only installations initialized by the
OSS distribution are supported. Use `--tenant ID` for a different tenant.
After a restart, the installation may also contain a shared resource profile
and a default knowledge base. The preview includes them when present. The
default base and its initial version must both have the original labels.

`team_sessions` lists conversations with a recognized, automatically generated
team title. Only the label around the team or task name is translated. Custom
titles, personal chats and message contents are preserved. The normal schema
upgrade records the type of each team conversation independently of its title.
`summary_prefixes` lists the original conversation summary labels that will
be updated in Runtime settings. A custom label is preserved independently of
the other label.

`--apply` creates a timestamped SQLite backup beside the database and updates
eligible groups in one transaction. Save the reported backup path. To roll
back before resuming service, restore that backup to the original database
path with SQLite's `.restore` command. Restart StaffDeck and verify the gallery.

### Troubleshooting: Harness v3 engine not built

`harness-engine/apps/cli/lib/bin.js missing` means the runtime build is
incomplete. This generated entry point is absent from Git and source
archives. Pulling source or installing Python packages alone does not
generate it. The current `scripts/dev_up.sh --detach` handles preparation.
For older scripts or self-managed services:

```sh
cd /path/to/StaffDeck
node --version
python3 prepare.py --no-cli-link
test -f harness-engine/apps/cli/lib/bin.js
backend/.venv/bin/python launch.py
```

`prepare.py` builds the console and runtime and installs the local SDK.
It does not initialize or reset the business database. Resolve preparation
errors before restarting. If the error names another engine directory,
check `HARNESS_V3_ROOT`.

## Docker

```sh
docker compose up --build -d
```

The default port is 5173 on localhost. Preserve the `staffdeck-data` named
volume and original keys across upgrades. `docker compose down -v` deletes
the volume. The source tree's `packaging/RELEASE.md` covers signing,
notarization and publication.
