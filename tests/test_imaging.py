"""Imaging foundations: request cache, provenance, usage, and the fal transport (no network)."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from comicify import yamlio
from comicify.cli import app
from comicify.imaging import (FalImageModel, ImageModel, Imaging, InputImage, InputMode, Media,
                              ModelSpec, ProviderResult, load_catalog, model_spec, sidecar_path)
from comicify.manifest import Manifest
from comicify.project import Project
from comicify.usage import Usage, cost_usd, ledger, record, spend

EDIT = "flux-klein-edit"
T2I = "flux-klein"


class FakeModel:
    """An ImageModel that returns bytes derived from its request and counts calls."""

    provider = "fal"

    def __init__(self, outputs: int = 1):
        self.calls: list[tuple[str, dict, list[str]]] = []
        self.outputs = outputs

    def run(self, spec, args, images):
        self.calls.append((spec.endpoint, args, [i.digest for i in images]))
        blob = json.dumps([spec.endpoint, args, [i.digest for i in images]], sort_keys=True)
        outs = [Media(f"PNG:{i}:{blob}".encode(), "image/png") for i in range(self.outputs)]
        return ProviderResult(outs, request_id=f"req-{len(self.calls)}", seed=42)


@pytest.fixture
def project(tmp_path) -> Project:
    root = tmp_path / "comic"
    root.mkdir()
    (root / "prompt.md").write_text("# A comic\n", encoding="utf-8")
    p = Project.locate(root)
    p.ensure_layout()
    return p


@pytest.fixture
def clay(tmp_path) -> Path:
    f = tmp_path / "clay.png"
    f.write_bytes(b"\x89PNG clay v1")
    return f


def test_fake_satisfies_protocol():
    assert isinstance(FakeModel(), ImageModel)
    assert isinstance(FalImageModel(client=object()), ImageModel)


def test_catalog_has_spike_models_with_prices():
    cat = load_catalog()
    assert cat.get("seedream-5-flash-edit").endpoint == "bytedance/seedream/v5/flash/edit"
    assert cat.get("seedream-5-flash-edit").price_usd == 0.027
    assert cat.get("flux-klein").endpoint == "blackforestlabs/flux-3/klein/text-to-image"
    assert cat.get("nano-banana-edit").price_usd == 0.0398
    assert model_spec(EDIT).takes_list and not model_spec("wan-2.2-i2v-turbo").takes_list
    with pytest.raises(KeyError, match="unknown image model"):
        cat.get("nope")


def test_cache_hit_makes_zero_calls_and_is_byte_identical(project, clay):
    fake = FakeModel()
    img = Imaging(project, fake)
    out = project.assets_dir / "look" / "panels" / "p01"
    first = img.generate(EDIT, {"prompt": "a hare", "seed": 3}, [clay], out=out, stage="panel")
    files = {f: f.read_bytes() for f in first.files}
    side = sidecar_path(first.files[0]).read_text()

    second = img.generate(EDIT, {"seed": 3, "prompt": "a hare"}, [clay], out=out, stage="panel")
    assert len(fake.calls) == 1
    assert not first.cached and second.cached
    assert {f: f.read_bytes() for f in second.files} == files
    assert sidecar_path(second.files[0]).read_text() == side

    # Outputs deleted from assets/: still served from the cache, still no call.
    for f in first.files:
        f.unlink()
    third = img.generate(EDIT, {"prompt": "a hare", "seed": 3}, [clay], out=out, stage="panel")
    assert third.cached and len(fake.calls) == 1
    assert third.files[0].read_bytes() == files[first.files[0]]


def test_cache_key_uses_input_content_not_path(project, clay, tmp_path):
    fake = FakeModel()
    img = Imaging(project, fake)
    out = project.assets_dir / "p01"
    img.generate(EDIT, {"prompt": "x"}, [clay], out=out, stage="panel")

    moved = tmp_path / "elsewhere" / "renamed.png"
    moved.parent.mkdir()
    moved.write_bytes(clay.read_bytes())
    assert img.generate(EDIT, {"prompt": "x"}, [moved], out=out, stage="panel").cached
    assert img.generate(EDIT, {"prompt": "x"}, [InputImage(clay.read_bytes())],
                        out=out, stage="panel").cached
    assert len(fake.calls) == 1

    clay.write_bytes(b"\x89PNG clay v2")  # same path, new bytes
    r = img.generate(EDIT, {"prompt": "x"}, [clay], out=out, stage="panel")
    assert not r.cached and len(fake.calls) == 2


def test_changing_args_or_image_order_is_a_new_call(project, clay, tmp_path):
    sheet = tmp_path / "sheet.png"
    sheet.write_bytes(b"\x89PNG sheet")
    fake = FakeModel()
    img = Imaging(project, fake)
    out = project.assets_dir / "p01"
    img.generate(EDIT, {"prompt": "x", "seed": 1}, [clay, sheet], out=out, stage="panel")
    img.generate(EDIT, {"prompt": "x", "seed": 2}, [clay, sheet], out=out, stage="panel")
    img.generate(EDIT, {"prompt": "y", "seed": 1}, [clay, sheet], out=out, stage="panel")
    img.generate(EDIT, {"prompt": "x", "seed": 1}, [sheet, clay], out=out, stage="panel")
    img.generate(SEEDREAM := "seedream-5-flash-edit", {"prompt": "x", "seed": 1}, [clay, sheet],
                 out=out, stage="panel")
    assert len(fake.calls) == 5
    assert fake.calls[-1][0] == model_spec(SEEDREAM).endpoint


def test_use_cache_false_calls_again(project, clay):
    fake = FakeModel()
    out = project.assets_dir / "p01"
    Imaging(project, fake).generate(EDIT, {"prompt": "x"}, [clay], out=out, stage="panel")
    Imaging(project, fake, use_cache=False).generate(EDIT, {"prompt": "x"}, [clay], out=out,
                                                     stage="panel")
    assert len(fake.calls) == 2


def test_images_must_not_be_passed_in_args(project, clay):
    with pytest.raises(ValueError, match="images"):
        Imaging(project, FakeModel()).generate(EDIT, {"prompt": "x", "image_urls": ["u"]},
                                               out=project.assets_dir / "p", stage="panel")


def test_provenance_sidecar(project, clay):
    r = Imaging(project, FakeModel()).generate(
        EDIT, {"prompt": "a hare\nnapping", "seed": 3}, [clay],
        out=project.assets_dir / "look" / "p01", stage="panel")
    [f] = r.files
    assert f.name == "p01.png"
    sp = sidecar_path(f)
    assert sp.name == "p01.provenance.yaml"
    prov = yamlio.loads(sp.read_text())
    assert prov["model"] == EDIT
    assert prov["endpoint"] == "blackforestlabs/flux-3/klein/edit-image"
    assert prov["args"] == {"prompt": "a hare\nnapping", "seed": 3}
    assert prov["request_id"] == "req-1"
    assert prov["seed"] == 42
    assert prov["inputs"] == ["sha256:" + hashlib.sha256(clay.read_bytes()).hexdigest()]
    assert prov["est_cost_usd"] == 0.009
    assert prov["output_digest"] == "sha256:" + hashlib.sha256(f.read_bytes()).hexdigest()
    assert prov["created_at"] and prov["cache_key"]


def test_several_outputs(project):
    r = Imaging(project, FakeModel(outputs=3)).generate(
        T2I, {"prompt": "sheet"}, out=project.assets_dir / "sheet", stage="sheet")
    assert [f.name for f in r.files] == ["sheet-1.png", "sheet-2.png", "sheet-3.png"]
    assert all(sidecar_path(f).exists() for f in r.files)
    assert r.usage.images == 3 and r.usage.est_cost_usd == pytest.approx(0.033)


def test_usage_ledger_and_manifest(project, clay):
    img = Imaging(project, FakeModel())
    out = project.assets_dir / "p01"
    first = img.generate(EDIT, {"prompt": "x"}, [clay], out=out, stage="panel-render")
    img.generate(EDIT, {"prompt": "x"}, [clay], out=out, stage="panel-render")

    entries = ledger(project)
    assert [e.cached for e in entries] == [False, True]
    e = entries[0]
    assert e.stage == "panel-render"
    assert e.model == "fal:blackforestlabs/flux-3/klein/edit-image"
    assert e.request_id == "req-1"
    assert e.usage.images == 1 and e.usage.est_cost_usd == 0.009
    assert cost_usd(e.model, e.usage) == 0.009

    m = Manifest()
    m.record(project, first.files[0], produced_by="panel-render@1", model=first.model,
             inputs=[], usage=first.usage)
    m.save(project)
    entry = Manifest.load(project).entries[project.rel(first.files[0])]
    assert entry.usage.images == 1 and entry.usage.est_cost_usd == 0.009


def test_token_usage_records_unchanged(project):
    """LLM entries don't grow media fields on disk (manifest/ledger diffs stay quiet)."""
    record(project, "story", "anthropic:x", Usage(requests=1, input_tokens=5), cached=False)
    line = (project.state_dir / "usage.jsonl").read_text().strip()
    assert "images" not in line and "est_cost_usd" not in line and "request_id" not in line
    assert "images" not in yamlio.dumps(Usage(requests=1))
    total = Usage(requests=1, input_tokens=5) + Usage(requests=1, images=2, est_cost_usd=0.05)
    assert total.requests == 2 and total.images == 2 and total.est_cost_usd == 0.05
    assert (Usage() + Usage()).images is None


