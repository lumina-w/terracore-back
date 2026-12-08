.PHONY: help dev test migrate sh db-shell check

help:
	@echo "TerraCore backend shortcuts (run from backend/)"
	@echo ""
	@echo "  make dev        Run dev server"
	@echo "  make test       Run all tests"
	@echo "  make migrate    Run migrations"
	@echo "  make check      Django system check"
	@echo "  make sh         Django shell"
	@echo "  make db-shell   PostgreSQL shell (Docker)"

dev:
	python manage.py runserver

test:
	python3 -m pytest --tb=short -q

migrate:
	python manage.py migrate

check:
	python manage.py check

sh:
	python manage.py shell

db-shell:
	docker compose exec db psql -U $$(grep DB_USER $(dir $(CURDIR)).env | cut -d= -f2) $$(grep DB_NAME $(dir $(CURDIR)).env | cut -d= -f2)
