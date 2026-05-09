# TerraCore — Backend API

Django REST Framework backend for TerraCore. **Production: [https://terracoreapp.co](https://terracoreapp.co)**

## Status

| Component | State |
|---|---|
| Backend API | ✅ Live on Hostinger VPS (`2.24.66.223`) |
| Frontend | ✅ Live — served via Nginx on same VPS |
| Mobile | ❌ Not built |

## Quick Start

```bash
git clone https://github.com/lumina-w/TerraCore-App-Backend
cd TerraCore-App-Backend/backend
cp .env.example .env
# Fill in .env — see comments inside for each var
```

**Dev (local DB only):**
```bash
cd ..                                   # repo root
docker compose up -d                    # starts PostgreSQL on :5432
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements/local.txt
python manage.py migrate
python manage.py runserver
```

**Prod (full stack):**
```bash
cd backend
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec web python manage.py migrate
```

## Links

- [DEPLOYMENT.md](DEPLOYMENT.md) — reproducible deploy steps for Hostinger VPS
- [CURRENT_STATE.md](CURRENT_STATE.md) — what exists, what's pending
- [repo-structure.md](repo-structure.md) — directory layout
- [CLAUDE.md](CLAUDE.md) — agent constraints and architecture rules
