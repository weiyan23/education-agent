"""Read Chat Completions SSE without exposing reasoning or accepting partial replies."""
import json
from http.client import HTTPException


def read_chat_stream(response, on_delta=None):
    content, refusal = [], []
    size = 0
    finish = None
    usage = None
    meta = {}
    done = False
    try:
        while line := response.readline(1_048_577):
            if len(line) > 1_048_576:
                raise ValueError("Provider stream chunk exceeds the size limit")
            if not line.startswith(b"data:"):
                continue
            event = line[5:].strip()
            if event == b"[DONE]":
                done = True
                break
            if not event:
                continue
            chunk = json.loads(event)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise ValueError("Invalid provider stream event")
            meta.update({key: chunk[key] for key in ("id", "model", "created") if key in chunk})
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if delta.get("tool_calls") or delta.get("function_call"):
                    raise ValueError("Unexpected tool call in typed response stream")
                text = delta.get("content")
                rejected_text = delta.get("refusal")
                if text is not None and not isinstance(text, str):
                    raise ValueError("Invalid content delta")
                if isinstance(rejected_text, str):
                    refusal.append(rejected_text)
                size += len(text or "") + (len(rejected_text) if isinstance(rejected_text, str) else 0)
                if size > 524_288:
                    raise ValueError("Provider stream text exceeds the size limit")
                if text:
                    content.append(text)
                    if on_delta is not None:
                        on_delta(text)
                if choice.get("finish_reason") is not None:
                    finish = choice["finish_reason"]
    except (OSError, HTTPException) as exc:
        # A partial response may already have incurred charges. Do not replay it.
        raise ValueError("Provider stream interrupted; no complete model response") from exc
    if not done or not isinstance(finish, str):
        raise ValueError("Provider stream ended before the completion marker")
    message = {"content": "".join(content)}
    if refusal:
        message["refusal"] = "".join(refusal)
    result = {**meta, "choices": [{"finish_reason": finish, "message": message}]}
    if usage is not None:
        result["usage"] = usage
    return result
