import asyncio
import logging

from llama_index.core import Document, VectorStoreIndex
from llama_index.core.node_parser import SentenceSplitter
from llama_index.embeddings.openai import OpenAIEmbedding
from realtime import RealtimeSubscribeStates
from supabase import AsyncClient

from .common import get_async_client
from .extract import _cutoff

logger = logging.getLogger(__name__)

CHANNEL = "yahoo_news"
BUCKET = "yahoo-news"
EMBED_MODEL = "text-embedding-ada-002"
CONNECTION_CHECK_SECONDS = 30
CONNECTION_FAILED_CHECKS = 3
RESTART_SECONDS = 5
BACKFILL_ROWS = 1000
BACKFILL_SECONDS = 60 * 5
PROCESS_ATTEMPTS = 3


def _strip_front_matter(text: str) -> tuple[str, int]:
    if text.startswith("---\n"):
        end = text.find("\n---\n\n", 4)
        if end >= 0:
            front_matter_size = end + len("\n---\n\n")
            return text[front_matter_size:], front_matter_size
    return text, 0


def _index(text: str) -> dict:
    documents = [Document(text=text)]
    index = VectorStoreIndex.from_documents(documents, embed_model=OpenAIEmbedding(model=EMBED_MODEL), transformations=[SentenceSplitter(chunk_size=1024)])
    return index.storage_context.to_dict()


def _embedding_rows(id: str, llama_index: dict, front_matter_size: int) -> list[dict]:
    vector_store = llama_index["vector_store"]["default"]
    data = llama_index["doc_store"]["docstore/data"]
    return [
        {
            "text_id": text_id,
            "doc_id": id,
            "start_char_idx": data[text_id]["__data__"]["start_char_idx"] + front_matter_size,
            "end_char_idx": data[text_id]["__data__"]["end_char_idx"] + front_matter_size,
            "embedding": vector_store["embedding_dict"][text_id],
        }
        for text_id in vector_store["text_id_to_ref_doc_id"]
    ]


async def _rows(client: AsyncClient, cutoff: str) -> list[dict]:
    return (await client.table("yahoo_news").select("id").eq("extracted", True).is_("llama_index", "null").lte("crdb_internal_mvcc_timestamp", cutoff).limit(BACKFILL_ROWS).execute()).data


async def _download(client: AsyncClient, id: str) -> str:
    return (await client.storage.from_(BUCKET).download(f"{id}.md")).decode("utf-8")


async def _update_yahoo_news(client: AsyncClient, id: str, llama_index: dict) -> None:
    await client.table("yahoo_news").update({"llama_index": llama_index}).eq("id", id).execute()


async def _insert_yahoo_news_index(client: AsyncClient, rows: list[dict]) -> None:
    await client.table("yahoo_news_index").insert(rows).execute()


async def _process(client: AsyncClient, lock: asyncio.Lock, row: dict) -> bool:
    async with lock:
        try:
            id = row["id"]
            text = await _download(client, id)
            text, front_matter_size = _strip_front_matter(text)
            llama_index = await asyncio.to_thread(_index, text)
            await _insert_yahoo_news_index(client, _embedding_rows(id, llama_index, front_matter_size))
            await _update_yahoo_news(client, id, llama_index)
            logger.info(f"{id}: indexed")
            return True
        except Exception as error:
            logger.error(f"{row.get('id')}: {error}")
            return False


async def _backfill(client: AsyncClient, lock: asyncio.Lock) -> None:
    try:
        cutoff = await _cutoff(client)
    except Exception as error:
        logger.error(f"yahoo_news: {error}")
        return

    while True:
        try:
            rows = await _rows(client, cutoff)
        except Exception as error:
            logger.error(f"yahoo_news: {error}")
            return

        if not rows:
            return

        logger.info(f"publications: {len(rows)}")

        for row in rows:
            for attempt in range(PROCESS_ATTEMPTS):
                if await _process(client, lock, row):
                    break
                await asyncio.sleep(attempt + 1)


async def _backfill_loop(client: AsyncClient, lock: asyncio.Lock) -> None:
    while True:
        await _backfill(client, lock)
        await asyncio.sleep(BACKFILL_SECONDS)


async def _serve(client: AsyncClient) -> None:
    lock = asyncio.Lock()
    failed = asyncio.Event()
    backfill_task = None

    def on_update(payload: dict) -> None:
        record = payload["data"]["record"]
        if record.get("extracted") and record.get("llama_index") is None:
            logger.info(f"{record.get('id')}: extracted")
            asyncio.create_task(_process(client, lock, record))

    def on_status(status: RealtimeSubscribeStates, error) -> None:
        nonlocal backfill_task
        if status == RealtimeSubscribeStates.SUBSCRIBED:
            logger.info(f"{CHANNEL}: subscribed")
            backfill_task = asyncio.create_task(_backfill_loop(client, lock))
        else:
            logger.error(f"{CHANNEL}: {status} {error}")
            failed.set()

    channel = client.channel(CHANNEL)
    channel.on_postgres_changes("UPDATE", schema="public", table="yahoo_news", callback=on_update)
    await channel.subscribe(on_status)

    try:
        missed = 0
        while not failed.is_set():
            await asyncio.sleep(CONNECTION_CHECK_SECONDS)
            missed = 0 if client.realtime.is_connected else missed + 1
            if missed >= CONNECTION_FAILED_CHECKS:
                logger.error(f"{CHANNEL}: connection lost")
                return
    finally:
        if backfill_task:
            backfill_task.cancel()


async def _main() -> None:
    while True:
        client = await get_async_client()
        try:
            await _serve(client)
        except Exception as error:
            logger.error(f"{CHANNEL}: {error}")
        finally:
            await client.realtime.remove_all_channels()
        await asyncio.sleep(RESTART_SECONDS)


def run_index(args: dict) -> None:
    asyncio.run(_main())