def test_spend_and_status_cost_line(project, clay):
    record(project, "story", "test", Usage(requests=1, input_tokens=5), cached=False)
    img = Imaging(project, FakeModel())
    img.generate("seedream-5-flash-edit", {"prompt": "x"}, [clay], out=project.assets_dir / "a",
                 stage="panel")
    img.generate("seedream-5-flash-edit", {"prompt": "x"}, [clay], out=project.assets_dir / "a",
                 stage="panel")  # cache hit: not new spend
    img.generate("nano-banana", {"prompt": "y"}, out=project.assets_dir / "b", stage="panel")

    s = spend(project)
    assert s.media_calls == 2 and s.images == 2
    assert s.media_cost == pytest.approx(0.027 + 0.0398)
    assert s.unpriced_calls == 0

    result = CliRunner().invoke(app, ["status", str(project.root)])
    assert result.exit_code == 0, result.output
    assert "Spent to date: $0.07" in result.output
    assert "images $0.07 (2 images in 2 calls)" in result.output


# --- fal transport (fake client, no network) ------------------------------------------

class FakeHandle:
    def __init__(self, response):
        self.request_id = "fal-req-1"
        self._response = response

    def get(self):
        return self._response


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.submitted: list[tuple[str, dict]] = []
        self.uploads: list[bytes] = []

    def submit(self, endpoint, arguments):
        self.submitted.append((endpoint, arguments))
        return FakeHandle(self.response)

    def upload(self, data, content_type):
        self.uploads.append(data)
        return f"https://cdn.example/{len(self.uploads)}.png"


