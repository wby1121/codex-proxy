#!/bin/bash
echo "============================================"
echo "  codex-proxy"
echo "============================================"
echo ""

if [ -z "$PROXY_API_KEY" ]; then
    echo "PROXY_API_KEY is not set."
    echo -n "Enter your API key: "
    read PROXY_API_KEY
    export PROXY_API_KEY
    echo ""
fi

pip install flask requests -q 2>/dev/null
python server.py
