# universal-connectors

## Tests

GitHub Actions runs CI on every pull request.

```bash
bash scripts/ci.sh
```

Add new tests under `tests/`. CI runs that pytest suite on each pull request. When `scripts/test.sh` is present, CI runs that project suite too.
