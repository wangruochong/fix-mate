"""补充信息的图片存取和校验。"""

import pytest

from fix_mate.services.attachments import (
    MAX_IMAGE_BYTES,
    MAX_NOTES_PER_DEFECT,
    AttachmentStore,
    media_type_of,
    sniff_image,
    validate_note,
)
from fix_mate.services.errors import DomainError, InvalidInput, NotFound
from tests.png_samples import GIF, JPEG, PNG, WEBP

NOTE = "0123456789ab"


@pytest.fixture
def store(tmp_path):
    return AttachmentStore(tmp_path / "attachments")


class TestSniff:
    @pytest.mark.parametrize(("data", "ext"), [(PNG, "png"), (JPEG, "jpg"), (GIF, "gif"), (WEBP, "webp")])
    def test_type_comes_from_magic_bytes(self, data, ext):
        assert sniff_image(data) == ext

    @pytest.mark.parametrize("data", [b"", b"<svg></svg>", b"MZ\x90\x00", b"RIFF\x00\x00\x00\x00WAVE", b"%PDF-1.4"])
    def test_other_files_are_not_images(self, data):
        assert sniff_image(data) is None

    def test_media_type_follows_extension(self):
        assert media_type_of("a-1.jpg") == "image/jpeg" and media_type_of("a-1.webp") == "image/webp"


class TestValidate:
    def test_text_only_or_image_only_is_fine(self):
        assert validate_note("说明", [], 0) == []
        assert validate_note("", [PNG, JPEG], 0) == ["png", "jpg"]

    def test_needs_text_or_image(self):
        with pytest.raises(InvalidInput, match="填写文字或添加图片"):
            validate_note("  \n", [], 0)

    def test_text_limit(self):
        validate_note("字" * 4000, [], 0)
        with pytest.raises(InvalidInput, match="4000"):
            validate_note("字" * 4001, [], 0)

    def test_at_most_five_images(self):
        validate_note("", [PNG] * 5, 0)
        with pytest.raises(InvalidInput, match="最多 5 张"):
            validate_note("", [PNG] * 6, 0)

    def test_image_size_limit(self):
        validate_note("", [PNG + b"0" * (MAX_IMAGE_BYTES - len(PNG))], 0)
        with pytest.raises(InvalidInput, match="第 1 张图片超过 5MB"):
            validate_note("", [PNG + b"0" * MAX_IMAGE_BYTES], 0)

    def test_not_an_image_says_which_one(self):
        with pytest.raises(InvalidInput, match="第 2 张不是支持的图片"):
            validate_note("", [PNG, b"hello"], 0)

    def test_notes_per_defect_limit(self):
        validate_note("x", [], MAX_NOTES_PER_DEFECT - 1)
        with pytest.raises(InvalidInput, match="最多 30 条"):
            validate_note("x", [], MAX_NOTES_PER_DEFECT)


class TestStore:
    def test_save_names_files_after_note_and_sniffed_type(self, store, tmp_path):
        names = store.save("BUG-1", NOTE, [PNG, JPEG])
        assert names == [f"{NOTE}-1.png", f"{NOTE}-2.jpg"]
        assert (tmp_path / "attachments" / "BUG-1" / names[0]).read_bytes() == PNG

    def test_read_back_and_list_paths(self, store):
        names = store.save("BUG-1", NOTE, [PNG, GIF])
        assert store.path_for("BUG-1", NOTE, names[1]).read_bytes() == GIF
        assert [p.name for p in store.paths("BUG-1", NOTE)] == names
        assert all(p.is_absolute() for p in store.paths("BUG-1", NOTE))
        assert store.paths("BUG-1", "ffffffffffff") == []

    @pytest.mark.parametrize(
        ("defect", "note", "name"),
        [
            ("..", NOTE, f"{NOTE}-1.png"),
            ("BUG-1/../BUG-2", NOTE, f"{NOTE}-1.png"),
            ("BUG-1", "../x", f"{NOTE}-1.png"),
            ("BUG-1", NOTE, "../x.png"),
            ("BUG-1", NOTE, f"../{NOTE}-1.png"),
            ("BUG-1", NOTE, "x.png"),
            ("BUG-1", NOTE, f"{NOTE}-1.svg"),
            ("BUG-1", NOTE, f"{NOTE}-1.png/.."),
            ("BUG-1", "ffffffffffff", f"{NOTE}-1.png"),  # 文件名不属于这条补充
            ("BUG-1", NOTE, f"{NOTE}-9.png"),  # 不存在
        ],
    )
    def test_strict_names_are_not_found(self, store, defect, note, name):
        store.save("BUG-1", NOTE, [PNG])
        with pytest.raises(NotFound):
            store.path_for(defect, note, name)

    def test_symlinked_file_is_refused(self, store, tmp_path):
        store.save("BUG-1", NOTE, [PNG])
        secret = tmp_path / "secret.png"
        secret.write_bytes(PNG)
        link = tmp_path / "attachments" / "BUG-1" / f"{NOTE}-2.png"
        link.symlink_to(secret)
        with pytest.raises(NotFound):
            store.path_for("BUG-1", NOTE, link.name)
        assert [p.name for p in store.paths("BUG-1", NOTE)] == [f"{NOTE}-1.png"]

    def test_symlinked_defect_dir_is_refused(self, store, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / f"{NOTE}-1.png").write_bytes(PNG)
        (tmp_path / "attachments").mkdir()
        (tmp_path / "attachments" / "BUG-1").symlink_to(outside)
        with pytest.raises(NotFound):
            store.path_for("BUG-1", NOTE, f"{NOTE}-1.png")
        assert store.paths("BUG-1", NOTE) == []
        store.delete_defect("BUG-1")  # 只删链接,不动目录外的文件
        assert (outside / f"{NOTE}-1.png").exists()

    def test_delete_note_keeps_other_notes(self, store):
        store.save("BUG-1", NOTE, [PNG, PNG])
        other = store.save("BUG-1", "aaaaaaaaaaaa", [GIF])
        store.delete_note("BUG-1", NOTE)
        assert store.paths("BUG-1", NOTE) == []
        assert store.path_for("BUG-1", "aaaaaaaaaaaa", other[0]).exists()

    def test_delete_defect_removes_its_directory_only(self, store, tmp_path):
        store.save("BUG-1", NOTE, [PNG])
        store.save("BUG-2", NOTE, [PNG])
        store.delete_defect("BUG-1")
        assert not (tmp_path / "attachments" / "BUG-1").exists()
        assert (tmp_path / "attachments" / "BUG-2").exists()
        store.delete_defect("../..")  # 不合法的编号什么也不做
        store.delete_defect("BUG-9")

    def test_bad_ids_cannot_be_saved(self, store):
        with pytest.raises(DomainError):
            store.save("../x", NOTE, [PNG])
        with pytest.raises(DomainError):
            store.save("BUG-1", "../x", [PNG])

    def test_failed_save_leaves_no_files(self, store):
        with pytest.raises(InvalidInput):
            store.save("BUG-1", NOTE, [PNG, b"nope"])
        assert store.paths("BUG-1", NOTE) == []
