# 🧪 Kiwis Research — Documentation

**Multi-agent system that automates a scientific research cycle**: hypothesis → literature review → experiment design
→ execution → analysis → paper → peer review, with cloud models or entirely local ones (Ollama).

Start with the [README](../README.md) for installation and a first run, then:

| Section | Contents |
|---------|----------|
| [Architecture](architecture.md) | Design, data flow, what is trusted to models and what to code, security |
| [CLI](cli.md) | `kiwis research`, `check`, `reproduce`, `serve`, `init`, `generate` |
| [Contributing](contributing.md) | Development setup, tests, principles, extending Kiwis |

API reference:

| Module | Contents |
|--------|----------|
| [Agents](api-reference/agents.md) | The seven agents, the experiment contract, statistics and verdicts |
| [Orchestrator](api-reference/orchestrator.md) | `ResearchPipeline`, `PipelineState`, review loop, `AgentFactory` |
| [Papers](api-reference/papers.md) | References, citation verification, hypothesis and dataset checks |
| [Execution](api-reference/execution.md) | Docker and isolated sandboxes, dataset discovery, reproducibility |
| [Memory](api-reference/memory.md) | Chroma / Qdrant / pgvector literature memory |
| [Models](api-reference/models.md) | LLM providers, usage and cost tracking |
| [Config](api-reference/config.md) | Settings, YAML layout, environment variables |
| [Visualization](api-reference/visualization.md) | Matplotlib helpers |
| [REST API](api-reference/rest-api.md) | Dashboard backend endpoints and WebSocket events |

## Quick use

```bash
kiwis check    -c kiwis_config.ollama.yaml
kiwis research -c kiwis_config.ollama.yaml "graph neural networks for molecular property prediction"
kiwis serve    -c kiwis_config.ollama.yaml   # then open the dashboard
```

```python
import asyncio
from kiwis.cli import run_research

state = asyncio.run(run_research("Transformer architectures for time series forecasting",
                                 config_path="kiwis_config.ollama.yaml"))
print(state.hypothesis)
print(state.analysis.get("conclusions"))
print(state.paper_draft.get("pdf_path"))
```

## Source layout

```
src/kiwis/
├── cli.py                     # Command line (argparse)
├── preflight.py               # `kiwis check`
├── config/                    # Settings, AgentRegistry, ProviderRegistry (Pydantic)
├── models/                    # LLMProvider + OpenAI / Anthropic / DeepSeek / Ollama; factory; usage & cost
├── orchestrator/              # ResearchPipeline, PipelineState, AgentFactory, review_loop, AgentSwarm (unused)
├── agents/                    # 7 agents; statistics, parsing, comparison_check
├── papers/                    # references, citation_verifier, hypothesis_check, dataset_check, latex_text, templates
├── execution/                 # CodeSandbox, DockerSandbox, IsolatedSandbox, make_sandbox, dataset_discovery
├── memory/                    # VectorStore + Chroma / Qdrant / pgvector, hash embedder, ExperimentalDatabase
├── visualization/             # Matplotlib helpers
└── api/                       # FastAPI app, JobManager, views, WebSocket event bus
ui/                            # React dashboard
```

## License

MIT — Kiwis Research Team, DFKI / NFDI4DS
