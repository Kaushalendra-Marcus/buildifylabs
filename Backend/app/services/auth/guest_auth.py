from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from fastapi import HTTPException, status

from app.db.models.user import User
from app.services.auth.token_service import create_access_token, create_refresh_token


async def create_guest_user(db: AsyncSession, fingerprint: str, name: str | None = None):
    if not fingerprint:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Guest access requires a device id",
        )

    result = await db.execute(
        select(User).where(User.device_fingerprint == fingerprint)
    )
    existing = result.scalar_one_or_none()

    if existing:
        # Older guest rows were created with the User model's default
        # ``free`` plan. Normalize them on the next guest login so the
        # frontend can apply guest restrictions consistently.
        if existing.auth_provider == "guest" and (
            existing.plan != "guest" or (name and existing.name != name)
        ):
            if name:
                existing.name = name
            existing.plan = "guest"
            await db.commit()
            await db.refresh(existing)
        return {
            "user": existing,
            "access_token": create_access_token(existing.id, existing.token_version),
            "refresh_token": create_refresh_token(existing.id, existing.token_version),
        }

    user = User(
        auth_provider="guest",
        name=name,
        is_active=True,
        plan="guest",
        device_fingerprint=fingerprint,
        questions_in_window=0,
        questions_lifetime=0,
    )

    db.add(user)
    await db.commit()
    await db.refresh(user)

    return {
        "user": user,
        "access_token": create_access_token(user.id, user.token_version),
        "refresh_token": create_refresh_token(user.id, user.token_version),
    }
