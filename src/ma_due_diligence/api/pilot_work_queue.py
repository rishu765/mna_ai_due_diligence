"""Admission for the pilot's bounded, single-app-process deployment."""

from asyncio import Lock, Semaphore
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


class PilotQueueFull(RuntimeError):
    pass


@dataclass
class _DealWork:
    lock: Lock = field(default_factory=Lock)
    uploads: int = 0
    analyses: int = 0
    running: str | None = None


class PilotWorkQueue:
    def __init__(self) -> None:
        self._deals: dict[str, _DealWork] = {}
        self._requests = 0
        self._upload = Lock()
        self._analysis = Semaphore(2)

    def status(self, deal_id: str) -> dict[str, int | str | None]:
        deal = self._deals.get(deal_id)
        running = deal.running if deal else None
        return {
            "running": running,
            "uploads_waiting": deal.uploads - int(running == "upload") if deal else 0,
            "analyses_waiting": deal.analyses - int(running == "analysis") if deal else 0,
        }

    @asynccontextmanager
    async def admit(self, deal_id: str, *, upload: bool) -> AsyncIterator[None]:
        if self._requests >= 32:
            raise PilotQueueFull
        deal = self._deals.setdefault(deal_id, _DealWork())
        self._requests += 1
        if upload:
            deal.uploads += 1
        else:
            deal.analyses += 1
        try:
            # Keep a deal's uploads and analysis in arrival order. Take global
            # capacity only after entering the deal so other deals can proceed.
            async with deal.lock, self._upload if upload else self._analysis:
                deal.running = "upload" if upload else "analysis"
                try:
                    yield
                finally:
                    deal.running = None
        finally:
            self._requests -= 1
            if upload:
                deal.uploads -= 1
            else:
                deal.analyses -= 1
            if not (deal.uploads or deal.analyses):
                del self._deals[deal_id]
