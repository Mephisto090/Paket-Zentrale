"""Gemeinsame Testkonfiguration."""

import asyncio
import sys

# aiohttp nutzt aiodns; unter Windows benötigt dieser einen SelectorEventLoop.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
