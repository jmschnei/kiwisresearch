# 🧪 Execution API Reference

Package `kiwis.execution`: where the generated experiment code runs, and how real datasets are found for it.

---

## Interface — `execution/sandbox.py`

### `ExecutionStatus(str, Enum)`
`SUCCESS`, `FAILED`, `TIMEOUT`, `ERROR`. A `TIMEOUT` result keeps what the script printed before it was stopped, and the files it wrote stay in the working directory (a partial download resumes in the next attempt).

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
- After the run, also after a timeout, the container's `/workspace` replaces the work directory (copied into a fresh
  directory first, so files the script deleted, such as the `.part` of a finished download, do not come back).
- Each run gets a throw-away container: network `none` (or `bridge` when `network=True`), memory limit
  (`--memory` = `--memory-swap`), 1 CPU, `--pids-limit 512`, all capabilities dropped, `no-new-privileges`. It is
  removed afterwards, also on timeout or error.
- The image `kiwis-sandbox:latest` (`python:3.11-slim` + numpy, pandas, scipy, scikit-learn, matplotlib, seaborn,
  plotly) is built on first use and kept.
- `compile_latex` uses `latexmk` in `latex_image`, always without network.
- `docker_available(timeout=5.0)` — whether a daemon answers `docker info`.
- `environment()` runs a short container without network to read the library versions (cached per instance).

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

- **OpenML**: the list of active datasets (one request, cached per process) filtered by name, at most 1 000 000 rows
  (scripts subsample after loading; candidates over 50 000 rows say so); verified with the feature list and the
  header of the ARFF file (`https://www.openml.org/data/v1/download/<file id>`). Scripts read it with
  `read_openml(data_id)`: the CSV export `data/get_csv` no longer exists, the Parquet copy needs pyarrow and
  `fetch_openml`'s ARFF parser fails with the sandbox's pandas. Sparse ARFF datasets are skipped.
- **Hugging Face Hub**: dataset search restricted to CSV files (the sandbox has pandas but no pyarrow), at most
  160 MB; files over 60 MB carry a note that the download takes more than one attempt. Verified by downloading the
  first bytes and reading the header (header-less files are detected). Loading code: `pd.read_csv(fetch(url))`.

**Download helpers** (`DATA_LOADER`, shown in the engineer prompt; scripts copy it). Downloads from the sandbox
measured 0.25–0.4 MB/s, so a large file does not arrive within one 300 s attempt, and `pd.read_csv(url)` starts from
zero every time:

- `fetch(url, name=None)` returns the local path of the file, downloaded once into `./data/` (named after the URL
  path unless `name` is given). The download goes to `<path>.part`, which stays in the workspace between attempts: a
  dropped connection, or an attempt killed by the time limit, resumes with a `Range` request where it stopped (both
  OpenML and the Hub answer 206). A connection that closes early without an error (`read(n)` just returns no more
  bytes) is caught by comparing the file with its `Content-Length`. It waits 10 s and retries on 429 (OpenML rate-limits concurrent runs) and 5xx, up
  to 5 tries, and prints `downloading <url> from <n> MB...`.
- `read_openml(data_id)` fetches the dataset description (for the ARFF URL) and the ARFF file, and parses it into a
  DataFrame named after the `@attribute` lines.

Search terms are, in order, the dataset names suggested by the engineer's model, the datasets of the plan, then words
from the topic and hypothesis. A dataset found by a **partial** name match must also fit the experiment
(`fits_context`): every word of its name that the search term does not explain has to be a number, a generic word
(`subset`, `full`, `processed` …) or a word of the topic, hypothesis or dataset names — "KDD-CUP" no longer brings
`KDDCup09_appetency` (a marketing table) to an intrusion-detection experiment. Everything is best effort: a network
error just yields fewer (or no) candidates (the OpenML catalogue request is retried once).

