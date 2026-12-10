# Anchor Provenance Explorer demo

This is a static, read-only snapshot of one AQ-Health ETL execution.
It contains sanitized JSON fixtures and the explorer assets only. The
SQLite database, input data, artifacts, diagnostics, logs, credentials,
and evaluation ground truth are intentionally not included.

Serve this directory over HTTP (or publish it with GitHub Pages):

```bash
python -m http.server 8000 --directory demo
```

Then open `http://127.0.0.1:8000`. Query results are precomputed fixtures
for the selected snapshot.

The same directory is published by the repository's `Deploy provenance demo`
GitHub Actions workflow at
`https://uffescience.github.io/anchor/demos/dolap2027/`. GitHub Pages serves
these files as a read-only site and does not require Python, SQLite, an API
server, or any API key.
