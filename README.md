# env-drift

**Catch `.env.example` drift before it breaks production.**

`env-drift` scans your code for the environment variables it actually reads and compares them with your `.env.example`. If a variable is used but undocumented (or documented but dead), your CI fails.

- **Zero dependencies.** Pure Python standard library, Python 3.9+.
- **Fast and simple.** Regex based, no build step, no config required.
- **CI first.** Deterministic exit codes, JSON output, ready-made GitHub Action.
- **Polyglot.** JavaScript / TypeScript (including Vite's `import.meta.env`) and Python.

## Quickstart

```bash
pip install env-drift

# run from your project root
env-drift
```

That's it. It reads `.env.example`, scans `.`, and exits `1` if anything is out of sync.

## Example output

```text
env-drift 0.1.0
Comparing .env.example against . (4 files scanned)

[MISSING] 2 variables used in code but not defined in .env.example
  STRIPE_SECRET_KEY
    src/billing.js:1
    src/db.ts:2
  VITE_API_URL
    web/main.tsx:1

[UNUSED] 1 variable defined in .env.example but never used in code
  LEGACY_API_KEY  (.env.example:4)

[DUPLICATE] 1 variable defined more than once in .env.example
  DATABASE_URL  (lines 2, 5)

FAIL: drift detected (2 missing, 1 unused, 1 duplicate)
```

Colors are used only when stdout is a terminal, and never when `NO_COLOR` is set.

## What it detects

| Finding | Meaning | Fails the build |
| --- | --- | --- |
| `[MISSING]` | Used in code, absent from `.env.example` (with `file:line` references) | yes |
| `[UNUSED]` | Defined in `.env.example`, never used in code | yes (warning with `--allow-unused`) |
| `[DUPLICATE]` | Defined more than once in `.env.example` | yes |

### Supported access patterns

| Language | Extensions | Patterns |
| --- | --- | --- |
| JavaScript / TypeScript | `.js` `.jsx` `.ts` `.tsx` `.mjs` `.cjs` | `process.env.NAME`, `process.env['NAME']`, `process.env["NAME"]`, ``process.env[`NAME`]``, `import.meta.env.NAME` |
| Python | `.py` | `os.getenv("NAME")`, `os.environ.get("NAME")`, `os.environ["NAME"]`, `os.environ['NAME']` |

`.env.example` parsing handles `KEY=value`, `KEY=`, `export KEY=value`, comments, inline comments (`KEY=value # note`), and quoted values, including quoted values containing `#` and multi-line quoted values.

## CLI reference

```text
env-drift [--example FILE] [--src PATH] [--format {text,json}]
          [--strict | --allow-unused] [--ignore GLOB] [--ignore-vars NAMES]
          [--version]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--example FILE` | `.env.example` | Env template to compare against. |
| `--src PATH` | `.` | Directory (or single file) to scan. |
| `--format {text,json}` | `text` | Output format. |
| `--strict` | off | Unused variables count as drift. This is already the default; the flag lets you state it explicitly. |
| `--allow-unused` | off | Report unused variables as warnings only. Mutually exclusive with `--strict`. |
| `--ignore GLOB` | none | Extra glob or directory name to skip, matched against the path relative to `--src`. Repeatable. |
| `--ignore-vars NAMES` | none | Comma-separated variables to ignore (e.g. `NODE_ENV,CI`). Repeatable. |
| `--version` | | Print the version and exit. |

Always skipped: `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `dist`, `build`, `.next`, `coverage`. Binary, unreadable and very large (over 2 MB) files are skipped without errors.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | In sync (or only warnings because of `--allow-unused`) |
| `1` | Drift detected |
| `2` | Usage or configuration error (for example a missing `.env.example`) |

### Ignoring variables

Variables the platform provides (`NODE_ENV`, `CI`, `TZ`, ...) do not belong in `.env.example`. Ignore them with `--ignore-vars NODE_ENV,CI` or with a `.envdriftignore` file, one name per line:

```text
# provided by the runtime
NODE_ENV
CI   # set by GitHub Actions
```

The file is read from the current directory and from the `--src` directory. Ignored variables are excluded from every section of the report.

### JSON output

```bash
env-drift --format json
```

```json
{
  "version": "0.1.0",
  "example": ".env.example",
  "src": ".",
  "drift": true,
  "exit_code": 1,
  "unused_is_error": true,
  "summary": { "missing": 1, "unused": 0, "duplicates": 0, "files_scanned": 12, "files_skipped": 0 },
  "missing": [{ "name": "STRIPE_SECRET_KEY", "references": [{ "file": "src/db.ts", "line": 2 }] }],
  "unused": [],
  "duplicates": []
}
```

## GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: eitan3618/env-drift@v0.1.0
```

With options:

```yaml
- uses: actions/checkout@v4
- uses: eitan3618/env-drift@v0.1.0
  with:
    example: .env.example
    src: .
    allow-unused: "true"
    ignore-vars: NODE_ENV,CI
    ignore: |
      tests
      *.stories.tsx
```

| Input | Default | Description |
| --- | --- | --- |
| `example` | `.env.example` | Env template to compare against. |
| `src` | `.` | Directory to scan. |
| `format` | `text` | `text` or `json`. |
| `strict` | `false` | Same as `--strict`. Setting `strict` and `allow-unused` to `"true"` together fails the step with exit code 2. |
| `allow-unused` | `false` | Same as `--allow-unused`. Mutually exclusive with `strict`. |
| `ignore` | | Glob patterns to skip, one per line. |
| `ignore-vars` | | Comma-separated variable names to ignore. |
| `python-version` | `3.12` | Python used to run the tool. |

The action installs `env-drift` from the same ref you pin, so `@v0.1.0` always runs v0.1.0. It does this by running `pip install` on `$GITHUB_ACTION_PATH` on every run, which adds a small CI overhead (a few seconds for set-up and the install). If that matters, install from PyPI once and call `env-drift` yourself, as shown below.

### Other CI systems

```bash
pip install env-drift && env-drift
```

## Known limitations

env-drift reads source text with regular expressions. It does not parse code, so:

- Dynamic access (`process.env[name]`, `os.environ[key]`) is not detected.
- Destructuring (`const { API_URL } = process.env`) and aliases (`from os import getenv`) are not detected, so a variable read only that way is reported as unused. List such variables in `.envdriftignore`.
- Comment detection is a lightweight heuristic. `//` and `/* ... */` comments (including block comments spanning several lines) are skipped in JS/TS, and `#` comments in Python, while comment markers inside single-line string literals are respected. Strings that span several lines (template literals, Python docstrings) are not understood, so a comment marker inside one can hide the rest of a line.
- Only the languages in the table above are scanned. Other files (Go, Ruby, Dockerfiles, `docker-compose.yml`, ...) are ignored.
- Names are compared case-sensitively.

## Development

```bash
git clone https://github.com/eitan3618/env-drift
cd env-drift
python -m pip install -e . pytest ruff
python -m pytest              # or: python -m unittest discover -s tests
ruff check . && ruff format --check .
```

## License

[MIT](LICENSE)
