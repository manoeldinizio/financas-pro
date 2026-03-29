.PHONY: test lint format security install dev

install:
	pip install -r requirements.txt
	pip install pytest pytest-cov ruff pre-commit

dev: install
	pre-commit install
	@echo "✅ Development environment ready"

test:
	pytest -v --tb=short

test-cov:
	pytest --cov=. --cov-report=html --cov-report=term-missing
	@echo "📊 Coverage report: htmlcov/index.html"

lint:
	ruff check .

format:
	ruff format .

fix:
	ruff check --fix .

security:
	pip-audit --strict

all: lint test security
	@echo "✅ All checks passed"
