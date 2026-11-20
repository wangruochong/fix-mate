"""内置数据:不管有没有演示数据,这些必须始终存在。"""

from datetime import datetime

from fix_mate.domain.models import ListRecord
from fix_mate.store.repository import Repository

URGENT_LIST_ID = "L-URGENT"


def ensure_builtin_lists(repo: Repository, now: datetime) -> None:
    """确保内置的「紧急」清单存在:置顶、不能编辑和删除,「立即处理」靠它插队。

    它不能只存在于演示数据里:全新的数据库没有演示数据,第一次点「立即处理」就会找不到它。
    """
    if any(r.urgent for r in repo.all_lists()):
        return
    repo.save_list(ListRecord(id=URGENT_LIST_ID, name="紧急", urgent=True, created_at=now, on=True, seq=0))
