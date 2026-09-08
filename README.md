# ULTrecon

**A modular, async-first reconnaissance framework that fans out across passive OSINT sources, confirms what's actually live, and writes structured, machine-readable output — in one pass.**

![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Status](https://img.shields.io/badge/status-early%20(v0.1.0)-orange)
![Async](https://img.shields.io/badge/core-asyncio%20%2F%20aiohttp-informational)

> **Maturity:** ULTrecon is a focused personal tool for bug-bounty / pentest / HTB-style discovery, not a commercial product. The core pipeline runs end-to-end today; the [Roadmap](#roadmap--known-limitations) is honest about what's still rough.

---

## Problem & Motivation

Recon for bug bounty and pentest engagements usually means stitching several tools together by hand: one command for Certificate Transparency, another for the Wayback Machine, another for a wordlist brute-force, then a pile of `sort -u` and `httpx` to figure out which of those hosts actually respond. That workflow has three recurring problems:

- **It's sequential and slow.** Each source is hit one at a time, and a single flaky endpoint (crt.sh loves to return `502`) stalls the whole chain.
- **The output is unstructured.** You end up with a scratch directory of `.txt` files and no consistent record of *what was run, against what, with which settings*.
- **Passive sources are noisy.** Certificate Transparency and web archives happily hand you hostnames and URLs that stopped resolving years ago. Without a liveness gate, half your "findings" are dead.

ULTrecon fills that gap: it runs the passive sources **concurrently**, folds them into a single normalized set, **confirms liveness over HTTP(S)** before anything is treated as real, and emits a structured JSON manifest alongside the raw artifacts so a run is reproducible and pipeable into whatever comes next.

---

## Architecture

The pipeline is a three-stage fan-out → confirm → harvest flow. Each stage's output is persisted and becomes the next stage's input, so stages can also be run in isolation against previously saved artifacts.

```mermaid
flowchart TD
    A[Target domain] --> C1 & C2 & C3 & C4

    subgraph SRC[Enumeration phase - subdomain.py]
        direction LR
        C1[crt.sh<br/>Certificate Transparency]
        C2[Wayback CDX<br/>archived hostnames]
        C3[subfinder<br/>optional]
        C4[amass passive<br/>optional]
    end

    C1 & C2 & C3 & C4 --> N[Normalize and dedup<br/>set union, lowercase,<br/>suffix-filter to in-scope hosts]
    N --> S[(subdomains.txt)]

    S --> R[HTTP resolution - resolver.py<br/>probe https then http<br/>bounded by asyncio.Semaphore]
    R --> AL[(alive.txt)]

    AL --> H[Common Crawl harvest - commoncrawl.py<br/>latest 3 indexes x 2 scopes<br/>retry plus backoff]
    H --> FLT[Filter URLs to alive hosts only]
    FLT --> U[(urls.txt)]

    S & AL & U --> RPT[Report builder - orchestrator.py]
    RPT --> J[(report.json)]
    RPT --> TBL[Rich summary table<br/>plus ultrecon.log]
```

**Concurrency model at a glance:**

| Stage | Concurrency mechanism | Retry | Rate-limit guard |
|-------|----------------------|-------|------------------|
| Enumeration | `asyncio.gather` over crt.sh + Wayback + external subprocesses, `return_exceptions=True` | None (fail-soft to empty set) | Single request per source |
| Resolution | `asyncio.Semaphore(concurrency)`, unbounded `TCPConnector` | None | Semaphore caps in-flight hosts |
| Common Crawl | `asyncio.Semaphore(concurrency)` + `TCPConnector(limit_per_host=3)` | 3 attempts, linear backoff (`1.5s * attempt`), `404 → empty` | `limit_per_host` + backoff |

---

## Key Features

Every feature below maps to a real code path.

- **Concurrent passive enumeration** — crt.sh and the Wayback CDX API are queried in parallel with `asyncio.gather(..., return_exceptions=True)`, so one source failing never aborts the other (`ultrecon/modules/subdomain.py: SubdomainEnumerator.enumerate`).
- **Certificate Transparency ingestion** — pulls `crt.sh?q=%.<domain>&output=json`, splits multi-line `name_value` fields, strips wildcards (`*.`) and trailing dots (`_query_crtsh`).
- **Wayback hostname discovery** — queries the CDX API with `collapse=urlkey` and extracts hostnames from archived `original` URLs (`_query_wayback`).
- **Optional external tools, auto-detected** — `subfinder` and `amass enum -passive` are run only if present on `PATH` (`shutil.which`), so the tool degrades gracefully when they're absent (`_run_external_tools`). Disable entirely with `--no-external`.
- **Scope-correct dedup** — all sources are merged into a `set`, normalized, then **suffix-filtered** to only keep `domain` itself or `*.domain`, discarding cross-domain noise (crt.sh SAN entries frequently include unrelated hosts).
- **Liveness confirmation** — every candidate is probed over both `https://` and `http://` before it's counted as alive, bounded by a semaphore (`ultrecon/modules/resolver.py: HTTPResolver`).
- **Common Crawl URL harvesting with liveness gating** — queries the latest 3 CC indexes across two scope patterns, with retry/backoff, then **keeps only URLs whose host is in `alive.txt`** (`ultrecon/modules/commoncrawl.py`).
- **Structured JSON manifest** — each run writes `report.json` capturing tool name + version, the exact configuration used, and counts + paths for every artifact (`orchestrator._build_report`).
- **Per-domain output isolation** — all artifacts land under `output/<domain>/`, keeping targets from colliding.
- **Rich terminal UX + file logging** — live phase progress and a summary table via `rich`, plus a full timestamped log written to `output/<domain>/ultrecon.log` (`ultrecon/utils/logger.py`).
- **Composable phases** — run the whole pipeline (`--full`) or any single phase (`--enum` / `--resolve` / `--crawl`); skipped phases read their inputs from the previously saved `.txt` files.
- **Real console command** — installs as `ultrecon` via a packaging entry point; accepts the target domain positionally (`ultrecon example.com`) or with `-d/--domain`.

---

## How It Works

A realistic full run:

```bash
ultrecon example.com --full
```

Under the hood:

1. **Setup.** The CLI resolves which phases to run (`--full`, or any subset of `--enum/--resolve/--crawl`; with no phase flag it defaults to all three), creates `output/example.com/`, and wires up a logger that writes to both the terminal (Rich) and `output/example.com/ultrecon.log`.

2. **`[1/3] Enumeration.`** crt.sh and Wayback are queried concurrently. If `subfinder`/`amass` are installed and `--no-external` wasn't passed, they run too. All hostnames are lowercased, de-wildcarded, unioned into a set, and filtered so only `example.com` and `*.example.com` survive. Result → `subdomains.txt`.

3. **`[2/3] Resolution.`** Each subdomain is probed `https://` first, then `http://`, up to `--concurrency` hosts in flight at once. Anything that answers is recorded as a live endpoint. Result → `alive.txt`.

4. **`[3/3] Common Crawl harvest.`** ULTrecon fetches the CC index catalog (`collinfo.json`), picks the newest 3 indexes, and queries them for both `example.com/*` and `*.example.com/*`. Failed requests retry with backoff; a `404` is treated as "no data." Harvested URLs are then **filtered down to hosts that appeared in `alive.txt`**, so archived-but-dead hosts are dropped. Result → `urls.txt`.

5. **Report + summary.** A JSON manifest is written to `report.json`, and a Rich table prints artifact counts and paths.

What lands in `output/example.com/` afterward:

```text
output/example.com/
├── subdomains.txt    # unique, in-scope hostnames from all sources
├── alive.txt         # subset that responded over http(s), as full URLs
├── urls.txt          # archived URLs, filtered to alive hosts
├── report.json       # structured run manifest (config + counts + paths)
└── ultrecon.log      # full timestamped run log
```

> **Note on running single phases:** `--resolve` alone expects an existing `subdomains.txt`; `--crawl` alone expects an existing `alive.txt`. If the required input file is missing, the run exits with a clear error rather than silently producing nothing.

---

## Tech Stack

| Layer | Choice | Why |
|-------|--------|-----|
| Language | Python 3.12+ | Modern typing (`X \| None` unions, `dataclass(slots=True)`), `from __future__ import annotations` throughout |
| Async runtime | `asyncio` | Structured concurrency for I/O-bound network fan-out |
| HTTP client | `aiohttp` (`>=3.10,<4.0`) | Async sessions, connectors with per-host limits, client timeouts |
| Terminal UI / logging | `rich` (`>=13.9,<14.0`) | Progress output, summary tables, `RichHandler` logging |
| Packaging | `setuptools` / `pyproject.toml` | Editable install + `ultrecon` console-script entry point |
| Passive source: CT | [crt.sh](https://crt.sh) | Certificate Transparency logs — surfaces hosts that ever got a cert |
| Passive source: archives | [Wayback CDX](https://web.archive.org) | Historical hostnames seen by the Internet Archive |
| Passive source: web index | [Common Crawl](https://commoncrawl.org) | Archived *URLs* (paths, params) within scope |
| Optional external | `subfinder`, `amass` | Best-in-class enumeration engines, integrated rather than reimplemented |

No database, no web server, no framework — it's a self-contained CLI with two runtime dependencies.

---

## Design Decisions & Trade-offs

**Why async (`asyncio`/`aiohttp`) instead of threads or sequential requests.**
Recon is almost entirely I/O-bound: the process spends its time waiting on remote servers, not on CPU. The resolution phase probes hundreds of hosts, each of which may hang for the full timeout. Sequentially, 200 hosts at a 10s timeout is a worst case of ~33 minutes; with a semaphore of 50 that collapses to a small number of timeout windows. Async wins over threads here specifically because there's no CPU work to parallelize and thousands of mostly-idle sockets are far cheaper as coroutines than as OS threads — no thread-pool sizing, no GIL contention on the (nonexistent) compute, and cancellation/timeouts are first-class via `aiohttp.ClientTimeout`.

**Why crt.sh + Wayback + Common Crawl instead of brute-force alone.**
Each source surfaces something the others miss, and none of them touch the target during discovery:
- **crt.sh (Certificate Transparency)** finds hosts that ever obtained a TLS certificate — including internal-looking staging/sandbox names that were never meant to be guessable (`24jan2024sbox.example.com`, `al-gtdp-p-kong.example.com` are real shapes seen in testing). A wordlist would never guess those.
- **Wayback** contributes hostnames the Internet Archive has actually crawled — historical subdomains that may predate current DNS.
- **Common Crawl** is the only source here that yields **URLs**, not just hostnames — real paths, endpoints, and parameters worth probing later.

Brute-force enumeration is high-noise, high-traffic, and only finds dictionary-shaped names. The passive sources are quiet and surface the weird, high-value names — so ULTrecon leans on them and leaves active brute-force out of the default path.

**Why subfinder/amass are integrated, not reimplemented.**
They're mature, well-maintained tools with dozens of API-key-backed sources behind them. Reimplementing that would be a losing maintenance battle. ULTrecon shells out to them **only if they're on `PATH`** and folds their stdout into the same normalized set — a build-vs-integrate call that favors integration for solved problems, while keeping the tool fully functional (crt.sh + Wayback) when they're absent.

**Why the structured JSON report.**
The `.txt` files are the human-friendly artifacts; `report.json` is the machine-friendly manifest. It records the tool and version, a timestamp, the exact configuration a run used (phases, concurrency, timeout, external-tools flag), and a count + path for each artifact. That makes runs reproducible and lets a wrapper script or CI job discover *what to read next* without parsing prose. The deliberate trade-off: the JSON holds **counts and file pointers, not the full data** — consumers read the referenced `.txt` files for the actual hosts/URLs. That keeps the manifest small and stable, at the cost of not being a single self-contained blob (see [Roadmap](#roadmap--known-limitations)).

---

## Challenges Solved

- **Flaky, rate-limited third-party APIs.** crt.sh routinely returns `502`s (visible in real run logs) and Common Crawl indexes intermittently fail. The enumeration phase uses `return_exceptions=True` so a dead source degrades to an empty set instead of crashing the run; the Common Crawl harvester adds explicit retry with linear backoff (`1.5s * attempt`, 3 attempts) and treats `404` as "no data" rather than an error.
- **Normalizing inconsistent data across sources.** crt.sh returns newline-packed `name_value` fields with wildcards; Wayback returns full archived URLs; subfinder/amass return bare hostnames. Everything is funneled through the same normalization (lowercase, strip `*.`, strip trailing dots, extract hostname via `urlparse`) into one `set`.
- **Cross-domain noise from Certificate Transparency.** A single certificate's SAN list can include unrelated domains. The enumerator applies a strict suffix filter (`== domain or endswith .domain`) so only in-scope hosts survive.
- **Stale hosts and false positives from archival sources.** Wayback and Common Crawl surface things that died years ago. ULTrecon's answer is a **liveness gate**: subdomains only become "alive" if they respond over HTTP(S), and Common Crawl URLs are filtered to hosts that are in `alive.txt`. Archived-but-dead entries are dropped.
- **Concurrency without hammering targets or getting IP-banned.** Resolution is bounded by an `asyncio.Semaphore`; Common Crawl uses `TCPConnector(limit_per_host=3)` plus the semaphore and a DNS cache so the shared index infrastructure isn't flooded from one run.

---

## Scope, Ethics & Authorized Use

ULTrecon's **HTTP resolution phase actively probes hosts** (it sends real requests to the target's subdomains). Run it only against domains you own or are explicitly authorized to test — bug-bounty programs within their stated scope, engagements with a signed authorization, or your own lab/HTB targets. The passive enumeration and Common Crawl phases query third-party datasets rather than the target, but the tool as a whole is a reconnaissance instrument: you are responsible for complying with applicable laws, program scopes, and platform rules.

---

## Setup & Usage

**Requirements:** Python 3.12+, `pip`. Optionally `subfinder` and/or `amass` on your `PATH` for richer enumeration.

```bash
# clone, then:
python3 -m venv .venv
source .venv/bin/activate

# install as an editable package (gives you the `ultrecon` command)
pip install -e .
```

> Prefer not to install? `pip install -r requirements.txt` and run it as `python3 main.py ...` from the checkout — the shim behaves identically.

**Run the full pipeline:**

```bash
ultrecon example.com --full
# equivalently:
ultrecon -d example.com --full
# or, without installing:
python3 main.py example.com --full
```

**Common variations:**

```bash
# Passive-only enumeration, skip subfinder/amass
ultrecon example.com --enum --no-external

# Just confirm liveness (needs an existing subdomains.txt)
ultrecon example.com --resolve

# Just harvest archived URLs (needs an existing alive.txt)
ultrecon example.com --crawl

# Tune throughput / patience and get debug logs
ultrecon example.com --full --concurrency 20 --timeout 20 --verbose
```

**CLI options:**

| Flag / arg | Default | Description |
|------------|---------|-------------|
| `domain` (positional) | *(required)* | Target domain, e.g. `ultrecon example.com` |
| `-d, --domain` | — | Target domain (alternative to the positional form) |
| `--enum` | off | Run subdomain enumeration |
| `--resolve` | off | Run HTTP resolution |
| `--crawl` | off | Run Common Crawl harvesting |
| `--full` | — | Run all three phases (also the default if no phase flag is given) |
| `--no-external` | off | Disable `subfinder`/`amass` even if installed |
| `--concurrency` | `50` | Max concurrent network tasks (resolution + crawl) |
| `--timeout` | `10.0` | HTTP timeout in seconds (total, per request) |
| `--output-root` | `output` | Base directory for results |
| `--verbose` | off | Enable debug logging |
| `--version` | — | Print version and exit |

> `--concurrency` bounds the **resolution and Common Crawl** phases; the enumeration phase issues one request per source and isn't governed by it.

**Example `report.json`:**

```json
{
  "tool": "ULTrecon",
  "version": "0.1.0",
  "domain": "example.com",
  "generated_at": "2026-03-31T00:51:40.614440+00:00",
  "configuration": {
    "run_enum": true,
    "run_resolve": true,
    "run_crawl": true,
    "use_external_tools": false,
    "concurrency": 50,
    "timeout": 10.0,
    "output_dir": "output/example.com"
  },
  "results": {
    "subdomains": { "count": 4, "file": "output/example.com/subdomains.txt" },
    "alive_endpoints": { "count": 8, "file": "output/example.com/alive.txt" },
    "archived_urls": { "count": 0, "file": "output/example.com/urls.txt" }
  }
}
```

**Project structure:**

```text
.
├── main.py                     # dev shim: `python3 main.py ...`
├── pyproject.toml              # packaging + `ultrecon` console script
├── requirements.txt
├── LICENSE
├── README.md
└── ultrecon/                   # the package
    ├── __init__.py             # __version__
    ├── cli.py                  # CLI entrypoint: argparse, phase selection
    ├── core/
    │   └── orchestrator.py     # pipeline sequencing, report + summary rendering
    ├── modules/
    │   ├── subdomain.py        # crt.sh + Wayback + subfinder/amass
    │   ├── resolver.py         # async http(s) liveness probing
    │   └── commoncrawl.py      # CC index harvesting w/ retry + alive-host filter
    └── utils/
        └── logger.py           # Rich + file logging setup
```

---

## Roadmap / Known Limitations

Honest current state and the next things worth doing:

1. **Richer JSON report.** The manifest stores counts and file paths, not the data itself, and omits per-host detail (status codes, which source found each host, response titles). Embedding results — or emitting NDJSON — would make it directly consumable without side files.
2. **Smarter, source-attributed dedup.** Dedup is currently a set-union + suffix filter. Tracking *which source* surfaced each host, and normalizing `www.`/scheme variants further, would improve provenance and reduce near-duplicates.
3. **Rate-limit backoff tuning & retries everywhere.** Only the Common Crawl phase retries; crt.sh and Wayback fail soft on the first error. Lifting the retry-with-backoff logic into a shared HTTP layer — with jitter and `Retry-After` support — would recover more data from transient `502`s.
4. **More sources & active options.** Additional passive sources (e.g. other CT front-ends, DNS datasets) and an *opt-in* active brute-force/permutation phase would widen coverage — kept off by default to preserve the quiet, passive-first posture.
5. **Per-phase timeouts.** `--timeout` applies as a single total timeout to every phase including enumeration, where crt.sh can legitimately be slow; per-phase timeouts would be more forgiving.
6. **Tests.** The normalization and scope-filtering logic is pure and easy to break silently — it deserves a unit-test suite.

---

## License

MIT © 2026 Mohamed Seddik Ben Bait. See [LICENSE](LICENSE).
