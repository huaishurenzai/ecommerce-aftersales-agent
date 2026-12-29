from contextlib import asynccontextmanager
from langgraph.store.memory import InMemoryStore

@asynccontextmanager
async def get_memory_store():
    yield InMemoryStore()
