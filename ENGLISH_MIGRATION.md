# StaffDeck English edition: migration and improvement plan

English is the only built-in language in the StaffDeck console, starter content, service, CLI, documentation and bundled Harness runtime. **Fresh installations need no translation step.** Existing installations keep their data when the application is upgraded. Follow [Translate existing starter content](INSTALL.md#translate-existing-starter-content) to preview and apply the optional SQLite update.

## What changed

- The console renders English directly, including forms, help, status messages, accessible labels and error states. A saved locale or browser language does not select a different interface. Dates and numbers use US English conventions; business currencies, time zones and policy limits are unchanged.
- Model instructions request English responses, summaries, titles and generated documents. The service preserves user text, quoted sources, uploaded files, proper names and externally supplied values. Unicode parsing and provider-defined input keys still work. Third-party services and models control their own responses.
- [Starter profiles](backend/app/db/staffdeck_seed.py) and [distribution defaults](backend/src/staffdeck_harness/distribution/defaults.py) resolve resources by manifest key and fixture ID. During the audit, renaming Finance dropped its binding count from 11 to zero. The [installation regression](backend/tests/test_oss_install_defaults.py) now checks that a display-name change preserves the resource graph.
- Team session access and navigation use a stored conversation kind. Legacy generated titles are recognized by template, with the original team or task name preserved. New integrations should use structured fields and error codes rather than parsing translated text.
- The standard and expanded galleries include English SOPs, skill packages, tools, policy documents, indexes, concepts and citations. Concept links are resolved within their source document. The separate [API skills](skills/) and `skills.zip` are checked for byte-for-byte consistency by the [source packager](packaging/source_release.py).
- The [bundled Harness edition](harness-engine/.agents/notes/implemented/architecture/2026-12-12-staffdeck-english.md) owns typed UI keys in English. It ships one manual per topic, with English examples and screenshots. Tool and extension protocols remain compatible.

## Existing installations

For a source upgrade, run `python3 prepare.py --no-cli-link` after updating the checkout. This rebuilds the English engine even when the development launcher finds a complete older build. See the [upgrade guide](docs/upgrade-guide.md) for restart instructions.

The [upgrade utility](scripts/translate_starters.py) compares the current installation with [fingerprints of the original defaults](scripts/starter_fingerprints.json). It treats a knowledge base or SOP and its related records as a unit. It also checks the shared profile and default knowledge base created on a subsequent startup. Review `eligible`, `current`, `skipped`, `team_sessions` and `summary_prefixes` before applying. Customized, missing or conflicting starter groups need individual review. The utility leaves personal conversations, credentials, tool connections, ownership and other tenants intact.

Stop StaffDeck before applying the update. The utility verifies a timestamped backup beside the database and applies eligible updates in one transaction. The [installation guide](INSTALL.md#translate-existing-starter-content) covers commands, tenant selection and rollback. A repeat run should report updated groups as `current`.

## Verification

| Area | Evidence |
| --- | --- |
| Console | All 322 tests across 64 files passed, along with the production build and environment checks. Chromium checks used admin and member accounts, a non-English browser locale and a stale language preference. Employee and team chats fit at 320, 390, 768 and 1,460 pixels. Both onboarding steps fit at 390, 768 and 1,460 pixels. |
| Browser workflows | Checked 18 admin routes, including employee settings, knowledge retrieval, connector setup and scheduled tasks. Suggested and typed multiword profile tags survived a save and reload. Renaming a team conversation preserved its identity and access for both roles. |
| Starter graph | IT has 9 active bindings, HR 12, Administration 8, Finance 11 and Legal 9. The 49 bindings include 15 SOPs, 14 knowledge bases, 9 skills and 11 tools. All 82 SOP, version and branch payloads across the two fixtures passed schema validation. |
| Knowledge and tools | Representative English questions ranked the expected source first in all 14 starter bases and returned citations. All 298 concepts survived export and reimport. The Finance example rejected invalid arguments before transport and sent one valid claim to a mock endpoint. A guarded SOP paused after an uncertain write. |
| Data preservation | An isolated original installation had 54 eligible groups. A restarted installation had 56, including the two system defaults. Repeating the upgrade found all groups current, with no further writes. The restarted database dump went from 895 lines containing Han characters to zero. Backup restoration, rollback on error and customization checks passed. A separate schema-upgrade rehearsal preserved 606 rows across 15 business tables, including access with the old password and decryption of the saved model key. |
| Service and runtime | The OSS backend batch passed 583 tests with two skipped. Eleven end-to-end cases ran against the real engine. Host and client builds, documentation checks, focused locale and Unicode regressions, and 68 targeted browser checks across 16 suites passed in separate runs. |
| Distribution | The source check found no Han characters in 6,001 UTF-8 files. The nested skills archive matched all 12 source files. An extracted source installation passed server startup, CLI sign-in, the five employee names, saved credentials after restart and logout. A loopback model exercised personal-twin privacy, ingestion and cited chat. |

These checks do not certify every platform. The full backend run timed out; some Harness module tests also failed against the original checkout. The complete browser replay depends on upstream recordings and reference files omitted from the public source tree. Native Computer Use requires a packaged helper and a supported desktop session. Run installed-feature QA on the release platforms and review live provider responses before publishing.

## Keep the distribution in English

Run these checks from the repository root. The [source check](frontend-enterprise/scripts/check-i18n.cjs) covers Git-visible files, including the engine, tests, documentation and NUL-containing UTF-8 fixtures. It also runs in an extracted source release. It checks filenames, literal and encoded text, and alternate locale defaults. The [OSS workflow](.github/workflows/oss-checks.yml) runs it before preparing the build.

```sh
npm --prefix frontend-enterprise run i18n:check
npm --prefix frontend-enterprise run config:check
python3 packaging/source_release.py --check
python3 prepare.py --no-cli-link
npm --prefix frontend-enterprise test
backend/.venv/bin/python -m pytest backend/tests/test_oss_install_defaults.py \
  backend/tests/test_staffdeck_seed.py backend/tests/test_translate_starters.py
```

The Python tests require the backend development dependencies. Validate the source package from a clean checkout containing all intended changes. Review changed screenshots and other binary artwork visually. For an engine refresh, follow the [English documentation policy](harness-engine/docs/i18n/README.md), reapply [vendored changes](harness-engine/vendor/README.md) and verify dictionary ownership, documentation links, Host and Client builds and affected replay cases.

## Priorities for the next releases

| Priority | Improvement | Acceptance criterion |
| --- | --- | --- |
| P0 | Replace shared first-run credentials for network deployments with a supplied password or one-time setup. | New remote installations cannot authenticate with a shared default. Existing accounts and encrypted settings survive upgrades. |
| P1 | Make release QA repeatable. Restore missing replay assets, align outdated test doubles with the public runtime and split slow suites. | CI distinguishes missing prerequisites from product failures and runs installed-feature QA on Linux, Windows and macOS. |
| P1 | Add setup diagnostics for the supported Node version, engine artifacts, storage and model configuration. | Each missing prerequisite gives an actionable recovery step before first chat. |
| P1 | Extend the Finance scenario across cancellation, retries, approval, channel redelivery and restart. | A confirmed operation produces one business write. An uncertain result remains visible and requires verification before retry. |
| P1 | Turn the 14 knowledge checks into a maintained English evaluation set. Include paraphrases, missing answers and permission boundaries. | Each release measures source ranking, valid citations, appropriate abstention and cross-employee isolation. |
| P2 | Split the SOP editor and chat event handling into independently tested components. | Track editor load, time to first streamed text and reconnect behavior. Reconnecting never duplicates turns. |

## Original inventory

At `959d9670edbe`, 6,909 of 6,964 tracked files decoded as UTF-8. The counts below include literal Han characters in the original text, not image pixels or nested archives. The two gallery fixtures and alternate Harness manuals accounted for 84.3% of those characters.

| Area | Files with matches | Matching lines | Characters |
| --- | ---: | ---: | ---: |
| Starter fixtures | 2 | 777 | 753,925 |
| Backend prompt files | 27 | 653 | 17,682 |
| Remaining backend code, CLI and resources | 215 | 4,520 | 64,288 |
| Backend and Harness integration tests | 179 | 5,150 | 36,937 |
| Console, catalog and frontend tests | 171 | 9,687 | 74,756 |
| Distribution, packaging, scripts and workflows | 17 | 339 | 5,830 |
| Root files, documentation, skills and editor rules | 20 | 1,256 | 25,939 |
| Alternate Harness Markdown | 440 | 20,643 | 603,125 |
| Remaining Harness files | 708 | 4,968 | 27,905 |
| **Total** | **1,779** | **47,993** | **1,610,387** |
