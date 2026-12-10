"""飞书图片的规矩:哪些链接能下载、下载下来的文件怎么校验、缓存怎么命中(见 services/media.py)。"""

import pytest

from fix_mate.services import media
from tests.png_samples import GIF, JPEG, PNG, WEBP


class TestUrls:
    @pytest.mark.parametrize(
        ("url", "allowed"),
        [
            ("https://project.feishu.cn/goapi/v5/platform/file/stream/download/abc", True),
            ("https://project.feishu.cn:443/a", True),
            ("https://PROJECT.FEISHU.CN/a", True),
            ("http://project.feishu.cn/a", False),
            ("https://project.feishu.cn:8443/a", False),
            ("https://project.feishu.cn.evil.com/a", False),
            ("https://project.feishu.cn@evil.com/a", False),
            ("https://evil.com/project.feishu.cn", False),
            ("https://[::1/a", False),
            ("", False),
        ],
    )
    def test_only_https_on_the_feishu_project_host(self, url, allowed):
        assert media.allowed_url(url) is allowed

    def test_markdown_images_in_order_without_duplicates(self):
        a, b = "https://project.feishu.cn/x/a", "https://project.feishu.cn/x/b"
        text = f"前言 ![]({a})<!-- image:{{}} --> 中间 ![截图]({b}) ![]({a}) ![](https://evil.com/c.png) [链接]({a})"
        assert media.description_image_urls(text) == [a, b]
        assert media.description_image_urls("没有图") == []


def test_classification_by_extension():
    assert [media.classify(n) for n in ("a.PNG", "b.jpeg", "c.webp", "d.gif", "e.jpg")] == ["image"] * 5
    assert [media.classify(n) for n in ("a.mp4", "b.MOV", "c.avi", "d.mkv", "e.webm", "f.m4v")] == ["video"] * 6
    assert [media.classify(n) for n in ("a.zip", "b.heic", "c", "d.", ".png.exe")] == ["other"] * 5


class TestDownloadedFiles:
    def finish(self, tmp_path, data, key="k1"):
        media.temp_path(tmp_path, key).write_bytes(data)
        return media.finish_download(tmp_path, key)

    @pytest.mark.parametrize(("data", "ext"), [(PNG, "png"), (JPEG, "jpg"), (GIF, "gif"), (WEBP, "webp")])
    def test_the_extension_comes_from_the_magic_bytes(self, tmp_path, data, ext):
        path = self.finish(tmp_path, data)
        assert path == tmp_path / f"k1.{ext}" and path.read_bytes() == data
        assert not media.temp_path(tmp_path, "k1").exists()
        assert media.cached_image(tmp_path, "k1") == path

    def test_a_non_image_and_an_oversized_image_are_deleted(self, tmp_path):
        assert self.finish(tmp_path, b"MZ\x90\x00 not an image") is None
        assert self.finish(tmp_path, PNG + b"\0" * media.MAX_IMAGE_BYTES) is None
        assert list(tmp_path.iterdir()) == []

    def test_an_image_exactly_at_the_limit_is_kept(self, tmp_path):
        assert self.finish(tmp_path, PNG + b"\0" * (media.MAX_IMAGE_BYTES - len(PNG))) is not None

    def test_a_cache_file_whose_extension_lies_is_not_a_hit(self, tmp_path):
        (tmp_path / "k1.png").write_bytes(JPEG)
        assert media.cached_image(tmp_path, "k1") is None

    def test_a_symlink_is_never_a_hit_or_accepted(self, tmp_path):
        target = tmp_path / "secret.png"
        target.write_bytes(PNG)
        (tmp_path / "k1.png").symlink_to(target)
        assert media.cached_image(tmp_path, "k1") is None
        media.temp_path(tmp_path, "k2").symlink_to(target)
        assert media.finish_download(tmp_path, "k2") is None

    def test_a_missing_file_is_just_not_there(self, tmp_path):
        assert media.finish_download(tmp_path, "nope") is None and media.cached_image(tmp_path, "nope") is None

    def test_the_key_is_stable_and_short(self):
        assert media.url_key("https://project.feishu.cn/a") == media.url_key("https://project.feishu.cn/a")
        assert len(media.url_key("x")) == 16 and media.url_key("x") != media.url_key("y")
