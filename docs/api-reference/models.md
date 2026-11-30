# 🧠 Models API Reference

Package `kiwis.models`: the LLM provider interface, its four implementations, the factory that builds them and the
usage/cost tracking.

---

## Base types — `models/base.py`

### `ModelConfig` (dataclass)

| Field | Default | Description |
|-------|---------|-------------|
| `model_name` | — | Model ID |
| `temperature` | `0.3` | Sampling temperature (only sent to models that accept it) |
| `max_tokens` | `32000` (`DEFAULT_MAX_TOKENS`) | Reply limit; reasoning tokens count against it |
| `top_p`, `presence_penalty`, `frequency_penalty` | `1.0`, `0.0`, `0.0` | Classic sampling parameters |
| `stop_sequences` | `[]` | Stop sequences |

### `ChatMessage` (dataclass)
`role` (`"system"`, `"user"`, `"assistant"`), `content`, `name`.

### `LLMProvider` (ABC)

```python
class LLMProvider(ABC):
    async def chat(self, messages: list[ChatMessage], config: ModelConfig) -> ChatMessage
    async def generate_text(self, prompt: str, system_prompt: str | None = None,
                            config: ModelConfig | None = None) -> str
    async def embed(self, texts: list[str]) -> list[list[float]]
```

The agents only use `chat`.

---

## Providers — `models/providers/`

| Provider | Class | Key | Chat | Embeddings |
|----------|-------|-----|------|------------|
| OpenAI | `OpenAIProvider(api_key=None, base_url=None)` | `OPENAI_API_KEY` | Chat Completions | `text-embedding-3-small` |
| Anthropic | `AnthropicProvider(api_key=None)` | `ANTHROPIC_API_KEY` | Messages API, streamed | ✗ (`NotImplementedError`) |
| DeepSeek | `DeepSeekProvider(api_key=None, base_url=None)` | `DEEPSEEK_API_KEY` | OpenAI-compatible endpoint | ✗ (`NotImplementedError`) |
| Ollama | `OllamaProvider(base_url=None, default_model="llama3.2", timeout=600, context_window=16384, embedding_model=None)` | — | Native `/api/chat` | `/api/embed` |

A missing API key raises `RuntimeError` in the constructor; the `ProviderPool` turns that into `None`, and agents
without a provider run in placeholder mode.

### OpenAI

Models other than `gpt-4*` / `gpt-3.5*` are treated as **reasoning models** (`is_reasoning_model`): only
`max_completion_tokens` is sent, no temperature or penalties. Against a custom `base_url` (an OpenAI-compatible
server such as vLLM) the classic parameters (`max_tokens`, `temperature`, …) are sent.

### Anthropic

Current Claude models have fixed sampling, so `temperature` / `top_p` are not sent. The system messages are joined
into the `system` parameter. Requests are **streamed** so large `max_tokens` values do not hit HTTP timeouts. For
models that support it, the server-side refusal fallback beta is enabled; a final refusal raises `AnthropicRefusal`,
and a reply cut at `max_tokens` is logged as a warning.

### DeepSeek

OpenAI SDK against `https://api.deepseek.com/v1`, with `temperature` and `max_tokens`.

### Ollama

Native API (the OpenAI-compatible endpoint ignores `num_ctx`). Options sent: `temperature`, `num_predict`
(= `max_tokens`) and `num_ctx` (= `context_window`; Ollama's small default would silently truncate the agents' long
prompts). The endpoint is `base_url`, else `OLLAMA_BASE_URL`, else `http://localhost:11434`. A 404 means the model is
not pulled; a reply that hit `num_predict` is logged as truncated. Extra methods: `list_models()` →
`OllamaModelInfo(name, size, digest, modified_at)`, `pull_model(name)`, `close()`.

---

## Factory — `models/factory.py`

| Function / class | Description |
|------------------|-------------|
| `infer_provider_name(model)` | `ollama/…` → ollama, `claude*` → anthropic, `deepseek-*` → deepseek, `gpt-*`/`o1`/`o3`/`text-embedding*` → openai, `llama*`/`mistral*`/`phi*`/`gemma*`/`qwen*`/`codellama*` or a name with `:` → ollama, otherwise openai |
| `create_provider(name, registry)` | Instantiate the provider registered under `name` (raises on missing credentials) |
| `ProviderPool(registry).get(name)` | Create each provider once and cache it; an unavailable provider resolves to `None` (logged) |

---

## Default models — `models/defaults.py`

`OPENAI_MODELS`, `ANTHROPIC_MODELS`, `DEEPSEEK_MODELS`, the default per provider, `DEFAULT_MODEL` (`gpt-6.2-sol`) and
`DEFAULT_MAX_TOKENS` (32000). Update them here when providers retire models; the module docstring keeps the
retirement dates.

---

## Usage and cost — `models/usage.py`

The provider interface does not return real token usage, so **tokens are estimated** (~4 characters per token) and
costs are approximate.

| Name | Description |
|------|-------------|
| `DEFAULT_PRICES` | USD per 1M (input, output) tokens, matched by longest model-name prefix; unknown models (e.g. Ollama) cost 0 |
| `estimate_tokens(text)` | `len(text) // 4` |
| `UsageRecord` | `agent`, `model`, `prompt_tokens`, `completion_tokens`, `cost_usd`, `timestamp`; `total_tokens` |
| `UsageTracker(prices=None, on_record=None)` | `record()`, `cost_for()`, `total_tokens`, `total_cost`, `by_agent()`, `records` |
| `MeteredProvider(inner, tracker, agent, transcript_dir=None)` | Wraps a provider: records usage per agent and writes every exchange to `<transcript_dir>/NN-<agent>.md` (the exact prompt and the raw reply) |

The `AgentFactory` wraps every agent's provider in a `MeteredProvider`; in a run folder the transcripts are in
`llm/`. The dashboard shows the totals per job, per agent and per day.
