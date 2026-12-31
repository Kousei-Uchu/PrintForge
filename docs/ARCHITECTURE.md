# How Forge is put together

A FastAPI app with a SQLite database and a plain JavaScript front end, serving one person on one PC (127.0.0.1).

| Folder | Holds |
|---|---|
| `app/main.py` | Builds the app |
| `app/api/routes` | HTTP endpoints, one file per area |
| `app/services` | The work: scanning (`asset_indexer`), matching, `assisted` (the product flow), `slicing`, `slicers`, `production` (costs), `render` (Blender), `shopify`, `agent` (local Ollama assistant), `scripting` |
| `app/services/jointlab` | Starts JointLab as a child process and hands it product files |
| `app/services/cast.py`, `obscast.py` | PC screen and live video for a headset |
| `app/models`, `alembic` | Database tables and migrations |
| `app/frontend` | `index.html` and one JavaScript file per page; no build step |
| `config` | `config.example.yaml` and rule files. Your copy is `config.yaml` |
| `data` | Database, renders, logs, exports. Never committed |
| `tests/unit` | pytest |

JointLab (https://github.com/Kousei-Uchu/JointLab) is a separate package installed from its `master` branch.
It finds joints and does all posing. Forge owns its process: nobody starts it by hand, and its port changes on each start.
Forge's data for it is in `data/jointlab`.

Settings can also come from environment variables, e.g. `FORGE__SERVER__PORT`. Secrets live only in the environment or `.env`.

Design history: `DECISIONS.md`. What exists: `IMPLEMENTATION_STATUS.md`. Plans: `ROADMAP.md`.
