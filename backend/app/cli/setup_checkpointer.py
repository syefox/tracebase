"""``python -m app.cli.setup_checkpointer``: create LangGraph checkpoint tables."""

import asyncio
import sys

from app.agents.extractor import setup_checkpointer


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(setup_checkpointer(url))
    print("LangGraph checkpoint tables ready")


if __name__ == "__main__":
    main()
