"""`python -m router_mcp.selfupdate --request <file>`: the update runner."""

import sys

from router_mcp.selfupdate.runner import main

sys.exit(main())
