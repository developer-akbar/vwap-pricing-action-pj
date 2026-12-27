---
description: Keep README.md synchronized whenever project setup, features, strategy defaults, APIs, or Pine Scripts change.
---

# README Maintenance Rule

Whenever you add, modify, or remove any of the following in this repository:
- A new page, tab, or major UI feature in `frontend/src/`
- A new backend API endpoint, dependency (`backend/requirements.txt`), or database/cache table (`backend/database.py`)
- Validated strategy parameter defaults (`backend/expired_options_service.py`, `frontend/src/components/ExpiredOptionsBacktester.tsx`, or `.pine` files)
- A new Pine Script version or changes to the two-chart workflow
- Local setup, environment, port, or FYERS authentication steps

You **MUST** update `README.md` in the **same commit** so that:
1. All setup commands, ports, file paths, and defaults in `README.md` remain accurate for a fresh clone.
2. The **Validated Strategy Defaults & Changelog** section records the milestone or parameter change concisely.