| Name | Description |
|------|-------------|
| `DatasetCandidate` | `source` (`openml` / `huggingface`), `name`, `load` (Python code), `columns`, `rows`, `target`, `url`, `note`, `matched` (the search term that found it) |
| `find_datasets(plan, topic, hypothesis, names=())` | Default finder used by the engineer (`DatasetFinder()(...)`) |
| `search_terms(...)`, `search_tiers(...)` | The search terms |
| `context_tokens(*texts)`, `fits_context(name, term, context)` | The relevance check for partial name matches |
| `DATA_LOADER` (alias `OPENML_LOADER`), `arff_columns(sample)` | The `fetch` / `read_openml` helpers scripts copy; the column names from an ARFF header |
| `format_candidates(candidates)` | The "VERIFIED DATASETS" block of the engineer's prompt |
| `label_columns(columns)` | Columns that look like the label (`label`, `target`, `class`, `attack`, `fraud`, …) |

Used only when the sandbox has network access and `sandbox.dataset_discovery` is true. The candidates are saved in
`execution_results["dataset_candidates"]` and shown in the dashboard.

---

## Reproducibility — `execution/reproducibility.py`

Records what an experiment depended on and re-runs it to check that its results hold.

**At run time** the engineer stores `execution_results["reproducibility"]` (`experiment_record`): the SHA-256 of the
script, the seeds, the sandbox (`kind`, `network`), the environment (`sandbox.environment()`: Python, platform, numpy /
pandas / scipy / scikit-learn / matplotlib versions, and the image ID for Docker) and the files the script saved under
`./data/` with their sizes and SHA-256 (`data_files`). Every `CodeSandbox` exposes `kind`, `work_dir` and
`environment()` for this.

**After the run** `write_manifest(state, settings, out_dir)` writes `manifest.json` (and `experiment.py`) next to the
results — the CLI for each run folder, the API for each job:

| Key | Content |
|-----|---------|
| `kiwis` | Version, git commit and whether the checkout had local changes |
| `research_topic`, `hypothesis` | |
| `models` | Provider, model, temperature and max tokens of each agent |
| `sandbox` | Configured mode, timeout, memory, network, dataset discovery; `used` (kind and network of the actual sandbox) |
| `experiment` | `status`, `code_sha256`, `seeds`, `data_sources`, `dataset`, `data_files`, `environment`, `metrics`, `metric_stats` |
| `reconstructed` | `true` for runs recorded before this feature: rebuilt from the saved results, so the Kiwis version, models and sandbox configuration (which would be today's) are left out |

The manifest is written once per experiment: later saves of a job keep it unless the experiment script changed.

**Re-running**: `await reproduce(state, settings, out_dir)` runs the script whose results were reported
(`experiment_code(state)`: the attempt marked `used`) in a fresh sandbox built from `settings.sandbox` with the original
network access, parses its output exactly like the engineer (`parse_run_metrics`), and returns (and writes to
`out_dir/reproduction.json`) a report:

| Key | Content |
|-----|---------|
| `overall` | `identical`, `consistent` (identical or within noise), `different`, `failed` |
| `metrics` | Per metric: `original`, `reproduced`, `diff`, `std` (original seed-to-seed), `status`: `identical`, `within_noise`, `different`, `missing`, `new`, `obsolete`. Run settings such as `seed` are skipped |
| `obsolete_metrics` | Recorded metrics that the current parser does not take from the original output either (older Kiwis versions also recorded loose single-seed lines). Shown but not compared; the original verdict is recomputed without them |
| `verdict` | Hypothesis verdict of the original and of the re-run |
| `environment_changes`, `data_changes` | Library / Python / image versions and downloaded files that differ (empty when the original run has no record to compare with) |
| `status`, `seconds`, `sandbox`, `seeds`, `stdout`, `stderr`, `code_sha256` | |

Helpers: `compare_metrics`, `environment_changes`, `data_changes`, `list_reproductions(run_dir)`,
`new_reproduction_dir(run_dir)`, `format_report(report)`, `build_manifest`, `PROBE_CODE` / `parse_probe`.
