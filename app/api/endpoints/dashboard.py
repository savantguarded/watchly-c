from fastapi import APIRouter, HTTPException

from app.services.dashboard import dashboard_service

router = APIRouter(tags=["Dashboard"])


@router.get("/{token}/dashboard/data")
async def dashboard_data(token: str):
    data = await dashboard_service.get_data(token)
    if data is None:
        raise HTTPException(status_code=404, detail="Token not found. Please reconfigure the addon.")
    return data


@router.post("/{token}/dashboard/refresh")
async def dashboard_refresh(token: str):
    rebuilt = await dashboard_service.refresh(token)
    if rebuilt is None:
        raise HTTPException(status_code=404, detail="Token not found. Please reconfigure the addon.")
    if not rebuilt:
        raise HTTPException(status_code=502, detail="The rebuild didn't finish. Please try again.")
    return {"status": "rebuilt"}
