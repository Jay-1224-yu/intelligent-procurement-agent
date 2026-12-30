"""Start the procurement service from the project root."""

import sys

# Keep imports such as uvicorn server:app on the normal production path.
if __name__ == "__main__" and sys.argv[1:]:
    from scripts.offline_demo import serve_main as run
else:
    from backend.api.server import app, make_app, run

if __name__ == "__main__":
    run()
