#!/usr/bin/env python3
"""Legacy start-up shim for pricing-index-mcp.

Kept so that `python3 server.py` (and existing client configs pointing at this
script) keep working. The implementation lives in pricing_index_mcp.server and
the packaged console script is `pricing-index-mcp`.
"""

from pricing_index_mcp.server import main

if __name__ == "__main__":
    raise SystemExit(main())
