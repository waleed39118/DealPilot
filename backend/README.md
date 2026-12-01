# DealPilot backend

API (`uvicorn app.main:create_app --factory`) and worker (`python -m app.workers.main`) for the
DealPilot sales automation platform. See `../docs/SETUP.md` for installation and configuration,
`../docs/ARCHITECTURE.md` for the design.

Development checks:

    pip install -e ".[dev]"
    ruff check . && ruff format --check . && mypy && pytest
