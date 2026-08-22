## What

## Which factory stage(s) (SF-code)

## Testing

- [ ] `ruff check .` clean
- [ ] `pytest tests/test_ticket_mode.py tests/test_noop_guard.py -q` green
- [ ] If touching `app/contracts.py` or a stage's artifact shape: confirmed provenance-hash chain still validates
