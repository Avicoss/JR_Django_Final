.PHONY: up down migrate test lint typecheck shell

up:
	docker compose up -d --build

down:
	docker compose down

migrate:
	docker compose exec web python manage.py migrate

test:
	docker compose exec web pytest

lint:
	uv run ruff check src tests manage.py && uv run ruff format --check src tests manage.py

typecheck:
	uv run mypy src

shell:
	docker compose exec web python manage.py shell
