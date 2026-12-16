import asyncio
from collections.abc import Awaitable, Callable

from ma_due_diligence.api.pilot_work_queue import PilotWorkQueue


def test_deal_order_and_workspace_isolation() -> None:
    async def check() -> None:
        queue = PilotWorkQueue()
        order: list[str] = []
        release = asyncio.Event()

        async def work(
            deal: str, name: str, *, upload: bool, wait: Callable[[], Awaitable[bool]] | None = None
        ) -> None:
            async with queue.admit(deal, upload=upload):
                order.append(name)
                if wait is not None:
                    await wait()

        first = asyncio.create_task(work("a", "upload-a", upload=True, wait=release.wait))
        await asyncio.sleep(0)
        analysis_a = asyncio.create_task(work("a", "analysis-a", upload=False))
        upload_b = asyncio.create_task(work("b", "upload-b", upload=True))
        analysis_c = asyncio.create_task(work("c", "analysis-c", upload=False))
        await asyncio.sleep(0)

        assert order == ["upload-a", "analysis-c"]
        assert queue.status("a") == {
            "running": "upload",
            "uploads_waiting": 0,
            "analyses_waiting": 1,
        }
        assert queue.status("b")["uploads_waiting"] == 1
        upload_b.cancel()
        await asyncio.gather(upload_b, return_exceptions=True)
        assert queue.status("b")["uploads_waiting"] == 0
        release.set()
        await asyncio.gather(first, analysis_a, analysis_c)
        assert queue.status("a")["running"] is None
        assert order == ["upload-a", "analysis-c", "analysis-a"]

    asyncio.run(check())
