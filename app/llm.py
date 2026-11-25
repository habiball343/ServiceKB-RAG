"""大模型调用：OpenAI 兼容的 /chat/completions（默认 DeepSeek），流式输出并回收 token 用量。

没有配置 LLM_API_KEY 时进入离线模式：不调用模型，直接按检索结果摘录原文作答，
保证没有密钥也能把权限、引用、FAQ、缺口、看板整条链路跑通。
"""
import json
import re

import httpx

from . import config


def online():
    return bool(config.LLM_API_KEY)


def estimate_tokens(text):
    # 粗估：中文约 1.5 字一个 token，英文约 4 字符一个 token
    cn = len(re.findall(r"[一-鿿]", text))
    return int(cn / 1.5 + (len(text) - cn) / 4) + 1


def stream_chat(messages, temperature=0.2, max_tokens=1200):
    """逐段产出 ('delta', 文本)，最后产出 ('usage', dict(prompt_tokens, completion_tokens))。"""
    body = dict(model=config.LLM_MODEL, messages=messages, temperature=temperature, max_tokens=max_tokens,
                stream=True, stream_options={"include_usage": True}, **config.LLM_EXTRA_BODY)
    usage = None
    out = []
    with httpx.stream("POST", config.LLM_BASE_URL.rstrip("/") + "/chat/completions",
                      headers={"Authorization": f"Bearer {config.LLM_API_KEY}"}, json=body,
                      timeout=httpx.Timeout(config.LLM_TIMEOUT, connect=10)) as r:
        if r.status_code != 200:
            r.read()
            raise RuntimeError(f"模型接口返回 {r.status_code}：{r.text[:300]}")
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices") or []:
                piece = (ch.get("delta") or {}).get("content")
                if piece:
                    out.append(piece)
                    yield "delta", piece
    if not usage:
        usage = dict(prompt_tokens=sum(estimate_tokens(m["content"]) for m in messages),
                     completion_tokens=estimate_tokens("".join(out)))
    yield "usage", dict(prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0))


def chat(messages, temperature=0.0, max_tokens=300):
    text, usage = [], None
    for kind, v in stream_chat(messages, temperature, max_tokens):
        if kind == "delta":
            text.append(v)
        else:
            usage = v
    return "".join(text), usage
