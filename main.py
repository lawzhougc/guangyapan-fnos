#!/usr/bin/env python3
import sys
import os
import signal

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from guangyapan.client import resolve_config_path
from guangyapan.web_server import run_server, stop_server


def handle_sig(sig, frame):
    stop_server()
    sys.exit(0)

if __name__ == "__main__":
    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)
    port = int(os.environ.get("PORT", 8998))
    config_path = os.environ.get("CONFIG_PATH", "")
    config_path = resolve_config_path(config_path)
    run_server(port=port, config_path=config_path)

