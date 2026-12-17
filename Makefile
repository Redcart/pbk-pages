.PHONY: install
install:
	@echo "Installing dependencies..."
	@uv sync --dev
	@echo "Dependencies installed."

.PHONY: pre-commit
pre-commit:
	@uv run pre-commit run --all-files

.PHONY: tests
tests:
	@uv run pytest tests

.PHONY: ruff
ruff:
	@uv run ruff check .

# one-time per clone: run the pre-commit hooks automatically on `git commit`
.PHONY: hooks
hooks:
	@uv run pre-commit install

.PHONY: serve
serve:
	@uv run mkdocs serve

.PHONY: build
build:
	@uv run mkdocs build --strict

# Generate the dbt docs from ../pbk-dbt against dev, scrub them, write docs/dbt-docs/.
# Review `git diff docs/dbt-docs` before committing: this repository is public.
.PHONY: dbt-docs
dbt-docs:
	@test -n "$(GCP_PROJECT_ID)" || (echo "GCP_PROJECT_ID not set (dev project; direnv allow?)" && exit 1)
	@cd ../pbk-dbt && uv run dbt docs generate --profiles-dir .
	@uv run python scripts/scrub_dbt_docs.py ../pbk-dbt/target docs/dbt-docs
