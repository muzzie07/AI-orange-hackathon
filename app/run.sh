#!/usr/bin/env bash
# Start CX Pulse on the EC2 (localhost only). Open http://localhost:8501 on the laptop:
# VS Code Remote-SSH forwards the port (Ports tab -> Forward a Port -> 8501 if it does not appear by itself).
cd "$(dirname "$0")/.." || exit 1
exec streamlit run app/app.py \
  --server.address 127.0.0.1 --server.port 8501 --server.headless true \
  --browser.gatherUsageStats false --client.toolbarMode minimal \
  --theme.base light --theme.primaryColor "#FF7900" --theme.textColor "#111111"
