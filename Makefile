.PHONY: gen test install serve

install:
	python3 -m venv .venv
	./.venv/bin/pip install -e ".[dev]"

gen:
	./scripts/generate_parser.sh

test:
	./.venv/bin/python -m pytest -q

serve:
	PLSQL_ROOT?=samples ./.venv/bin/plsql-mcp
