# PY: this repository's .venv when present, else python3 from PATH. Override with: make PY=/path/to/python
PY ?= $(firstword $(wildcard .venv/bin/python) python3)
BIN := $(dir $(PY))
RUFF ?= $(if $(wildcard $(BIN)ruff),$(BIN)ruff,ruff)
MYPY ?= $(if $(wildcard $(BIN)mypy),$(BIN)mypy,mypy)
# Extra checker lint --deep arguments, e.g. --repo galaxyproject/tools-iuc=PATH
DEEP_ARGS ?=
# docs-serve: the local port for the docsify site
DOCS_PORT ?= 8351
# vendor-sync: the Galaxy commit to vendor tools/_vendor/galaxy_tool_patches/ from (a full SHA), and its git remote
GALAXY_REF ?=
GALAXY_REMOTE ?= https://github.com/galaxyproject/galaxy.git
# parity: --deep (each patch file's deep lint too) when there are content clones where deep lint looks for them:
# $(TOOL_PATCHES_CLONES) when that is set, else .clones/
PARITY_ARGS ?= $(if $(wildcard $(if $(TOOL_PATCHES_CLONES),$(TOOL_PATCHES_CLONES),.clones)/*),--deep)

export PYTHONDONTWRITEBYTECODE := 1

.PHONY: help lint ruff mypy lint-patches lint-deep test parity format digest vendor-sync docs-serve

help:
	@echo "lint         ruff, ruff format --check, mypy, and lint of every patch file"
	@echo "lint-deep    lint, plus evaluate each file on the contents it names (needs content clones; DEEP_ARGS=\"--repo OWNER/NAME=PATH\")"
	@echo "test         the tests of the lint rules (tests/)"
	@echo "parity       compare Galaxy's tool patch package with our tooling and print every difference (PARITY_ARGS=--deep)"
	@echo "vendor-sync  re-vendor Galaxy's tool patch package at a commit (GALAXY_REF=SHA [GALAXY_REMOTE=URL])"
	@echo "format       ruff --fix and ruff format"
	@echo "digest       print the digest collection.yml should carry"
	@echo "docs-serve   serve the docsify documentation site on http://127.0.0.1:$(DOCS_PORT)/ (DOCS_PORT=N)"
	@echo "PY=$(PY)"

lint: ruff mypy lint-patches

ruff:
	$(RUFF) check --no-cache tools tests
	$(RUFF) format --no-cache --check tools tests

mypy:
	$(MYPY) --cache-dir=/dev/null

lint-patches:
	$(PY) -I -B tools/checker.py lint

lint-deep:
	$(PY) -I -B tools/checker.py lint --deep $(DEEP_ARGS)

test:
	$(PY) -I -B -m unittest discover -s tests

parity:
	$(PY) -I -B tests/test_galaxy_parity.py $(PARITY_ARGS)

format:
	$(RUFF) check --no-cache --fix tools tests
	$(RUFF) format --no-cache tools tests

digest:
	@$(PY) -I -B tools/checker.py digest

vendor-sync:
	@test -n "$(GALAXY_REF)" || { echo "usage: make vendor-sync GALAXY_REF=<full commit SHA> [GALAXY_REMOTE=URL]"; exit 2; }
	$(PY) -I -B tools/vendor_sync.py $(GALAXY_REF) --remote $(GALAXY_REMOTE)

docs-serve:
	@echo "docs site: http://127.0.0.1:$(DOCS_PORT)/"
	$(PY) -I -B -m http.server --bind 127.0.0.1 --directory . $(DOCS_PORT)
