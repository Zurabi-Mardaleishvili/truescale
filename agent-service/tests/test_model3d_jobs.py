"""3D model jobs end to end with the provider, storage and photo downloads faked."""

import asyncio
import json
from typing import Any

import httpx
import numpy as np
import pytest

from app.graph import retry
from app.llm.client import LLM
from app.model3d import jobs as mj
from app.model3d.providers.base import QUOTA, ProviderError
from app.observability.trace import TraceSink
from app.storage.supabase import StorageError
from tests.llm_fakes import FakeOpenAI, text_answer
from tests.fakes import MemoryStore
from tests.model_fakes import FakeFiles, FakeProvider, fetch, load

BOX = {"shape": "box", "length_mm": 1100, "width_mm": 270, "height_mm": 520}
MAIN = "https://cdn.shop.test/main.jpg"
OTHER = "https://cdn.shop.test/side.jpg"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0)


class World:
    """A MemoryStore with published scans, and ModelJobs wired to fakes."""

    def __init__(self, provider: FakeProvider | None = None, llm: LLM | None = None, **options: Any) -> None:
        self.store = MemoryStore()
        self.files = FakeFiles()
        self.provider = provider or FakeProvider()
        self.jobs_by_scan: dict[str, mj.ModelJob] = {}
        self.sink = TraceSink(self.store.save_trace_events)
        self.llm = llm
        self.options = options

    def start(self) -> mj.ModelJobs:
        self.sink.start()

        async def load_job(scan_id: str) -> mj.ModelJob | None:
            return self.jobs_by_scan.get(scan_id)

        return mj.ModelJobs(
            store=self.store, files=self.files, provider=self.provider, sink=self.sink, load_job=load_job,
            llm=self.llm, fetch=fetch, photo_client=httpx.AsyncClient, **self.options,
        )

    async def scan(
        self, canonical_url: str = "https://shop.test/p/sofa", dims=BOX, images=(MAIN, OTHER),
        identifier: str | None = None,
    ) -> str:
        scan_id = await self.store.create(canonical_url, canonical_url, "shop.test")
        await self.store.save_published({
            "scan_id": scan_id, "canonical_url": canonical_url, "fitbox_url": f"https://storage.test/fitboxes/{scan_id}.glb",
            "confirmed": dims, "identifier": identifier, "title": "Sofa", "source_method": "json-ld", "source_url": None,
        })
        self.jobs_by_scan[scan_id] = mj.ModelJob(
            scan_id=scan_id, canonical_url=canonical_url, identifiers=[identifier.upper()] if identifier else [],
            dims=dims, page={"images": list(images), "primary_image": images[0] if images else None},
        )
        return scan_id

    def row(self, scan_id: str) -> dict[str, Any]:
        return self.store.scans[scan_id]

    def statuses(self, scan_id: str) -> list[str]:
        return [f["model_status"] for sid, f in self.store.model_updates if sid == scan_id and "model_status" in f]

    def events(self, scan_id: str) -> list[tuple[str, str]]:
        return [(e["kind"], e["summary"]) for (sid, _), e in sorted(self.store.events.items()) if sid == scan_id]


def run(world: World, body):
    async def main():
        jobs = world.start()
        try:
            await body(jobs)
            await jobs.wait_idle()
        finally:
            await world.sink.close()

    asyncio.run(main())


def extents_of(data: bytes) -> np.ndarray:
    lower, upper = load(data).bounds
    return upper - lower


# --- the normal path -----------------------------------------------------------------


def test_queued_generating_ready():
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], first_seq=10)
        assert world.row(ids[0])["model_status"] == "queued"  # set before the confirm stream's `done`

    run(world, body)
    scan_id = ids[0]
    row = world.row(scan_id)
    assert world.statuses(scan_id) == ["queued", "generating", "ready"]
    assert row["model_url"] == f"https://storage.test/models/{scan_id}.glb"
    assert row["model_error"] is None
    assert row["model_source_image"] == MAIN
    assert set(row["model_stretch"]) == {"x", "y", "z"}
    assert set(world.files.files) == {f"{scan_id}.glb", f"raw/{scan_id}.glb"}
    np.testing.assert_allclose(extents_of(world.files.files[f"{scan_id}.glb"]), [1.1, 0.52, 0.27], atol=0.001)
    kinds = [kind for kind, _ in world.events(scan_id)]
    assert kinds[0] == "node_start" and kinds[-1] == "node_end"
    assert {"decision", "tool_call", "tool_result"} <= set(kinds)
    assert min(seq for sid, seq in world.store.events if sid == scan_id) == 10
    assert all(e["node"] == "model3d" for e in world.store.events.values())


