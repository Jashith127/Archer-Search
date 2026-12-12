import logging
import sys
import tempfile
from pathlib import Path

from archer import autostart, config

with tempfile.TemporaryDirectory() as folder:
    config.DATA_DIR = Path(folder)
    config.ENV_FILE = config.DATA_DIR / ".env"
    config.settings = config.Settings(
        _env_file=None, port=int(sys.argv[1]), public_host="127.0.0.1",
        # "searxng" as a second argument measures against an already-running local SearXNG.
        search_provider=sys.argv[2] if len(sys.argv) > 2 else "duckduckgo",
        search_fallback=len(sys.argv) > 2, searxng_runtime="external",
        history=False, personalize=False, ai_provider="deepseek", DEEPSEEK_API_KEY="",
    )
    autostart.refresh = lambda: None
    sys.argv[1:] = ["--no-tray", "--no-window"]
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("archer.search").setLevel(logging.DEBUG)
    from archer import __main__
    print(config.ROOT, sys.version.split()[0], config.settings.search_provider, "Classic, throwaway data", flush=True)
    __main__.main()
