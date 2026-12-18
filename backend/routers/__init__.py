"""API routers."""

from .variants import router as variants_router
from .stats import router as stats_router
from .search import router as search_router

__all__ = ['variants_router', 'stats_router', 'search_router']
