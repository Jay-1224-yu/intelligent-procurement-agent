"""Project paths and environment loading, independent of the working directory."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DEFAULT_CHAT_MODEL = "deepseek-flash"
DEFAULT_EMBEDDING_MODEL = "bge-m3:latest"

# Older supported python-dotenv releases do not implement this opt-out.
if os.getenv("PYTHON_DOTENV_DISABLED") != "1":
    load_dotenv(PROJECT_ROOT / ".env")
