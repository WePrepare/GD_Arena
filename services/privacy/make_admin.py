"""Give the first administrator their role: python -m services.privacy.make_admin you@college.edu"""

import asyncio
import sys

from services.auth import repository as auth_repo
from services.auth.models import Role
from services.common.db import SessionFactory, engine


async def main(email: str) -> None:
    async with SessionFactory() as db:
        user = await auth_repo.get_user_by_email(db, email.lower())
        if user is None:
            raise SystemExit("no account with that email; sign up first")
        user.role = Role.ADMIN.value
        await db.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
