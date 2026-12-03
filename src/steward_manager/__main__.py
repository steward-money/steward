"""`python -m steward_manager`: the setup window. `python -m steward_manager launch`: the launcher the pasted line
runs, which makes the window's container, starts it and exits (launch.py)."""
import sys

from steward_manager import launch, server
from steward_manager.pasted import LAUNCH

if __name__ == "__main__":
    if sys.argv[1:] == [LAUNCH]:
        sys.exit(launch.main())
    server.serve()
