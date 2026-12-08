# Temporary integration note

This note records the small fixes made after copying the Phase 1 Guardian into Triplet D. It is not a new interface
contract; the partner protocol still needs to be agreed during integration.

## Changes and reasons

- **MCP client import** — Updated the Guardian adapter to import `streamable_http_client`, the API exposed by the
  installed MCP SDK 2.3.0. Without this, selecting MCP transport raised an import error even though the optional
  dependency was installed.
- **Transport-selection test setup** — Added the required MCP and MQTT config sections to the test cases. The
  transport configuration is mandatory, and `model_copy(update=...)` does not validate updated fields.
- **Explicit UTF-8 in interface checks and fixture generation** — README/interface files contain Unicode text.
  Windows may otherwise read or write them with the system code page, causing decoding errors or inconsistent
  fixture files.

The initially reported stale-fixture and signature failures passed on a focused rerun without changing the fixtures;
they were not persistent and no fixture content was changed.

## Verification

- Guardian test suite: **113 passed, 1 skipped**
- Ruff on the changed Python files: **passed**