def test_the_fit_box_is_left_alone():
    world = World(provider=FakeProvider(error=ProviderError(QUOTA)))
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    row = world.row(ids[0])
    assert row["status"] == "done" and row["fitbox_url"].endswith(f"fitboxes/{ids[0]}.glb")


# --- failures --------------------------------------------------------------------------


def test_provider_error_fails_with_its_reason():
    world = World(provider=FakeProvider(error=ProviderError(QUOTA)))
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    row = world.row(ids[0])
    assert (row["model_status"], row["model_error"]) == ("failed", QUOTA)
    assert row["model_url"] is None
    assert ("error", f"3D model failed: {QUOTA}") in world.events(ids[0])


def test_no_usable_photo_is_skipped():
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan(images=()))
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    row = world.row(ids[0])
    assert (row["model_status"], row["model_error"]) == ("skipped", mj.NO_PHOTO)
    assert world.provider.images == []


def test_wrong_proportions_are_not_published():
    world = World(provider=FakeProvider(extents=(1.0, 1.5, 0.25)))  # three times too tall
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    row = world.row(ids[0])
    assert row["model_status"] == "failed"
    assert row["model_error"] == "the generated shape doesn't match the product's proportions"
    assert f"{ids[0]}.glb" not in world.files.files


def test_moderate_stretch_is_published_with_a_warning():
    world = World(provider=FakeProvider(extents=(1.1, 0.52 * 1.2, 0.27)))
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    assert world.row(ids[0])["model_status"] == "ready"
    assert any(kind == "warning" and "stretched" in summary for kind, summary in world.events(ids[0]))


def test_a_storage_failure_fails_the_job():
    world = World()
    world.files.upload_errors = [StorageError("down", status=500)]
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    assert (world.row(ids[0])["model_status"], world.row(ids[0])["model_error"]) == ("failed", mj.STORAGE_FAILED)


def test_a_crash_becomes_a_generic_failure():
    world = World(provider=FakeProvider(error=RuntimeError("boom")))
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    assert (world.row(ids[0])["model_status"], world.row(ids[0])["model_error"]) == ("failed", mj.UNEXPECTED)


# --- reuse ---------------------------------------------------------------------------


def test_same_url_reuses_the_model_at_the_new_size():
    world = World()
    ids: list[str] = []
    smaller = {"shape": "box", "length_mm": 900, "width_mm": 220, "height_mm": 430}

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)
        await jobs.wait_idle()
        ids.append(await world.scan(dims=smaller))
        await jobs.enqueue(ids[1], 0)

    run(world, body)
    first, second = ids
    assert len(world.provider.images) == 1, "each product is generated once"
    assert world.row(second)["model_status"] == "ready"
    assert world.row(second)["model_source_image"] == MAIN
    np.testing.assert_allclose(extents_of(world.files.files[f"{second}.glb"]), [0.9, 0.43, 0.22], atol=0.001)
    assert f"raw/{second}.glb" not in world.files.files
    assert any("Reusing" in summary for _, summary in world.events(second))


def test_same_identifier_on_another_url_reuses_the_model():
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan("https://a.test/p/1", identifier="KIVIK-123"))
        await jobs.enqueue(ids[0], 0)
        await jobs.wait_idle()
        ids.append(await world.scan("https://b.test/item/9", identifier="kivik-123"))
        await jobs.enqueue(ids[1], 0)

    run(world, body)
    assert len(world.provider.images) == 1
    assert world.row(ids[1])["model_status"] == "ready"


def test_a_third_scan_reuses_the_generated_model_past_a_scan_that_reused_it():
    # The 2026-12-02 bug: the newest ready scan had reused its model, so it had no raw
    # file, and every later scan of the product failed with "couldn't be saved".
    world = World()
    ids: list[str] = []

    async def body(jobs):
        for _ in range(3):
            ids.append(await world.scan())
            await jobs.enqueue(ids[-1], 0)
            await jobs.wait_idle()

    run(world, body)
    first, second, third = ids
    assert len(world.provider.images) == 1, "each product is generated once"
    assert f"raw/{second}.glb" not in world.files.files
    assert [world.row(i)["model_status"] for i in ids] == ["ready", "ready", "ready"]
    assert world.row(third)["model_source_image"] == MAIN
    assert ("decision", f"Reusing the 3D model already made for this product (scan {first})") in world.events(third)


