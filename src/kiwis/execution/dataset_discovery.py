"""Find real public datasets for an experiment and check that they can be loaded, before the engineer writes code.

Models asked to "download the real data" invent OpenML names and URLs. This module searches two open catalogues
(no API keys) and returns only candidates verified just now, with their real column names and a load snippet:

* OpenML: the list of active datasets (one request, cached per process) filtered by name; verified with the
  dataset's feature list and the first bytes of its ARFF file, which scripts load with ``read_openml``.
* Hugging Face Hub: dataset search restricted to CSV datasets (the sandbox has pandas but no pyarrow); verified by
  downloading the first bytes of the file and reading its header. Scripts download it with ``fetch``.

Everything is best effort: a network error just yields fewer (or no) candidates.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

OPENML_LIST = "https://www.openml.org/api/v1/json/data/list/status/active/limit/10000"
OPENML_FEATURES = "https://www.openml.org/api/v1/json/data/features/{did}"
OPENML_ARFF = "https://www.openml.org/data/v1/download/{file_id}"
# OpenML's CSV export (data/get_csv/<file id>) answers 404 since late 2026, the Parquet copy needs pyarrow (not in the
# sandbox) and sklearn's fetch_openml ARFF parser breaks with the sandbox's pandas: scripts read the ARFF file with
# this helper, which the engineer prompt shows and every OpenML candidate's loading code calls.
DATA_LOADER = '''import http.client, io, json, os, re, time, urllib.error, urllib.parse, urllib.request
import pandas as pd

def fetch(url, name=None):
    """Local path of the file at <url>, downloaded once into ./data/. Downloads are slow here: an interrupted download
    (dropped connection, or this script stopped by the time limit) is kept in a .part file and the next call, even
    in the next run, resumes it where it stopped."""
    path = os.path.join("data", name or re.sub(r"[^\\w.-]", "_", urllib.parse.urlparse(url).path.strip("/"))[-120:])
    if os.path.exists(path):
        return path
    os.makedirs("data", exist_ok=True)
    part = path + ".part"
    for _ in range(5):
        done = os.path.getsize(part) if os.path.exists(part) else 0
        print(f"downloading {url} from {done >> 20} MB...", flush=True)
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={done}-"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(part, "ab" if resp.status == 206 else "wb") as f:
                size = resp.headers.get("Content-Length")
                total = f.tell() + int(size) if size else None
                while chunk := resp.read(1 << 20):
                    f.write(chunk)
            if total and os.path.getsize(part) < total:
                continue  # the connection closed early without an error (read(n) just returns b""): resume
            break
        except urllib.error.HTTPError as e:
            if e.code == 416:  # nothing left to download
                break
            if e.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(10)  # too many requests or a busy server: wait and retry
        except (http.client.IncompleteRead, OSError):
            continue
    else:
        raise RuntimeError(f"{url}: download interrupted 5 times; run again to resume it")
    os.replace(part, path)  # no half-written file under the final name
    return path

def read_openml(data_id):
    """OpenML dataset <data_id> (the id in https://www.openml.org/d/<data_id>) as a DataFrame."""
    meta = fetch(f"https://www.openml.org/api/v1/json/data/{data_id}", f"openml_{data_id}.json")
    arff_url = json.load(open(meta))["data_set_description"]["url"]
    text = open(fetch(arff_url, f"openml_{data_id}.arff"), encoding="utf-8", errors="replace").read()
    head, body = re.split(r"(?im)^[ \\t]*@data[ \\t]*$", text, maxsplit=1)
    names = [next(g for g in m.groups() if g is not None) for m in
             re.finditer(r"(?im)^[ \\t]*@attribute[ \\t]+(?:'([^']*)'|\\"([^\\"]*)\\"|(\\S+))", head)]
    return pd.read_csv(io.StringIO(body), header=None, names=names, na_values=["?"], quotechar="'",
                       skipinitialspace=True, comment="%")'''
OPENML_LOADER = DATA_LOADER  # earlier name
HF_SEARCH = "https://huggingface.co/api/datasets?search={query}&filter=format:csv&limit=5"
HF_INFO = "https://huggingface.co/api/datasets/{id}?blobs=true"  # blobs: file sizes
HF_FILE = "https://huggingface.co/datasets/{id}/resolve/main/{path}"

MAX_INSTANCES = 1_000_000  # scripts subsample after loading; KDDCup99 (494 021 rows) and creditcard (284 807) fit
MAX_COLUMNS_SHOWN = 30
_STOPWORDS = {
    "a", "an", "the", "of", "for", "in", "on", "with", "and", "or", "to", "via", "using", "from", "by", "is", "are",
    "data", "dataset", "datasets", "based", "learning", "model", "models", "method", "methods", "approach", "novel",
    "improved", "improve", "improves", "improving", "prediction", "predicting", "analysis", "study", "towards",
    "effect", "effects", "than", "that", "this", "will", "can", "more", "better", "over", "into", "their", "when",
    "performance", "accuracy", "compared", "neural", "network", "networks", "deep", "machine", "task", "tasks",
}
_openml_catalogue: Optional[list[dict]] = None


@dataclass
class DatasetCandidate:
    source: str  # "openml" | "huggingface"
    name: str
    load: str  # Python that loads it into a DataFrame ``df``
    columns: list[str] = field(default_factory=list)
    rows: Optional[int] = None
    target: str = ""
    url: str = ""
    note: str = ""
    matched: str = ""  # the query that found it

    def to_dict(self) -> dict:
        return asdict(self)


def _dataset_name_parts(names) -> list[str]:
    """"ESOL (Delaney) dataset" -> ["ESOL", "Delaney"]."""
    parts: list[str] = []
    for ds in names or []:
        name = ds.get("name") if isinstance(ds, dict) else str(ds)
        for part in re.split(r"[()\[\],/;]| or | and ", str(name or "")):
            part = re.sub(r"\b(dataset|data set|benchmark|subset)\b", "", part, flags=re.IGNORECASE).strip(" -_.")
            if 2 < len(part) <= 40:
                parts.append(part)
    return parts


def _dedupe(terms: list[str], exclude=()) -> list[str]:
    seen = {t.lower() for t in exclude}
    out = []
    for t in terms:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def search_tiers(plan: dict, topic: str = "", hypothesis: str = "", names=(), limit: int = 8) -> tuple[list[str], list[str]]:
    """``(primary, fallback)`` search terms. Primary: dataset names (``names`` suggested for the hypothesis, then the
    plan's) and pairs of adjacent topic keywords ("credit card"). Fallback, used only when the primary terms find
    nothing: single keywords, which also match unrelated datasets ("graph" -> any graph dataset)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]+", topic or "")
    keep = [len(w) >= 3 and w.lower() not in _STOPWORDS for w in words]
    pairs = [f"{words[i]} {words[i + 1]}" for i in range(len(words) - 1) if keep[i] and keep[i + 1]][:2]
    primary = _dedupe(_dataset_name_parts(names) + _dataset_name_parts((plan or {}).get("datasets")) + pairs)[:limit]
    singles = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]+", f"{topic}\n{hypothesis}")
               if len(w) >= 4 and w.lower() not in _STOPWORDS]
    return primary, _dedupe(singles, exclude=primary)[:4]


def search_terms(plan: dict, topic: str = "", hypothesis: str = "", names=(), limit: int = 8) -> list[str]:
    """All search terms, primary first (see ``search_tiers``)."""
    primary, fallback = search_tiers(plan, topic, hypothesis, names, limit)
    return (primary + fallback)[:limit]


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]


def _openml_match(name: str, term: str) -> int:
    """0 = no match, 2 = same name, 1 = a name token starts with the term (or the term contains the whole name)."""
    n, t = re.sub(r"[^a-z0-9]", "", name.lower()), re.sub(r"[^a-z0-9]", "", term.lower())
    if not t or not n:
        return 0
    if n == t:
        return 2
    if len(t) >= 4 and any(tok.startswith(t) for tok in _tokens(name)):
        return 1
    if len(n) >= 5 and n in t:
        return 1
    return 0


# words in a dataset name that do not change what the data is about
_GENERIC_NAME_WORDS = {
    "subset", "full", "small", "mini", "tiny", "large", "clean", "cleaned", "processed", "preprocessed", "original",
    "raw", "train", "training", "test", "data", "dataset", "datasets", "csv", "binary", "multiclass", "balanced",
    "imbalanced", "sample", "sampled", "version", "final", "main", "all", "split", "public", "benchmark", "analysis",
    "detection", "classification", "prediction", "regression", "moleculenet", "uci", "openml", "kaggle",
}


def context_tokens(*texts) -> set[str]:
    """Lower-case words of the topic, hypothesis and dataset names, for ``fits_context``."""
    out: set[str] = set()
    for text in texts:
        if isinstance(text, (list, tuple)):
            out |= context_tokens(*text)
        elif isinstance(text, dict):
            out |= context_tokens(text.get("name", ""))
        elif text:
            out.update(_tokens(str(text)))
    return out


def fits_context(name: str, term: str, context: set[str]) -> bool:
    """Whether a dataset found by a partial name match is about the experiment: every word of its name that the search
    term does not explain is a number, a generic word ("subset", "full") or a word of the topic/hypothesis/dataset
    names. Real runs: "KDD-CUP" found KDDCup09_appetency (a churn-marketing table) for intrusion detection, "imdb" found
    IMDB.drama (movie genres) for sentiment, "MNIST" found MindBigData2022_MNIST (EEG signals) for digit images."""
    t = re.sub(r"[^a-z0-9]", "", term.lower())

    def known(word: str) -> bool:
        return (not word or word.isdigit() or len(word) <= 2 or word in _GENERIC_NAME_WORDS
                or any(c == word or (len(word) >= 5 and len(c) >= 5 and c[:5] == word[:5]) for c in context))

    for tok in _tokens(name):
        if t and tok in t:
            continue
        rest = tok.replace(t, " ").split() if t and t in tok else [tok]
        if not all(known(r) for r in rest):
            return False
    return True


def _quality(entry: dict, key: str) -> Optional[int]:
    for q in entry.get("quality") or []:
        if q.get("name") == key:
            try:
                return int(float(q.get("value")))
            except (TypeError, ValueError):
                return None
    return None


def openml_matches(catalogue: list[dict], terms: list[str], limit: int = 3,
                   context: Optional[set[str]] = None) -> list[dict]:
    """Catalogue entries whose name matches a term; generated variants (BNG(...)) and huge datasets are skipped, and
    of several versions of a name the first is kept. With ``context`` (see ``context_tokens``) a partial match must
    also fit the experiment (``fits_context``)."""
    best: dict[str, tuple[tuple, dict, str]] = {}  # name -> (rank, entry, term); lower rank is better
    for order, term in enumerate(terms):
        for entry in catalogue:
            name = str(entry.get("name", ""))
            if name.startswith("BNG(") or (_quality(entry, "NumberOfInstances") or 0) > MAX_INSTANCES:
                continue
            score = _openml_match(name, term)
            if not score or (score == 1 and context is not None and not fits_context(name, term, context)):
                continue
            rank = (-score, order, entry.get("version", 1))
            if name.lower() not in best or rank < best[name.lower()][0]:
                best[name.lower()] = (rank, entry, term)
    ranked, families = [], set()
    for rank, entry, term in sorted(best.values(), key=lambda b: b[0]):
        # a partial match brings whole families of variants (KDDCup09_appetency/_churn/_upselling for "KDD-CUP",
        # mnist_784/mnist_rotation): keep one per family so other sources still get a place
        family = re.split(r"[_(]", str(entry.get("name", "")).lower())[0]
        if rank[0] == -1:
            if family in families:
                continue
            families.add(family)
        ranked.append((entry, term))
    return [dict(entry, _matched=term) for entry, term in ranked[:limit]]


def arff_columns(sample: bytes) -> list[str]:
    """Attribute names from the first bytes of an ARFF file, as ``read_openml`` names the columns. [] when the header
    is cut before ``@data`` or the data are sparse (``{index value, ...}`` rows, which ``read_openml`` cannot read)."""
    text = sample.decode("utf-8", errors="replace")
    parts = re.split(r"(?im)^[ \t]*@data[ \t]*$", text, maxsplit=1)
    if len(parts) < 2:
        return []
    rows = [line.strip() for line in parts[1].splitlines() if line.strip() and not line.strip().startswith("%")]
    if rows and rows[0].startswith("{"):
        return []
    return [next(g for g in m.groups() if g is not None) for m in
            re.finditer(r"(?im)^[ \t]*@attribute[ \t]+(?:'([^']*)'|\"([^\"]*)\"|(\S+))", parts[0])]


def csv_header(sample: bytes, path: str) -> list[str]:
    """Column names from the first bytes of a CSV/TSV file."""
    return csv_sample(sample, path)[0]


def headerless(columns: list[str]) -> bool:
    """The first row is data, not column names (a file without header): a "name" that is a number, a sentence or a
    printed array. pandas would turn that row into column names and the script would read the label as text."""
    def data_like(name: str) -> bool:
        name = str(name).strip()
        try:
            float(name)
            return True
        except ValueError:
            return len(name) > 60 or name.startswith("[") or len(name.split()) > 6
    return any(data_like(c) for c in columns)


def csv_sample(sample: bytes, path: str) -> tuple[list[str], list[str]]:
    """(column names, numeric columns) from the first bytes of a CSV/TSV file. A column is numeric when every value in
    the complete sample rows parses as a number. ([], []) without at least one data row."""
    text = sample.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) < 2:  # a header alone (or nothing) is not a usable dataset
        return [], []
    delimiter = "\t" if path.lower().endswith((".tsv", ".tsv.gz")) or lines[0].count("\t") > lines[0].count(",") else ","
    try:
        rows = list(csv.reader(io.StringIO("\n".join(lines[:-1] if len(lines) > 2 else lines)), delimiter=delimiter))
    except csv.Error:
        return [], []
    header = [c.strip() for c in rows[0]] if rows else []
    columns = [c for c in header if c]
    data = [r for r in rows[1:200] if len(r) == len(header)]  # the last line may be cut by the byte limit

    def number(v: str) -> bool:
        try:
            float(v)
            return True
        except ValueError:
            return False

    numeric = [h for i, h in enumerate(header) if h and data
               and all(number(r[i].strip()) for r in data if r[i].strip()) and any(r[i].strip() for r in data)]
    return columns, numeric


# Downloads from the sandbox measured 0.25-0.4 MB/s (Hugging Face and OpenML alike). Scripts download with ``fetch``,
# which resumes an interrupted download in the next attempt, so a file that needs more than one attempt's time limit
# still arrives: 160 MB (the 150 MB Kaggle creditcard.csv) takes two or three attempts. Larger files are skipped.
MAX_FILE_BYTES = 160 * 1024 * 1024
SLOW_FILE_BYTES = 60 * 1024 * 1024  # more than one attempt to download: the candidate says so


def _hf_files(info: dict) -> list[tuple[str, Optional[int]]]:
    """(path, size) of the CSV/TSV files of a dataset small enough for the sandbox, the likely main file first."""
    files = [(s.get("rfilename", ""), s.get("size")) for s in info.get("siblings") or []]
    files = [(f, size) for f, size in files if f.lower().endswith((".csv", ".tsv")) and not f.startswith(".")
             and not (isinstance(size, int) and size > MAX_FILE_BYTES)]
    def rank(fs):
        name = fs[0].lower()
        return (0 if re.search(r"train|full|all", name) else 2 if re.search(r"test|valid|dev", name) else 1, len(name))
    return sorted(files, key=rank)


def _size(size: int) -> str:
    return f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, round(size / 1e3))} KB"


class DatasetFinder:
    """``await DatasetFinder()(plan, topic, hypothesis)`` -> verified candidates (at most ``max_candidates``)."""

    def __init__(self, timeout: float = 20.0, max_candidates: int = 4, get=None):
        self._timeout = timeout
        self._max = max_candidates
        self._get_override = get  # tests inject a fake: async (url, max_bytes) -> bytes

    async def _get(self, url: str, max_bytes: Optional[int] = None) -> bytes:
        if self._get_override is not None:
            return await self._get_override(url, max_bytes)
        import httpx

        headers = {"User-Agent": "KiwisResearch/1.0"}
        if max_bytes:
            headers["Range"] = f"bytes=0-{max_bytes - 1}"
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True, headers=headers) as client:
            if not max_bytes:
                resp = await client.get(url)
                resp.raise_for_status()
                return resp.content
            # servers that ignore Range (the OpenML CSV export answers 200 with the whole file) must not make us
            # download hundreds of MB to read a header: stop reading at max_bytes
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= max_bytes:
                        break
                return b"".join(chunks)[:max_bytes]

    async def _json(self, url: str):
        import json
        return json.loads(await self._get(url))

    async def __call__(self, plan: dict, topic: str = "", hypothesis: str = "", names=()) -> list[DatasetCandidate]:
        """``names``: dataset names suggested for the hypothesis (searched first). Single topic keywords are not
        searched: in practice they only matched unrelated datasets ("graph" -> scene graphs), which misled the
        engineer more than no candidate at all."""
        primary, _ = search_tiers(plan, topic, hypothesis, names)
        context = context_tokens(topic, hypothesis, list(names or []), list((plan or {}).get("datasets") or []))
        return await self._search(primary, context) if primary else []

    async def _search(self, terms: list[str], context: Optional[set[str]] = None) -> list[DatasetCandidate]:
        results = await asyncio.gather(self._openml(terms, context), self._huggingface(terms, context),
                                       return_exceptions=True)
        found: list[DatasetCandidate] = []
        for r in results:
            if isinstance(r, Exception):
                logger.warning("dataset search failed: %s", r)
            else:
                found += r
        # the plan's own names come first in ``terms``: order candidates by the term that found them
        order = {t: i for i, t in enumerate(terms)}
        found.sort(key=lambda c: order.get(c.matched, len(order)))
        return found[: self._max]

    async def _openml(self, terms: list[str], context: Optional[set[str]] = None) -> list[DatasetCandidate]:
        return await self._verify_openml(openml_matches(await self._openml_catalogue(), terms, context=context))

    async def _openml_catalogue(self) -> list[dict]:
        """All active OpenML datasets (~5 MB, one request); cached per process except with an injected fetcher."""
        global _openml_catalogue
        if _openml_catalogue is not None and self._get_override is None:
            return _openml_catalogue
        try:
            listing = await self._json(OPENML_LIST)
        except Exception as exc:  # noqa: BLE001 - one retry: a transient failure here loses every OpenML candidate
            logger.info("OpenML catalogue failed (%s), retrying", exc)
            await asyncio.sleep(2)
            listing = await self._json(OPENML_LIST)
        catalogue = (listing.get("data") or {}).get("dataset") or []
        if self._get_override is None:
            _openml_catalogue = catalogue
        return catalogue

    async def _verify_openml(self, entries: list[dict]) -> list[DatasetCandidate]:
        """Loaded from the ARFF file with ``read_openml`` (see ``DATA_LOADER``); verified by reading the header of
        that same file (first bytes only)."""
        out = []
        for e in entries:
            did, file_id = e.get("did"), e.get("file_id")
            if not file_id:
                continue
            try:
                feats = (await self._json(OPENML_FEATURES.format(did=did))).get("data_features", {}).get("feature", [])
                columns = arff_columns(await self._get(OPENML_ARFF.format(file_id=file_id), max_bytes=262144))
            except Exception as exc:  # noqa: BLE001 - unverifiable -> skipped
                logger.info("OpenML %s not verified: %s", did, exc)
                continue
            target = next((f.get("name", "") for f in feats if f.get("is_target") == "true"), "")
            if not columns:
                continue
            rows = _quality(e, "NumberOfInstances")
            out.append(DatasetCandidate(
                source="openml", name=f"{e.get('name')} (OpenML id {did}, version {e.get('version', 1)})",
                load=f"df = read_openml({did})  # read_openml: the helper in the instructions (copy it into the script)",
                note=f"{rows} rows: subsample after loading" if rows and rows > 50_000 else "",
                columns=columns, rows=rows, target=target,
                url=f"https://www.openml.org/d/{did}", matched=e.get("_matched", "")))
        return out

    async def _huggingface(self, terms: list[str], context: Optional[set[str]] = None) -> list[DatasetCandidate]:
        import urllib.parse

        out, seen = [], set()
        for term in terms[:4]:  # the first verified hit of each term: different datasets, not copies of one
            try:
                hits = await self._json(HF_SEARCH.format(query=urllib.parse.quote(term)))
            except Exception as exc:  # noqa: BLE001
                logger.info("HF search %r failed: %s", term, exc)
                continue
            for hit in hits[:3]:
                ds_id = hit.get("id", "")
                if not ds_id or ds_id in seen or hit.get("gated") or hit.get("private") or hit.get("disabled"):
                    continue
                # the Hub search also matches the author ("davis" -> Davis/Swahili-tweet-sentiment): the term must be
                # in the dataset's own name
                if re.sub(r"[^a-z0-9]", "", term.lower()) not in re.sub(r"[^a-z0-9]", "", ds_id.split("/")[-1].lower()):
                    continue
                # ... and be about the experiment: "credit card" also finds credit-card-clients (payment defaults)
                if context is not None and not fits_context(ds_id.split("/")[-1], term, context):
                    continue
                seen.add(ds_id)
                candidate = await self._verify_hf(ds_id, term)
                if candidate:
                    out.append(candidate)
                    break
            if len(out) >= 3:
                break
        return out

    async def _verify_hf(self, ds_id: str, term: str) -> Optional[DatasetCandidate]:
        try:
            info = await self._json(HF_INFO.format(id=ds_id))
            files = _hf_files(info)
            if not files:
                return None
            path, size = files[0]
            url = HF_FILE.format(id=ds_id, path=path)
            columns, numeric = csv_sample(await self._get(url, max_bytes=65536), path)
        except Exception as exc:  # noqa: BLE001
            logger.info("HF %s not verified: %s", ds_id, exc)
            return None
        if not columns or not numeric or headerless(columns):  # no numeric column: text/QA data; or no header row
            return None
        sep = ', sep="\\t"' if path.lower().endswith(".tsv") else ""
        notes = [f"file size: {_size(size)}" if isinstance(size, int) else ""]
        if isinstance(size, int) and size > SLOW_FILE_BYTES:
            notes.append(f"the download takes about {round(size / 0.3e6 / 60)} min, more than one attempt: fetch resumes it")
        license_ = (info.get("cardData") or {}).get("license")
        notes.append(f"license: {license_}" if license_ and license_ != "unknown" else "")
        notes.append("other files: " + ", ".join(f for f, _ in files[1:4]) if len(files) > 1 else "")
        note = "; ".join(n for n in notes if n)
        return DatasetCandidate(source="huggingface", name=f"{ds_id} ({path})",
                                load=f'df = pd.read_csv(fetch("{url}"){sep})  # fetch: the helper in the instructions',
                                columns=columns, url=url, note=note, matched=term)


_LABEL = re.compile(r"^(?:label|labels|target|class|y|outcome|attack|attack_type|attack_cat|fraud|is_fraud|churn|"
                    r"sentiment|rating|income|income_bracket|diagnosis|default|survived|category)$", re.IGNORECASE)


def label_columns(columns: list[str]) -> list[str]:
    """Columns whose name says they are the label (``target``, ``attack_type``, ``class`` ...)."""
    return [c for c in columns if _LABEL.match(str(c).strip())]


def shown_columns(columns: list[str]) -> str:
    """The column list for the prompt. A long list shows its head and its TAIL: the label is usually last, and a
    script that cannot see it guesses one (``df['label']``), fails with a KeyError and falls back to synthetic data."""
    if len(columns) <= MAX_COLUMNS_SHOWN:
        return ", ".join(columns)
    tail = 8
    head = MAX_COLUMNS_SHOWN - tail
    return (", ".join(columns[:head]) + f", ... ({len(columns) - MAX_COLUMNS_SHOWN} more) ..., "
            + ", ".join(columns[-tail:]))


def format_candidates(candidates: list[DatasetCandidate]) -> str:
    """The prompt block that lists verified datasets for the engineer."""
    if not candidates:
        return ""
    lines = ["VERIFIED DATASETS (found in public catalogues and checked just now: they exist and load; the column names "
             "are the real ones). Use the one that fits the hypothesis, with this exact loading code; if none fits, "
             "say so in a comment and use another real source:"]
    for i, c in enumerate(candidates, 1):
        target = c.target or ", ".join(label_columns(c.columns))
        meta = [f"rows: {c.rows}" if c.rows else "",
                (f"target column: {c.target}" if c.target else f"likely label column(s): {target}" if target else ""),
                c.note]
        cols = shown_columns(c.columns)
        lines.append(f"\n{i}. {c.name} [{c.source}] {c.url}\n   columns ({len(c.columns)}): {cols}"
                     + "".join(f"\n   {m}" for m in meta if m)
                     + "\n   load:\n" + "\n".join("     " + l for l in c.load.splitlines()))
    return "\n".join(lines)


async def find_datasets(plan: dict, topic: str = "", hypothesis: str = "", names=()) -> list[DatasetCandidate]:
    """Default finder used by the engineer when the sandbox has internet access."""
    return await DatasetFinder()(plan, topic, hypothesis, names)
