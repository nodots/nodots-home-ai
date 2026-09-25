SHELL := /bin/bash
HOME_AI_DATA ?= $(HOME)/home-ai
export HOME_AI_DATA
PYTEST_ARGS ?=

# Paths are used unquoted so that `make -n` prints them verbatim; a data root
# containing whitespace is not supported.
COMPOSE := docker compose --env-file $(HOME_AI_DATA)/.env
ENV_FILE := $(HOME_AI_DATA)/.env

.PHONY: init venv up down ps logs pull test gate lint

init:
	mkdir -p $(HOME_AI_DATA)/{homeassistant,whisper,piper,ollama}
	@if [ -f $(ENV_FILE) ]; then \
	  echo "init: $(ENV_FILE) exists, leaving it untouched"; \
	else \
	  if [ ! -f .env.example ]; then \
	    echo "init: .env.example not found in $(CURDIR); cannot create $(ENV_FILE)" >&2; \
	    exit 1; \
	  fi; \
	  if ! grep -q '^HOME_AI_DATA=' .env.example; then \
	    echo "init: .env.example has no HOME_AI_DATA= line; not writing $(ENV_FILE)" >&2; \
	    exit 1; \
	  fi; \
	  sed 's|^HOME_AI_DATA=.*|HOME_AI_DATA=$(abspath $(HOME_AI_DATA))|' .env.example > $(ENV_FILE).tmp; \
	  mv $(ENV_FILE).tmp $(ENV_FILE); \
	  echo "init: wrote $(ENV_FILE) from .env.example"; \
	fi

venv:
	python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

up:
	$(COMPOSE) up -d

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs

pull:
	$(COMPOSE) pull

test:
	.venv/bin/pytest -m "not gate" $(PYTEST_ARGS)

gate:
	.venv/bin/pytest -m gate $(PYTEST_ARGS)

lint:
	.venv/bin/ruff check .
