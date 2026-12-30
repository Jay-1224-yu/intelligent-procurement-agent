"""Run workbench administration or initialize an isolated demonstration."""

import sys

# Select the offline command before any backend import can read .env.
if __name__ == "__main__" and sys.argv[1:2] == ["init-demo"]:
    from scripts.offline_demo import init_main as main
else:
    from scripts.manage import main

if __name__ == "__main__":
    main()
