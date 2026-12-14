"""Export or verify the committed HTTP and signaling contracts."""

import argparse
import json
from pathlib import Path

from companion.contracts.events import (
    CallConnected,
    CallDelivery,
    CallEnded,
    CallRequested,
    CallResponse,
    SpeechCancel,
    SpeechPlayback,
    SpeechTranscript,
)
from companion.main import create_app

ROOT = Path(__file__).resolve().parents[1] / "contracts"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    events = (
        CallRequested,
        CallResponse,
        CallDelivery,
        CallConnected,
        CallEnded,
        SpeechTranscript,
        SpeechCancel,
        SpeechPlayback,
    )
    contracts = {
        "openapi.json": create_app().openapi(),
        "events.json": {
            "path": "/ws/signaling/{device_id}",
            "version": 1,
            "events": {
                event.model_fields["event_type"].default: event.model_json_schema()
                for event in events
            },
        },
    }
    for name, value in contracts.items():
        path = ROOT / name
        encoded = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != encoded:
                parser.error(f"outdated contract: {path}; run scripts/export_contracts.py")
        else:
            ROOT.mkdir(parents=True, exist_ok=True)
            path.write_text(encoded, encoding="utf-8")


if __name__ == "__main__":
    main()
