"""缺陷工作目录里只供一次性验证的保留路径。"""

SCRATCH_DIR = ".fixmate-scratch"
SCRATCH_PATHSPEC = f":(top,icase,literal){SCRATCH_DIR}"
EXCLUDE_SCRATCH_PATHSPEC = f":(top,icase,literal,exclude){SCRATCH_DIR}"


def is_scratch_path(path: str) -> bool:
    # macOS 上大小写不同的路径也可能指向同一个目录。
    return path.partition("/")[0].casefold() == SCRATCH_DIR
