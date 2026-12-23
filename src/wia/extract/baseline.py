"""Plain-prompt baseline: the PDF plus one instruction, structured output, nothing else."""

import base64
import hashlib
import json
import threading
import time
from typing import Literal

import anthropic

from wia.schema import Statement

PROMPT = "Extract the data from this financial statement."

_client: anthropic.Anthropic | None = None
# Each client signs in separately, and a workload identity token can only be exchanged once.
_client_lock = threading.Lock()


Effort = Literal["low", "medium", "high", "xhigh", "max"]


def prompt_hash(prompt: str = PROMPT, output: type[Statement] = Statement) -> str:
    """Identifies the prompt and output schema a result came from."""
    blob = prompt + json.dumps(output.model_json_schema(), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:8]


def extract(
    pdf_bytes: bytes,
    model: str,
    effort: Effort = "medium",
    prompt: str = PROMPT,
    output: type[Statement] = Statement,
) -> tuple[Statement | None, dict, float, str | None]:
    """Return (statement or None, usage dict, latency seconds, stop_reason)."""
    global _client
    with _client_lock:
        _client = _client or anthropic.Anthropic()
    t0 = time.perf_counter()
    resp = _client.messages.parse(
        model=model,
        max_tokens=16000,
        output_config={"effort": effort},
        output_format=output,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.standard_b64encode(pdf_bytes).decode(),
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    )
    latency = time.perf_counter() - t0
    usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
    # Refusal or truncation counts as a failed document; no fallback model, so scores stay attributable.
    pred = resp.parsed_output if resp.stop_reason == "end_turn" else None
    return pred, usage, latency, resp.stop_reason
