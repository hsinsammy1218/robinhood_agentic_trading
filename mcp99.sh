#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec env -i HOME="$HOME" PATH=/usr/bin:/bin DRY_RUN=true TRADING_ENV=dry_run ENABLE_REAL_MCP=true ENABLE_REAL_MCP_ORDERS=false AUTO_APPROVE=false PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m research.penny.mcp99 "$@"
