# Agent Note: English edition of Harness in StaffDeck

Status: implemented

## Problem

The StaffDeck source release includes the engine, its UI dictionaries, documentation and fixtures. Selecting English at startup alone leaves other built-in texts in the distribution and allows saved preferences to select them again.

## Decision

StaffDeck ships one built-in language. Its [client locale package](../../../../packages/client/locale/README.md) derives the dictionary keys from English. Browser preferences and saved settings cannot select a missing dictionary. Extensions can still register language packs; client components use the locale service so the compiler and the UI copy check cover new keys.

The [title provider](../../../../packages/session/session-title-llm/README.md) requests English titles independently of the language of the original messages. The stored messages remain authoritative. Unicode input, byte limits, display widths and international file names still need coverage; ASCII translations cannot substitute for multibyte test cases.

## Alternatives considered

Keeping parallel documentation and overriding only the client default would require maintaining content that the product does not ship. Hardcoding English in client components would bypass typed key checks and break extension-provided dictionaries.

## Consequences

This distribution maintains [one documentation source per topic](../../../../docs/i18n/README.md). Its source check runs over the bundled engine, including tests, and replaces the upstream translation pairing checks. An upstream refresh requires verifying dictionary coverage, documentation links, model prompts and rendered expectations against the English edition.

The bundle omits upstream maintainer notes, archives and skills. Local note filenames use the `staffdeck-` topic prefix so references to missing local notes still fail verification.
