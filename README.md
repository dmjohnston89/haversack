# Haversack

A self-hosted library for your 3D models: it indexes scattered STL, slicer and archive collections across drives, finds duplicates by content hash, and never modifies your source files.

> Everything your printer might need, in one bag.

## Development setup

```
uv sync
cp haversack.example.toml haversack.toml
```

Edit `haversack.toml` (git-ignored): point each root at a real folder and set `data_dir` to a writable location. Haversack only writes under `data_dir`; source roots are read-only.

```
uv run pytest -v
uv run haversack version
```

## Frontend

The web UI lives in `frontend/` (React, Vite, TypeScript). It needs Node 24+.

```
cd frontend
npm install
npm run dev        # Vite dev server; proxies /api to http://127.0.0.1:8080
npm test -- --run  # unit tests
npm run build      # produces frontend/dist, which `haversack serve` serves at /
npm run gen:api    # regenerate src/api/schema.d.ts from a running server's OpenAPI
```

Run `uv run haversack serve` in another terminal for the API while developing.
