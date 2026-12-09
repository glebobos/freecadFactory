SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

.PHONY: help install install-freecad install-mcp configure configure-antigravity \
        launch launch-mcp launch-bg launch-software-gl headless-bridge doctor smoke-test test-e2e clean-downloads

help: ## Show available automation targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[1;34m%-22s\033[0m %s\n", $$1, $$2}'

install: install-freecad install-mcp configure doctor ## Full end-to-end install (FreeCAD + Robust MCP + .mcp.json + doctor)

install-freecad: ## Download and extract FreeCAD AppImage into .local/freecad
	@./scripts/install_freecad.sh

install-mcp: ## Install freecad-robust-mcp server, matching workbench, and bridge pairing
	@./scripts/install_mcp.sh

configure: ## Generate gitignored .mcp.json and .agents/mcp_config.json
	@python3 ./scripts/configure_mcp.py

configure-antigravity: ## Opt-in: also merge 'freecad' into ~/.gemini/config/mcp_config.json (creates backup)
	@python3 ./scripts/configure_mcp.py --antigravity

launch: ## Launch FreeCAD GUI via WSLg (XWayland)
	@./scripts/launch_freecad.sh

launch-mcp: ## Launch FreeCAD GUI with Robust MCP Bridge auto-started
	@./scripts/launch_freecad.sh --with-bridge

launch-bg: ## Launch FreeCAD GUI with Robust MCP Bridge detached in background
	@./scripts/launch_freecad.sh --with-bridge --background

launch-software-gl: ## Launch FreeCAD GUI with Mesa software OpenGL fallback
	@./scripts/launch_freecad.sh --software-gl

headless-bridge: ## Start headless FreeCADCmd with Robust MCP Bridge listening
	@./scripts/launch_freecad.sh --headless-bridge

smoke-test: ## Run headless OCCT geometry + STEP/FCStd export smoke test
	@./.local/bin/freecadcmd ./tools/smoke_test_headless.py

test-e2e: ## Verify live paired MCP stdio <-> FreeCAD bridge handshake
	@python3 ./tools/verify_mcp_e2e.py

doctor: ## Run end-to-end diagnostics
	@./scripts/doctor.sh

clean-downloads: ## Remove cached downloads in FREECAD_INSTALL_ROOT/downloads
	@bash -c 'source ./scripts/common.sh && rm -rf "$${FREECAD_INSTALL_ROOT}/downloads"'
