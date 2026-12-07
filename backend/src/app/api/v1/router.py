from fastapi import APIRouter

from app.api.v1 import auth, catalog, events, me

api_router = APIRouter()

api_router.include_router(auth.router, prefix="/auth", tags=["Auth"])
api_router.include_router(me.router, prefix="/me", tags=["Me"])
api_router.include_router(catalog.router, prefix="/catalog", tags=["Catalog"])
api_router.include_router(events.router, prefix="/events", tags=["Events"])
