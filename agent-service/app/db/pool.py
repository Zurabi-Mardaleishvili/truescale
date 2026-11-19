"""The shared psycopg async pool (plan sections 3.6 and 5).

One pool on the Supabase session pooler, used by the app's queries and,
later, by LangGraph's AsyncPostgresSaver. Needs a SelectorEventLoop on
Windows: start uvicorn with `--loop asyncio:SelectorEventLoop`.
"""

from fastapi import Request
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

Pool = AsyncConnectionPool[AsyncConnection[DictRow]]

MIN_SIZE = 1  # the database is in Singapore: don't open idle connections we don't need
MAX_SIZE = 5
OPEN_TIMEOUT_S = 30.0


def create_pool(database_url: str) -> Pool:
    """Create the pool closed; open it with `open_pool` inside the lifespan."""
    return AsyncConnectionPool(
        conninfo=database_url,
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,  # drop connections the pooler closed
        name="truescale",
    )


async def open_pool(pool: Pool) -> None:
    """Open the pool and wait for the first connection, so a bad URL fails at startup."""
    await pool.open(wait=True, timeout=OPEN_TIMEOUT_S)


def get_pool(request: Request) -> Pool:
    """FastAPI dependency: the pool stored on app.state by the lifespan."""
    return request.app.state.pool
