# Haversack

*Whatever you're looking for is always on top.*

Haversack is a self-hosted library for 3D-print models, built mainly for resin tabletop miniatures. It indexes the folders you already have, finds duplicates by content, and (in later milestones) groups loose files into models and variants that you can browse, search and share.

> **Status: early development.** Milestone 2 works: the scanner, the index and the duplicate report, from the command line and in a web UI. Docker, logins, grouping and browsing come next. See the [roadmap](#roadmap).

## Principles

- **Organize records, never files.** All structure (models, variants, creators, tags) lives in Haversack's database. Your folders stay exactly as they are.
- **Sources are read-only.** Haversack never writes, moves, renames or deletes anything in a source folder. A test checks this, and in Docker every source is mounted read-only.
- **Files are identified by content.** Two files with the same BLAKE2b hash are one file, wherever they live. Duplicates are reported, never deleted automatically.

## What works today

- **Incremental scanning** of any number of source folders ("roots"), each with its own priority, include/exclude globs and extension allowlist. Junk files (`__MACOSX`, `._*`, `Thumbs.db`, `#recycle` …) are skipped.
- **Resumable hashing.** A cheap fingerprint of every file comes first; only files that might be duplicates get a full hash.
- **A duplicate report** with wasted space, a primary copy chosen by priority, flags for leftover areas (`_cleanup`, `[extracted]` …), filters by root, kind, size and folder pair, and CSV export.
- **A web UI** (Duplicates, Sources, Jobs) served by the same process.

On a real library of about 75,000 files across a NAS and three local folders, the first scan took about 3 minutes. Hashing the duplicate candidates took 2¼ hours over SMB and found 54 GB of exact duplicates. The details are in [docs/milestones/m2-verification.md](docs/milestones/m2-verification.md).

## Quick start

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you) and Node.js 24+ to build the web UI.

```bash
git clone https://github.com/dmjohnston89/haversack.git
cd haversack
uv sync

# Build the web UI (once, and after frontend changes)
cd frontend && npm ci && npm run build && cd ..

# Configure your source folders
cp haversack.example.toml haversack.toml   # then edit it; it is git-ignored

uv run haversack db init
uv run haversack scan        # walks every enabled root, read-only
uv run haversack hash        # fingerprints, then full-hashes duplicate candidates
uv run haversack serve       # open http://127.0.0.1:8080
```

Haversack looks for its config at `--config`, then `$HAVERSACK_CONFIG`, then `./haversack.toml`. It writes only inside `data_dir`, and refuses to start if `data_dir` lies inside one of your roots.

Run `uv run haversack --help` to see every command.

## Development

```bash
uv run pytest                 # backend tests
cd frontend && npm test -- --run   # frontend tests (Vitest)
cd frontend && npm run dev         # Vite dev server; proxies /api to 127.0.0.1:8080
npm run gen:api               # regenerate the typed API client (with `haversack serve` running)
```

**Stack:**
- **Backend:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, SQLite (WAL) and a Typer CLI.
- **Frontend:** React and TypeScript with Vite, TanStack Query and TanStack Table.

Design notes and implementation plans are in [`docs/superpowers/`](docs/superpowers/).

## Roadmap

| Milestone | Scope | Status |
|---|---|---|
| 1 | Design and plan | ✅ |
| 2 | Scanner, index, duplicate report | ✅ |
| 3 | Docker (arm64/amd64), Cloudflare Access logins, one-time consolidation, archive unpacking, grouping and review inbox, near-duplicates | next |
| 4 | Seed categories and creators from a curated folder | |
| 5 | Full library import in batches | |
| 5b | Optional AI-assisted suggestions | |
| 6 | Browse and search, thumbnails, 3D viewer, downloads | |
| 7 | Print plates and campaign links | |
| 8 | Optional physical dedup tool (dry run first, item-by-item approval) | |

## License

[MIT](LICENSE)
