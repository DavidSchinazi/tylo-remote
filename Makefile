# Everyday commands. Private settings live in config.local.yaml (copy config.example.yaml).
PIO ?= $(shell command -v pio || echo ~/.platformio/penv/bin/pio)

.PHONY: help setup dev dev-hw test lint fmt deploy deploy-local logs fw fw-upload fw-monitor fw-test icons check-config

help:
	@echo "make setup       install Python deps (uv) and the privacy pre-commit hook"
	@echo "make dev         run server + panel emulator + bridge locally (no Docker)"
	@echo "make dev-hw      same, with a real ATOM Matrix as the bridge"
	@echo "make test        Python tests and firmware host tests"
	@echo "make lint/fmt    ruff + clang-format"
	@echo "make deploy      run the image CI published for this commit on server.ssh (COMMIT=... for another)"
	@echo "make deploy-local  build the working copy on server.ssh instead, without CI"
	@echo "make logs        follow the server's logs"
	@echo "make fw          build firmware; fw-upload / fw-monitor for USB"

setup:
	uv sync
	git config core.hooksPath tools/githooks

dev:
	uv run python tools/dev.py

dev-hw:
	uv run python tools/dev.py --hardware

test:
	uv run pytest -q
	cd firmware && $(PIO) test -e native

lint:
	uv run ruff check python tools
	uv run ruff format --check python tools
	clang-format --dry-run --Werror firmware/src/*.cpp firmware/src/*.h firmware/lib/tylo_proto/*.cpp firmware/lib/tylo_proto/*.h

fmt:
	uv run ruff format python tools
	clang-format -i firmware/src/*.cpp firmware/src/*.h firmware/lib/tylo_proto/*.cpp firmware/lib/tylo_proto/*.h

check-config:
	uv run tylo-config check

deploy:
	uv run python tools/deploy.py $(if $(COMMIT),--commit $(COMMIT))

deploy-local:
	uv run python tools/deploy.py --build

logs:
	uv run python tools/deploy.py logs -f --tail 200

fw:
	cd firmware && $(PIO) run -e atom_matrix

fw-upload:
	cd firmware && $(PIO) run -e atom_matrix -t upload

fw-monitor:
	cd firmware && $(PIO) device monitor -e atom_matrix

fw-test:
	cd firmware && $(PIO) test -e native

icons:
	uv run python tools/make_icons.py
