"""Small admin CLI for bootstrap tasks.

Usage:
    uv run python -m app.cli create-token "my agent"
    uv run python -m app.cli add-key tavily tvly-...
"""

import argparse
import asyncio
import secrets

from sqlalchemy import select

from app.db.models import AgentToken, ApiKey, Provider
from app.db.session import session_factory
from app.security import encrypt_secret, hash_token, mask_secret


async def create_token(comment: str | None) -> None:
    token = "at_" + secrets.token_urlsafe(32)
    async with session_factory() as session:
        session.add(AgentToken(token_hash=hash_token(token), comment=comment))
        await session.commit()
    print(f"Agent token created (shown once):\n\n  {token}\n")


async def add_key(provider_type: str, api_key: str) -> None:
    async with session_factory() as session:
        provider = await session.scalar(select(Provider).where(Provider.type == provider_type))
        if provider is None:
            raise SystemExit(f"unknown provider: {provider_type}")
        session.add(
            ApiKey(
                provider_id=provider.id,
                key_encrypted=encrypt_secret(api_key),
                key_mask=mask_secret(api_key),
                status="active",
            )
        )
        provider.enabled = True
        await session.commit()
    print(f"Key {mask_secret(api_key)} added to '{provider_type}'; provider enabled.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-token", help="create an agent API token")
    create.add_argument("comment", nargs="?", default=None)

    add = sub.add_parser("add-key", help="add an encrypted provider API key")
    add.add_argument("provider_type")
    add.add_argument("api_key")

    args = parser.parse_args(argv)

    if args.command == "create-token":
        asyncio.run(create_token(args.comment))
    elif args.command == "add-key":
        asyncio.run(add_key(args.provider_type, args.api_key))


if __name__ == "__main__":
    main()
