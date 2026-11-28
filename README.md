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
