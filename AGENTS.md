# Notes for coding agents (Forge)

Local 3D-printing asset manager. Owner runs Windows; development often happens on Linux, so say what was not run on Windows.
Read `docs/ARCHITECTURE.md` first. Posing and joints live in the separate JointLab repo, not here.

## Commands
    scripts\setup.ps1 -Dev
    scripts\test.ps1                 # or: python -m pytest
    scripts\dev.ps1

## Rules
- Never modify or delete the owner's original files. Edits are made to copies.
- Forge writes to Shopify only through the approved write-back flow. Never add another path.
- No secrets in code, config YAML, logs or the front end.
- The server listens on 127.0.0.1 only. Headset access is through `adb reverse`.
- A database model change needs an Alembic migration; a test fails if they drift.
- Front end: plain JavaScript, no build step. Escape user text with `esc()`.
- Say plainly what was tested with stand-ins and what was never tried on real hardware or programs.

## When you change something
- Add or update a unit test.
- Update `docs/`, and add to `DECISIONS.md` if you depart from the spec or choose between designs.
- Bump the version in `pyproject.toml` for a release and note it in `IMPLEMENTATION_STATUS.md`.
- Deliver work as `git am` patches unless the owner asks otherwise.