def _response():
    return {"images": [{"url": "https://cdn.example/out.png?sig=1", "content_type": "image/png"}],
            "seed": 7, "has_nsfw_concepts": [False]}


def test_fal_sends_data_uris_by_default():
    client = FakeClient(_response())
    fetched = []
    fal = FalImageModel(client=client, fetch=lambda url: (fetched.append(url) or b"OUT", None))
    spec = model_spec(EDIT)
    img = InputImage(b"\x89PNG tiny")
    r = fal.run(spec, {"prompt": "x"}, [img, img])

    [(endpoint, args)] = client.submitted
    assert endpoint == spec.endpoint
    uri = "data:image/png;base64," + base64.b64encode(b"\x89PNG tiny").decode()
    assert args["image_urls"] == [uri, uri]
    assert client.uploads == []
    assert fetched == ["https://cdn.example/out.png?sig=1"]
    assert r.outputs == [Media(b"OUT", "image/png")]
    assert r.request_id == "fal-req-1" and r.seed == 7
    assert r.response == {"seed": 7, "has_nsfw_concepts": [False]}


def test_fal_upload_mode_uploads_each_image_once():
    client = FakeClient(_response())
    fal = FalImageModel(input_mode=InputMode.UPLOAD, client=client,
                        fetch=lambda url: (b"OUT", "image/png"))
    img = InputImage(b"\x89PNG tiny")
    fal.run(model_spec(EDIT), {"prompt": "x"}, [img, img])
    fal.run(model_spec(EDIT), {"prompt": "y"}, [img])
    assert client.uploads == [b"\x89PNG tiny"]
    assert client.submitted[0][1]["image_urls"] == ["https://cdn.example/1.png"] * 2


def test_fal_single_image_field_and_data_uri_outputs():
    payload = base64.b64encode(b"MP4").decode()
    client = FakeClient({"video": {"url": f"data:video/mp4;base64,{payload}"}})
    fal = FalImageModel(client=client, fetch=lambda url: pytest.fail("no download expected"))
    r = fal.run(model_spec("wan-2.2-i2v-turbo"), {"prompt": "x"}, [InputImage(b"img")])
    assert client.submitted[0][1]["image_url"].startswith("data:image/png;base64,")
    assert r.outputs == [Media(b"MP4", "video/mp4")] and r.outputs[0].ext == ".mp4"


def test_fal_rejects_images_for_text_to_image_and_too_many():
    fal = FalImageModel(client=FakeClient(_response()), fetch=lambda u: (b"", None))
    with pytest.raises(ValueError, match="no input images"):
        fal.run(model_spec(T2I), {"prompt": "x"}, [InputImage(b"a")])
    with pytest.raises(ValueError, match="at most 1"):
        fal.run(model_spec("wan-2.2-i2v-turbo"), {}, [InputImage(b"a"), InputImage(b"b")])


def test_fal_key_missing_is_a_config_error(monkeypatch, tmp_path):
    from comicify.imaging.fal import ImagingConfigError, fal_key
    monkeypatch.setenv("COMICIFY_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.delenv("FAL_KEY", raising=False)
    with pytest.raises(ImagingConfigError, match="env_files"):
        fal_key()


def test_model_spec_estimate():
    assert ModelSpec(endpoint="e", price_usd=0.027).estimate(3) == pytest.approx(0.081)