@pytest.mark.parametrize("status", [400, 404])
def test_no_raw_file_to_reuse_generates_a_new_model(status):
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)
        await jobs.wait_idle()
        del world.files.files[f"raw/{ids[0]}.glb"]  # a scan from before raw files were kept
        world.files.missing_status = status
        ids.append(await world.scan())
        await jobs.enqueue(ids[1], 0)

    run(world, body)
    assert len(world.provider.images) == 2
    assert world.row(ids[1])["model_status"] == "ready"
    assert f"raw/{ids[1]}.glb" in world.files.files
    assert ("decision", "No saved 3D model of this product to reuse; generating a new one") in world.events(ids[1])


def test_reuse_download_failing_for_another_reason_fails_the_job():
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)
        await jobs.wait_idle()
        world.files.download_errors = [StorageError("down", status=500)]  # after its retries
        ids.append(await world.scan())
        await jobs.enqueue(ids[1], 0)

    run(world, body)
    assert len(world.provider.images) == 1, "a storage outage doesn't spend GPU quota"
    assert (world.row(ids[1])["model_status"], world.row(ids[1])["model_error"]) == ("failed", mj.STORAGE_FAILED)


def test_two_queued_scans_of_one_product_generate_once():
    world = World()
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)
        await jobs.enqueue(ids[1], 0)

    run(world, body)
    assert len(world.provider.images) == 1
    assert [world.row(i)["model_status"] for i in ids] == ["ready", "ready"]


# --- limits --------------------------------------------------------------------------


def test_only_max_jobs_generate_at_once():
    gate = asyncio.Event()
    world = World(provider=FakeProvider(gate=gate), max_jobs=1)
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan("https://a.test/1"))
        ids.append(await world.scan("https://b.test/2"))
        await jobs.enqueue(ids[0], 0)
        await jobs.enqueue(ids[1], 0)
        await asyncio.sleep(0.2)
        assert world.row(ids[1])["model_status"] == "queued"
        gate.set()

    run(world, body)
    assert world.provider.most_at_once == 1
    assert [world.row(i)["model_status"] for i in ids] == ["ready", "ready"]
    assert ("decision", "Waiting for another 3D model to finish") in world.events(ids[1])


def test_a_full_queue_fails_at_once():
    gate = asyncio.Event()
    world = World(provider=FakeProvider(gate=gate), max_jobs=1, max_waiting=0)
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan("https://a.test/1"))
        ids.append(await world.scan("https://b.test/2"))
        await jobs.enqueue(ids[0], 0)
        await jobs.enqueue(ids[1], 0)
        gate.set()

    run(world, body)
    assert world.row(ids[0])["model_status"] == "ready"
    assert (world.row(ids[1])["model_status"], world.row(ids[1])["model_error"]) == ("failed", mj.QUEUE_FULL)


def test_jobs_left_running_are_failed_at_startup():
    store = MemoryStore()

    async def main():
        queued = await store.create("u", "u", "d")
        generating = await store.create("v", "v", "d")
        ready = await store.create("w", "w", "d")
        store.scans[queued]["model_status"] = "queued"
        store.scans[generating]["model_status"] = "generating"
        store.scans[ready]["model_status"] = "ready"
        assert sorted(await mj.fail_stale_models(store)) == [queued, generating]
        return queued, ready

    queued, ready = asyncio.run(main())
    assert (store.scans[queued]["model_status"], store.scans[queued]["model_error"]) == ("failed", mj.STALE_REASON)
    assert store.scans[ready]["model_status"] == "ready"


def test_stale_cleanup_never_raises():
    class Broken(MemoryStore):
        async def fail_stale_models(self, reason, summary):
            raise OSError("db down")

    assert asyncio.run(mj.fail_stale_models(Broken())) == []


# --- the photo pick's budget ------------------------------------------------------------


def pick(number: int):
    return text_answer(json.dumps({"photo": number, "reason": "white background"}), stop="end_turn")


def test_luna_pick_is_added_to_the_scan_totals():
    fake = FakeOpenAI(pick(2))
    world = World(llm=LLM(fake), max_scan_usd=0.10)
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    row = world.row(ids[0])
    assert row["model_source_image"] == OTHER
    assert row["cost_usd_estimate"] > 0 and row["input_tokens"] > 0
    assert any("Luna's pick" in summary for _, summary in world.events(ids[0]))


def test_no_luna_when_the_scan_is_near_its_cap():
    fake = FakeOpenAI()
    world = World(llm=LLM(fake), max_scan_usd=0.10)
    ids: list[str] = []

    async def body(jobs):
        ids.append(await world.scan())
        world.row(ids[0])["cost_usd_estimate"] = 0.095
        await jobs.enqueue(ids[0], 0)

    run(world, body)
    assert fake.requests == []
    assert world.row(ids[0])["model_source_image"] == MAIN  # the main photo, by the heuristic
