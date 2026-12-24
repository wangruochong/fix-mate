"""用假的飞书 CLI 验证描述截图预览,不调用模型或真实服务。"""

import asyncio
import re

import pytest

from fix_mate.services import description_images, media
from fix_mate.services.description_images import DescriptionImages
from fix_mate.services.errors import NotFound
from tests.test_api import client as client
from tests.test_feishu import FILE_URL, PNG, MediaMeegle, media_feishu, ok

_HEADERS = {"X-FixMate-Preview": "1", "Sec-Fetch-Site": "same-origin"}


def test_description_references_keep_order_and_skip_external_or_literal_content():
    first, second = FILE_URL + "one", FILE_URL + "two"
    source = (
        f"文字 ![]({first})<!-- image:{{}} -->\n"
        f'<!-- <img src="{second}"> --><table><tr><td><img src="{second}"></td></tr></table>\n'
        f"```\n![]({second})\n```\n`![]({second})` <script>![]({second})</script>\n"
        f'![]({first}) <img src="https://remote.invalid/x"> ![]({FILE_URL}%2e%2e) '
        "![not a file](https://project.feishu.cn/some-page)"
    )
    refs = media.description_image_refs(source)
    assert [url for _, _, url in refs] == [first, second, first]
    assert [source[a:b] for a, b, _ in refs] == [
        f"![]({first})<!-- image:{{}} -->",
        f'<img src="{second}">',
        f"![]({first})",
    ]


async def test_manifest_places_only_exact_matches_and_has_no_downloads(tmp_path):
    first, second, other = (FILE_URL + value for value in ("one", "two", "document"))
    fake = MediaMeegle(markdown=f"![]({first}) ![]({second})", contents={first: PNG, second: PNG})
    source = media_feishu(fake, tmp_path)
    service = DescriptionImages(source)
    desc = f'正文\n{first}\n<table><tr><td><img src="{first}"></td></tr></table>\n查看文档：{other}'
    manifest = await service.manifest("BUG-2481", desc)
    image, remaining = manifest["images"]
    image_id = image["id"]
    text = manifest["text"]
    assert text.count(f"[[fixmate-image:{image_id}]]") == 2
    assert remaining["id"] not in text and other not in text and FILE_URL not in str(manifest)
    assert not fake.downloads()
    assert not fake.args_of("workitem query") and not fake.args_of("workitem comment-list")
    paths = await asyncio.gather(
        service.image("BUG-2481", image_id), service.image("BUG-2481", image_id),
        source._download_image("space", "2481", "BUG-2481", first),
    )  # fmt: skip
    assert paths[0] == paths[1] == paths[2] and paths[0].read_bytes() == PNG
    assert fake.downloads() == [first]


async def test_checklist_description_image_reuses_ai_cache_and_removes_markdown_marker(tmp_path):
    prefix = "https://project.feishu.cn/goapi/v1/tos/file/meego-business/checklist/"
    url = prefix + "fixture-123.jpg?isSaas=true"
    jpeg = b"\xff\xd8\xff" + b"fixture"
    markdown = f"正文\n![]({url})<!-- 12345678-abcd-1234-abcd-123456789abc -->\n后文"
    fake = MediaMeegle(markdown=markdown, contents={url: jpeg})
    source = media_feishu(fake, tmp_path)
    [cached] = (await source.fetch_media("BUG-2481")).images
    service = DescriptionImages(source)
    manifest = await service.manifest("BUG-2481", markdown)
    [image] = manifest["images"]
    assert manifest["text"] == f"正文\n[[fixmate-image:{image['id']}]]\n后文"
    path = await service.image("BUG-2481", image["id"])
    assert path == cached.path and path.read_bytes() == jpeg and fake.downloads() == [url]
    for invalid in (
        prefix + "../../picture.jpg",
        prefix + "x%2Fy.jpg",
        prefix + "x.svg",
        url.replace(".cn", ".cn.invalid"),
    ):
        assert not media.description_download_url(invalid)


async def test_old_identifiers_are_not_used_for_a_different_defect_identity_or_space(tmp_path, monkeypatch):
    class Source:
        scope = ("space", "key", "alice")

        async def description_image_scope(self):
            return self.scope

        async def description_for_preview(self, scope, defect_id):
            return f"![]({FILE_URL}old)"

        async def read_description_image(self, scope, defect_id, url):
            pytest.fail("未通过授权不应读图")

    source = Source()
    service = DescriptionImages(source)
    assert await service.manifest("BUG-1", "描述", space="other") == {"images": []}
    tick = 1000
    monkeypatch.setattr(description_images, "monotonic", lambda: tick)
    image_id = (await service.manifest("BUG-1", "描述"))["images"][0]["id"]
    with pytest.raises(NotFound):
        await service.image("BUG-2", image_id)
    with pytest.raises(NotFound):
        await service.image("BUG-1", image_id, space="other")
    source.scope = ("space", "key", "another user")
    with pytest.raises(NotFound):
        await service.image("BUG-1", image_id)
    source.scope = ("space", "key", "alice")
    tick += 601
    with pytest.raises(NotFound):
        await service.image("BUG-1", image_id)


async def test_description_preview_http_is_local_only_and_returns_validated_images(client, tmp_path):
    first, bad = FILE_URL + "one", FILE_URL + "bad"
    fake = MediaMeegle(markdown=f"![]({first}) ![]({bad})", contents={first: PNG, bad: b"<html>not an image"})
    runtime = client.app.state.runtime
    runtime.description_images = DescriptionImages(media_feishu(fake, tmp_path))
    path = "/api/defects/BUG-2481/description-images"
    await client.get("/api/defects")
    assert not fake.calls
    assert (await client.get(path)).status_code == 404
    assert (await client.get(path, headers={**_HEADERS, "Sec-Fetch-Site": "cross-site"})).status_code == 404
    assert (await client.get(path.replace("2481", "99999999"), headers=_HEADERS)).status_code == 404
    assert not fake.calls

    manifest = await client.get(path, headers=_HEADERS)
    assert manifest.status_code == 200 and "no-store" in manifest.headers["cache-control"]
    images = manifest.json()["images"]
    assert len(images) == 2 and not fake.downloads() and FILE_URL not in manifest.text
    assert all(re.fullmatch(r"[0-9a-f]{32}", item["id"]) for item in images)
    image_path = f"{path}/{images[0]['id']}"
    assert (await client.get(image_path)).status_code == 404
    image = await client.get(image_path, headers=_HEADERS)
    assert image.content == PNG and image.headers["content-type"] == "image/png"
    assert image.headers["cross-origin-resource-policy"] == "same-origin"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert (await client.get(f"{path}/{images[1]['id']}", headers=_HEADERS)).status_code == 404
    assert fake.downloads() == [first, bad]


async def test_description_preview_does_not_read_the_cache_when_feishu_cannot_confirm_access(client, tmp_path):
    url = FILE_URL + "cached"
    fake = MediaMeegle(markdown=f"![]({url})", contents={url: PNG})
    source = media_feishu(fake, tmp_path)
    await source._download_image("space", "2481", "BUG-2481", url)
    fake.responses["user me"] = ok({})
    client.app.state.runtime.description_images = DescriptionImages(source)
    manifest = await client.get("/api/defects/BUG-2481/description-images", headers=_HEADERS)
    assert manifest.json() == {"images": [], "unavailable": True}
    assert fake.downloads() == [url]
