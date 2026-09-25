SHELL := /bin/bash
HOME_AI_DATA ?= $(HOME)/home-ai
export HOME_AI_DATA
PYTEST_ARGS ?=

.PHONY: venv test gate lint

venv:
	python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

test:
	.venv/bin/pytest -m "not gate" $(PYTEST_ARGS)

gate:
	.venv/bin/pytest -m gate $(PYTEST_ARGS)

lint:
	.venv/bin/ruff check .
