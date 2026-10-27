"""Small admin CLI for bootstrap tasks.

Usage:
    uv run python -m app.cli create-token "my agent"
"""

import argparse
import asyncio
import secrets

from app.db.models import AgentToken
from app.db.session import session_factory
from app.security import hash_token


async def create_token(comment: str | None) -> None:
    token = "at_" + secrets.token_urlsafe(32)
    async with session_factory() as session:
        session.add(AgentToken(token_hash=hash_token(token), comment=comment))
        await session.commit()
    print(f"Agent token created (shown once):\n\n  {token}\n")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-token", help="create an agent API token")
    create.add_argument("comment", nargs="?", default=None)

    args = parser.parse_args(argv)

    if args.command == "create-token":
        asyncio.run(create_token(args.comment))


if __name__ == "__main__":
    main()
