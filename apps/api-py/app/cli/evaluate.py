"""Batch evaluation: runs the same pipeline as the API over a file of cases.

    python -m app.cli.evaluate --input cases.json --output kits.json
"""

import argparse
import asyncio
import json
import re
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()  # before the pipeline import, so provider keys are visible

from app.pipeline.graph import generate_kit  # noqa: E402


def classify_error(err: Exception) -> dict:
    message = str(err) or err.__class__.__name__
    rules = [
        (r"PRIVATE_ADDRESS_BLOCKED|URL_INVALID|PROTOCOL_NOT_ALLOWED", "COMPANY_URL_INVALID"),
        (r"FETCH_FAILED|TIMEOUT|HTTP_\d+|DNS_RESOLUTION_FAILED", "COMPANY_UNREACHABLE"),
        (r"RATE_LIMITED|quota", "LLM_RATE_LIMITED"),
        (r"invalid JSON", "LLM_INVALID_JSON"),
        (r"structural validation", "KIT_VALIDATION_FAILED"),
        (r"GROQ_API_KEY", "LLM_NOT_CONFIGURED"),
    ]
    for pattern, code in rules:
        if re.search(pattern, message, re.I):
            return {"code": code, "message": message}
    return {"code": "UNKNOWN_ERROR", "message": message}


async def evaluate(cases: list[dict]) -> dict:
    kits = []
    for case in cases:
        print(f"[evaluate] running case {case['id']}...")
        try:
            # Fixture sites are served from a local address, and this is an
            # offline harness rather than the public API, so the private-network
            # block is deliberately relaxed here.
            result = await generate_kit(case["jd"], case["company_url"], case["days"], allow_private_networks=True)
            if result["warnings"]:
                print(f"[evaluate] {case['id']} warnings: {' | '.join(result['warnings'])}")
            kits.append({"id": case["id"], "status": "ok", "kit": result["kit"], "error": None})
        except Exception as err:
            error = classify_error(err)
            print(f"[evaluate] {case['id']} FAILED: {error['code']} - {error['message']}")
            kits.append({"id": case["id"], "status": "failed", "kit": None, "error": error})

    generated_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {"version": "1.0", "generated_at": generated_at, "kits": kits}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate kits for a batch of evaluation cases.")
    parser.add_argument("--input", required=True, help="JSON file with a list of cases")
    parser.add_argument("--output", required=True, help="Where to write the results")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        cases = json.load(f)
    result = asyncio.run(evaluate(cases))
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    print(f"[evaluate] wrote {len(result['kits'])} result(s) to {args.output}")


if __name__ == "__main__":
    main()
