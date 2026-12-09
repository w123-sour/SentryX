# Day01 API contract

`openapi.json` includes 48 HTTP operations. `events.json` covers the separate WebSocket route and five versioned event types. To regenerate these snapshots, run `uv run --extra dev python scripts/export_contracts.py`. Add `--check` to reproduce the CI check.

`fixtures/dialogue.samples.v1.json` freezes the Day01 dialogue routes, identity modes and fallback assertions for member 2. It is a contract fixture, not a runtime response. Day03 revised `turn_alignment` to `speech.transcript.v1` (`kind=partial|final`), per member 4's voice contract.

Contract changes require the owning domain and its consumers to review the same changes. JSON examples and historical mocks are test inputs, not runtime credentials, transport success receipts, or measured performance.
