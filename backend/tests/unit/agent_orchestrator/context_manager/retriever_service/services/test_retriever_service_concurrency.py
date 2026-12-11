"""Unit tests for concurrent behavior of the RetrieverService streaming pipeline.

The streaming pipeline advertises parallel processing: documents from all
retrievers are merged as they arrive and relevancy checks run concurrently
behind a semaphore. These tests pin that behavior using a checker that
pauses before scoring, so a serial pipeline shows up as wall-clock delay
even though every individual call succeeds.
"""

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.agent_orchestrator.context_manager.retriever_service.interfaces.document_retriever import (
    DocumentRetriever,
)
from syntara.agent_orchestrator.context_manager.retriever_service.interfaces.relevancy_checker import (
    RelevancyChecker,
)
from syntara.agent_orchestrator.context_manager.retriever_service.models.relevancy_configuration import (
    RelevancyConfiguration,
)
from syntara.agent_orchestrator.context_manager.retriever_service.models.relevant_document import RelevantDocument
from syntara.agent_orchestrator.context_manager.retriever_service.registries.relevancy_registry import RelevancyRegistry
from syntara.agent_orchestrator.context_manager.retriever_service.registries.retriever_registry import RetrieverRegistry
from syntara.agent_orchestrator.context_manager.retriever_service.services.retriever_service import RetrieverService
from syntara.files.models import FileMetadata, FileStatus

# Every relevancy check lasts this long; totals are measured in wall-clock
# time to detect checks that were queued one after another.
SCORING_DELAY_SECONDS = 0.2


def _session_factory() -> AsyncGenerator[AsyncSession, None]:
    """Session factory placeholder; these tests never touch the database."""
    raise AssertionError


def _make_document(name: str) -> RelevantDocument:
    """Build a minimal document fixture."""
    return RelevantDocument(
        content=f"content of {name}",
        relevancy_score=0.0,
        file_metadata=FileMetadata(
            id=uuid4(),
            filename=f"{name}.txt",
            size_bytes=16,
            mime_type="text/plain",
            file_path=f"/test/{name}.txt",
            status=FileStatus.CONVERTED,
            converted_content_path=f"/test/{name}.txt",
        ),
        source_type="test_backend",
        retrieval_metadata={},
    )


def _make_retriever_class(content_names: list[str]) -> type[DocumentRetriever]:
    """Create a retriever class yielding one document per content name."""
    documents = [_make_document(name) for name in content_names]

    class StubRetriever(DocumentRetriever):
        def retrieve_documents(self, _invocation_context: dict[str, Any]) -> AsyncIterator[RelevantDocument]:
            """Yield the prepared documents."""
            return self._iterate()

        async def _iterate(self) -> AsyncIterator[RelevantDocument]:
            """Iterate the prepared documents one by one."""
            for document in documents:
                yield document

    return StubRetriever


class SlowRelevancyChecker(RelevancyChecker):
    """Relevancy checker that pauses before scoring to expose serial pipelines."""

    async def check_relevancy(
        self,
        document: RelevantDocument,
        query: str,
        config: RelevancyConfiguration,
        llm_credential_config: object = None,
    ) -> float:
        """Sleep for the configured delay, then score the document highly."""
        _ = (document, query, config, llm_credential_config)
        await asyncio.sleep(SCORING_DELAY_SECONDS)
        return 0.9


def _make_service(retriever_registry: RetrieverRegistry) -> RetrieverService:
    """Build a RetrieverService wired to stub registries with the slow checker."""
    relevancy_registry = RelevancyRegistry()
    relevancy_registry.register_checker(
        "slow",
        SlowRelevancyChecker,
        RelevancyConfiguration(
            checker_type="slow",
            similarity_threshold=0.0,
            max_results=100,
            recency_weight=0.0,
        ),
    )
    return RetrieverService(
        session_factory=_session_factory,
        retriever_registry_factory=lambda: retriever_registry,
        relevancy_registry_factory=lambda: relevancy_registry,
    )


@pytest.mark.asyncio
async def test_documents_within_one_backend_score_concurrently() -> None:
    """Relevancy checks for documents of a single retriever overlap in time.

    Scoring four documents one-by-one costs at least four times the
    per-check delay, while overlapping checks finish in roughly one.
    """
    registry = RetrieverRegistry()
    registry.register_retriever("test_backend", _make_retriever_class([f"doc_{i}" for i in range(4)]))
    service = _make_service(registry)

    start = time.perf_counter()
    results = await service.retrieve_relevant_documents(None, "test query")
    elapsed = time.perf_counter() - start

    assert len(results) == 4
    for document in results:
        assert document.relevancy_score == pytest.approx(0.9)

    # Serial scoring takes >= 4 * SCORING_DELAY_SECONDS (~0.8s); concurrent
    # scoring takes ~ SCORING_DELAY_SECONDS. Allow generous slack.
    upper_bound = 2.5 * SCORING_DELAY_SECONDS
    assert elapsed < upper_bound, f"Scoring looks serial: {elapsed:.2f}s for 4 checks, expected < {upper_bound:.2f}s"


@pytest.mark.asyncio
async def test_backends_stream_concurrently() -> None:
    """Documents from different retrievers are collected in parallel.

    Draining one retriever stream fully before starting the next costs at
    least twice the per-check delay for two one-document backends;
    draining them concurrently finishes in roughly one.
    """
    registry = RetrieverRegistry()
    registry.register_retriever("backend_a", _make_retriever_class(["a_doc"]))
    registry.register_retriever("backend_b", _make_retriever_class(["b_doc"]))
    service = _make_service(registry)

    start = time.perf_counter()
    results = await service.retrieve_relevant_documents(None, "test query")
    elapsed = time.perf_counter() - start

    assert {document.file_metadata.filename for document in results} == {"a_doc.txt", "b_doc.txt"}
    for document in results:
        assert document.relevancy_score == pytest.approx(0.9)

    # Sequential stream draining takes >= 2 * SCORING_DELAY_SECONDS (~0.4s).
    upper_bound = 1.75 * SCORING_DELAY_SECONDS
    assert elapsed < upper_bound, (
        f"Retriever streams look sequential: {elapsed:.2f}s for 2 backends, expected < {upper_bound:.2f}s"
    )
