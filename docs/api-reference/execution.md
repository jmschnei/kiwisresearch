# 🧪 Execution API Reference

Package `kiwis.execution`: where the generated experiment code runs, and how real datasets are found for it.

---

## Interface — `execution/sandbox.py`

### `ExecutionStatus(str, Enum)`
`SUCCESS`, `FAILED`, `TIMEOUT`, `ERROR`.

### `ExecutionResult` (dataclass)

| Field | Description |
|-------|-------------|
| `status` | `ExecutionStatus` |
| `stdout`, `stderr` | Captured output |
| `exit_code` | Process exit code |
| `execution_time_seconds` | Wall-clock time |
| `artifacts` | Paths of the files the run produced |
| `error_traceback` | Error text when the run could not even start (e.g. Docker failure) |
| `memory_used_mb` | Not measured (0) |

### `CodeSandbox` (ABC)

```python
class CodeSandbox(ABC):
    network_enabled: bool = False   # whether code run here may reach the internet

    async def initialize(self) -> None
    async def execute_python(self, code, filename="script.py", timeout=None, extra_args=None) -> ExecutionResult
    async def compile_latex(self, tex_content, filename="document.tex", timeout=None) -> ExecutionResult
    async def copy_to_sandbox(self, src_path, dest_path) -> bool
    async def copy_from_sandbox(self, src_path, dest_path) -> bool
    async def cleanup(self) -> None
```

The engineer adapts its instructions to `network_enabled` (download real data, or use synthetic / bundled data).

---

## `make_sandbox(settings, output_dir)` — `execution/factory.py`

Builds the sandbox configured in `settings.sandbox`, working in `<output_dir>/sandbox`:

- `mode: docker` and a Docker daemon answers → `DockerSandbox` (timeout, memory, network from the config);
- otherwise → `IsolatedSandbox` (a warning is logged when Docker was requested but is not available).

`network` is `not sandbox.network_isolated`.

---

## `DockerSandbox` — `execution/docker_sandbox.py`

```python
DockerSandbox(base_dir=None, timeout=600, memory_mb=4096, network=False,
              image_name="kiwis-sandbox:latest", dockerfile=None, latex_image="texlive/texlive:latest-small")
```

- Talks to Docker through the `docker` CLI (no Python SDK) and **never bind-mounts host paths**: the work directory
  is copied in and out with `docker create` / `docker cp` / `docker start -a`. This works the same with Docker
  Desktop, Colima, remote daemons and when the API itself runs in a container.
- Each run gets a throw-away container: network `none` (or `bridge` when `network=True`), memory limit
  (`--memory` = `--memory-swap`), 1 CPU, `--pids-limit 512`, all capabilities dropped, `no-new-privileges`. It is
  removed afterwards, also on timeout or error.
- The image `kiwis-sandbox:latest` (`python:3.11-slim` + numpy, pandas, scipy, scikit-learn, matplotlib, seaborn,
  plotly) is built on first use and kept.
- `compile_latex` uses `latexmk` in `latex_image`, always without network.
- `docker_available(timeout=5.0)` — whether a daemon answers `docker info`.

With `network=True` the bridge network also reaches your local network; see the README's sandbox section.

## `IsolatedSandbox` — `execution/isolated_sandbox.py`

```python
IsolatedSandbox(base_dir=None, timeout=600, network=False)
```

Runs the script as a subprocess of the same Python interpreter, in its own working directory, with a timeout. It
**does not block network or filesystem access**: `network` only tells the engineer whether to use the internet.
Use it for trusted, local work; the experiment libraries must be installed (`pip install -e ".[experiments]"`).

---

## Dataset discovery — `execution/dataset_discovery.py`

Models asked to "download the real data" invent dataset names and URLs. Before the engineer writes code, this module
searches two open catalogues (no API keys) and returns only candidates **verified just now**, with their real column
names and a snippet that loads them into a DataFrame `df`:

- **OpenML**: the list of active datasets (one request, cached per process) filtered by name, at most 200 000 rows;
  verified with the feature list and the first bytes of the CSV export (`https://www.openml.org/data/get_csv/<id>`).
- **Hugging Face Hub**: dataset search restricted to CSV files (the sandbox has pandas but no pyarrow), at most
  200 MB; verified by downloading the first bytes and reading the header (header-less files are detected).

Search terms are, in order, the dataset names suggested by the engineer's model, the datasets of the plan, then words
from the topic and hypothesis. Everything is best effort: a network error just yields fewer (or no) candidates.

| Name | Description |
|------|-------------|
| `DatasetCandidate` | `source` (`openml` / `huggingface`), `name`, `load` (Python code), `columns`, `rows`, `target`, `url`, `note`, `matched` (the search term that found it) |
| `find_datasets(plan, topic, hypothesis, names=())` | Default finder used by the engineer (`DatasetFinder()(...)`) |
| `search_terms(...)`, `search_tiers(...)` | The search terms |
| `format_candidates(candidates)` | The "VERIFIED DATASETS" block of the engineer's prompt |
| `label_columns(columns)` | Columns that look like the label (`label`, `target`, `class`, `attack`, `fraud`, …) |

Used only when the sandbox has network access and `sandbox.dataset_discovery` is true. The candidates are saved in
`execution_results["dataset_candidates"]` and shown in the dashboard.
