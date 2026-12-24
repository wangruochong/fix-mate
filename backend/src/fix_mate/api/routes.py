"""REST 接口和事件流。接口表见 web/README.md。

接口层很薄:校验请求、调用 `Commands`、把结果转成 JSON。业务规则不在这里。
响应统一用 `to_json()`:camelCase,并且不输出值为 None 的字段。
"""

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from fix_mate.adapters.desktop_picker import pick_project_dir
from fix_mate.adapters.feishu import FeishuError
from fix_mate.adapters.review import app_icon_png, is_known_app, pick_app
from fix_mate.domain.models import ApiModel, Priority, RejectCategory, UserPassCategory
from fix_mate.domain.settings import AppSettings, CheckResult, SetupState
from fix_mate.runtime import Runtime
from fix_mate.services.attachments import MAX_IMAGE_BYTES, MAX_REQUEST_BYTES, media_type_of
from fix_mate.services.commands import Commands
from fix_mate.services.devtools import DevTools
from fix_mate.services.errors import DomainError, InvalidInput, NotFound
from fix_mate.services.events import EventBus


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


def get_commands(request: Request) -> Commands:
    """工作类接口都要引擎在运行;首次设置没完成时返回 503。"""
    return get_runtime(request).commands()


def get_bus(request: Request) -> EventBus:
    return request.app.state.bus


def get_dev(request: Request) -> DevTools:
    return get_runtime(request).dev_tools()


CommandsDep = Annotated[Commands, Depends(get_commands)]
RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
BusDep = Annotated[EventBus, Depends(get_bus)]
DevDep = Annotated[DevTools, Depends(get_dev)]

router = APIRouter(prefix="/api")
OK = {"ok": True}


# ---------------------------------------------------------------- 请求体


class ListInput(ApiModel):
    name: str
    defect_ids: list[str]


class DefectIdInput(ApiModel):
    defect_id: str


class RejectInput(ApiModel):
    keep_changes: bool
    #: 必选:统计「为什么被拒绝」靠它
    category: RejectCategory
    reason: str | None = None


class PassInput(ApiModel):
    #: 必选,只能是用户可选的六个;ai_unfixable、ask_exhausted、timeout、gone 是系统自动跳过用的,不接受
    category: UserPassCategory
    #: 不填就用类别的显示名
    reason: str | None = None


class AcceptInput(ApiModel):
    #: 提交信息的前缀,不填就没有。方括号由系统加,这里只填文字
    prefix: str = Field(default="", max_length=60)
    target_project: str | None = None
    target_branch: str | None = None
    target_job: str | None = None
    fix_commit: str | None = None


class SettingsInput(ApiModel):
    settings: AppSettings
    #: 新的 Jenkins Token;为空表示不改。它会写进系统钥匙串,不会出现在任何返回里
    jenkins_token: str | None = None
    clear_jenkins_token: bool = False


class CheckInput(BaseModel):
    name: str


class BulkInput(BaseModel):
    count: int = Field(ge=1, le=1000)


class FailStepInput(BaseModel):
    step: int | None = None


class JenkinsDelayInput(BaseModel):
    seconds: float | None = Field(default=None, ge=0, le=60)


class DevPickAppInput(BaseModel):
    path: str | None
    known: bool = False


class DevTargetInput(BaseModel):
    """调试操作的目标缺陷。不填就取第一个符合条件的(正在处理的、等待补充的)。"""

    id: str | None = None


class DevFeishuGoneInput(BaseModel):
    id: str
    #: 想让用户看到的原因,不填就是「已被 张三 解决」
    reason: str | None = None


class DevFeishuEditInput(BaseModel):
    id: str
    title: str | None = None
    description: str | None = None
    priority: Priority | None = None


class DevFeishuCommentInput(BaseModel):
    id: str
    author: str = "李晓雯"
    text: str


class DevFeishuMediaInput(BaseModel):
    id: str
    #: 飞书里这条缺陷有几张图片、几个视频(AI 下次处理它时读到);都是 0 就是没有
    images: int = Field(0, ge=0, le=20)
    videos: int = Field(0, ge=0, le=20)


class DevReplyInput(DevTargetInput):
    #: 回复的信息够不够:够就重新判断出可修复,不够就再问一轮
    enough: bool


# ---------------------------------------------------------------- 查询


@router.get("/defects")
async def list_defects(commands: CommandsDep, runtime: RuntimeDep):
    runtime.request_closed_archive_scan()
    return [d.to_json() for d in commands.defects()]


@router.get("/defects/{defect_id}")
async def get_defect(defect_id: str, commands: CommandsDep):
    return commands.defect(defect_id).to_json()


@router.get("/defects/{defect_id}/comments")
async def defect_comments(defect_id: str, commands: CommandsDep):
    """缺陷在飞书评论区里的评论,实时读取。"""
    return [c.to_json() for c in await commands.comments(defect_id)]


_DESCRIPTION_IMAGE_HEADERS = {"Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin"}


def _check_description_image_request(request: Request) -> None:
    # 普通跨站 <img> 可能没有 Origin。预览只能由本机页面用自定义头发起,不接收浏览器跨站请求。
    site = request.headers.get("sec-fetch-site")
    if request.headers.get("x-fixmate-preview") != "1" or site not in (None, "same-origin"):
        raise NotFound("图片预览不可用")


@router.get("/defects/{defect_id}/description-images")
async def description_images(defect_id: str, request: Request, runtime: RuntimeDep, commands: CommandsDep):
    _check_description_image_request(request)
    with runtime.description_images.accessing(defect_id):
        defect = commands.defect(defect_id)
        try:
            data = await runtime.description_images.manifest(
                defect_id, defect.description, space=runtime.description_image_space(defect_id)
            )
        except FeishuError:
            return JSONResponse({"images": [], "unavailable": True}, headers=_DESCRIPTION_IMAGE_HEADERS)
        return JSONResponse(data, headers=_DESCRIPTION_IMAGE_HEADERS)


@router.get("/defects/{defect_id}/description-images/{image_id}")
async def description_image(
    defect_id: str, image_id: str, request: Request, runtime: RuntimeDep, commands: CommandsDep
):
    _check_description_image_request(request)
    with runtime.description_images.accessing(defect_id):
        commands.defect(defect_id)
        try:
            path = await runtime.description_images.image(
                defect_id, image_id, space=runtime.description_image_space(defect_id)
            )
            content = await asyncio.to_thread(path.read_bytes)
        except (FeishuError, OSError) as e:
            raise NotFound("截图暂时无法读取,可在飞书查看。") from e
        return Response(
            content,
            media_type=media_type_of(path.name),
            headers={**_DESCRIPTION_IMAGE_HEADERS, "X-Content-Type-Options": "nosniff"},
        )


@router.get("/lists")
async def list_lists(commands: CommandsDep):
    return [x.to_json() for x in commands.lists()]


@router.get("/stats")
async def get_stats(commands: CommandsDep, range: str = "90d", version: str | None = None):
    return commands.stats(range, version).to_json()


@router.get("/notifications")
async def list_notifications(commands: CommandsDep):
    return [n.to_json() for n in commands.notifications()]


@router.post("/notifications/read")
async def read_notifications(commands: CommandsDep):
    await commands.mark_notifications_read()
    return OK


# ---------------------------------------------------------------- 清单


@router.post("/lists")
async def create_list(body: ListInput, commands: CommandsDep):
    return {"id": await commands.create_list(body.name, body.defect_ids)}


@router.patch("/lists/{list_id}")
async def update_list(list_id: str, body: ListInput, commands: CommandsDep):
    await commands.update_list(list_id, body.name, body.defect_ids)
    return OK


@router.delete("/lists/{list_id}")
async def delete_list(list_id: str, commands: CommandsDep):
    await commands.delete_list(list_id)
    return OK


@router.post("/lists/{list_id}/pin")
async def pin_list(list_id: str, commands: CommandsDep):
    return await commands.pin_list(list_id)


@router.delete("/lists/{list_id}/pin")
async def unpin_list(list_id: str, commands: CommandsDep):
    return await commands.unpin_list(list_id)


@router.post("/lists/{list_id}/defects")
async def add_to_list(list_id: str, body: DefectIdInput, commands: CommandsDep):
    await commands.add_to_list(list_id, body.defect_id)
    return OK


@router.delete("/lists/{list_id}/defects/{defect_id}")
async def remove_from_list(list_id: str, defect_id: str, commands: CommandsDep):
    await commands.remove_from_list(list_id, defect_id)
    return OK


# ---------------------------------------------------------------- 缺陷操作


@router.post("/defects/{defect_id}/pin")
async def pin_defect(defect_id: str, commands: CommandsDep):
    await commands.pin_defect(defect_id)
    return OK


@router.delete("/defects/{defect_id}/pin")
async def unpin_defect(defect_id: str, commands: CommandsDep):
    await commands.unpin_defect(defect_id)
    return OK


@router.post("/defects/{defect_id}/start")
async def start_manually(defect_id: str, commands: CommandsDep):
    await commands.start_manually(defect_id)
    return OK


@router.post("/defects/{defect_id}/process-now")
async def process_now(defect_id: str, commands: CommandsDep):
    await commands.process_now(defect_id)
    return OK


@router.post("/defects/{defect_id}/resume")
async def resume_defect(defect_id: str, commands: CommandsDep):
    await commands.resume(defect_id)
    return OK


@router.post("/defects/{defect_id}/continue")
async def continue_waiting(defect_id: str, commands: CommandsDep):
    """不等了:等待补充的缺陷用现有信息重新判断。"""
    await commands.continue_waiting(defect_id)
    return OK


@router.post("/defects/{defect_id}/nudge")
async def nudge(defect_id: str, commands: CommandsDep):
    """催一下:在评论区再 @ 创建人一次。"""
    await commands.nudge(defect_id)
    return OK


@router.post("/defects/{defect_id}/accept")
async def accept(defect_id: str, commands: CommandsDep, body: AcceptInput | None = None):
    await commands.accept(defect_id, **(body or AcceptInput()).model_dump())
    return OK


@router.post("/defects/{defect_id}/reject")
async def reject(defect_id: str, body: RejectInput, commands: CommandsDep):
    await commands.reject(defect_id, body.keep_changes, body.category, body.reason)
    return OK


@router.post("/defects/{defect_id}/pass")
async def pass_defect(defect_id: str, body: PassInput, commands: CommandsDep):
    await commands.pass_(defect_id, body.category, body.reason)
    return OK


@router.post("/defects/{defect_id}/conflict-resolved")
async def conflict_resolved(defect_id: str, commands: CommandsDep):
    await commands.conflict_resolved(defect_id)
    return OK


@router.post("/defects/{defect_id}/open-review")
async def open_review(defect_id: str, commands: CommandsDep):
    await commands.open_review(defect_id)
    return OK


@router.post("/defects/{defect_id}/open-editor")
async def open_editor(defect_id: str, commands: CommandsDep):
    await commands.open_review(defect_id, "editor")
    return OK


@router.post("/defects/{defect_id}/reprocess")
async def reprocess(defect_id: str, commands: CommandsDep):
    await commands.reprocess(defect_id)
    return OK


# ---------------------------------------------------------------- 补充信息


async def _read_upload(file: UploadFile, budget: int) -> bytes:
    """分块读一张上传的图片,超过单张上限或整个请求剩余额度就立刻停止,不把超大文件读进内存。"""
    data = bytearray()
    while chunk := await file.read(64 * 1024):
        data += chunk
        if len(data) > MAX_IMAGE_BYTES:
            raise InvalidInput(f"图片不能超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB")
        if len(data) > budget:
            raise InvalidInput(f"一次上传的图片总共不能超过 {MAX_REQUEST_BYTES // 1024 // 1024}MB")
    return bytes(data)


@router.post("/defects/{defect_id}/notes")
async def add_note(
    defect_id: str,
    commands: CommandsDep,
    text: Annotated[str, Form()] = "",
    images: Annotated[list[UploadFile] | None, File()] = None,
):
    """给缺陷加一条补充信息:文字和图片(multipart),至少要有一样。"""
    budget = MAX_REQUEST_BYTES
    blobs: list[bytes] = []
    for file in images or []:
        blobs.append(await _read_upload(file, budget))
        budget -= len(blobs[-1])
    note = await commands.add_note(defect_id, text, blobs)
    return note.to_json()


@router.delete("/defects/{defect_id}/notes/{note_id}")
async def delete_note(defect_id: str, note_id: str, commands: CommandsDep):
    await commands.delete_note(defect_id, note_id)
    return OK


@router.get("/defects/{defect_id}/notes/{note_id}/images/{name}")
async def note_image(defect_id: str, note_id: str, name: str, commands: CommandsDep):
    """补充里的图片。类型按文件扩展名(保存时按文件头认出来的)给,不让浏览器自己猜。"""
    path = commands.note_image_path(defect_id, note_id, name)
    return FileResponse(
        path,
        media_type=media_type_of(path.name),
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"},
    )


# ---------------------------------------------------------------- 事件流

KEEPALIVE_SECONDS = 15


@router.get("/events")
async def events(request: Request, bus: BusDep):
    """SSE 事件流。事件类型见 domain/models.py 的 ServerEvent。"""
    queue = bus.subscribe()

    async def stream():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield ": keepalive\n\n"  # 防止中间的代理断开空闲连接
                    continue
                yield f"data: {json.dumps(event.to_json(), ensure_ascii=False)}\n\n"
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# ---------------------------------------------------------------- 首次设置和设置
# 这些接口在引擎没有运行时也能用(首次设置就是靠它们完成的)

setup_router = APIRouter(prefix="/api")


@setup_router.get("/setup")
async def get_setup(runtime: RuntimeDep):
    return (await runtime.state()).to_json()


class PresenceInput(ApiModel):
    foreground: bool
    browser_notify: bool = False


@setup_router.post("/presence")
async def report_presence(body: PresenceInput, runtime: RuntimeDep):
    """页面报告现状:窗口在不在前台、浏览器能不能发系统通知。后端据此决定要不要自己发系统通知。"""
    runtime.presence.report(foreground=body.foreground, browser_notify=body.browser_notify)
    return OK


@setup_router.put("/settings")
async def put_settings(body: SettingsInput, runtime: RuntimeDep):
    state = await runtime.save_settings(
        body.settings, jenkins_token=body.jenkins_token, clear_jenkins_token=body.clear_jenkins_token
    )
    return state.to_json()


@setup_router.post("/setup/check")
async def check_setup(body: CheckInput, runtime: RuntimeDep):
    result: CheckResult = await runtime.setup.check(body.name)
    return result.to_json()


class PickAppInput(ApiModel):
    #: 要选的是哪一类应用:diff 是外部 git 客户端,editor 是代码编辑器。只能是这两个值
    kind: Literal["diff", "editor"] = "diff"


@setup_router.post("/setup/pick-app")
async def pick_app_route(runtime: RuntimeDep, body: PickAppInput | None = None):
    """弹出系统的选择窗口让用户选一个应用(用于设置「外部 diff 工具」和「代码编辑器」)。

    返回 .app 路径和 known(是不是已知适合这个用途的工具,不是的话前端会问用户一句,但不拦截);取消返回 path 为 null。
    """
    kind = body.kind if body else "diff"
    if runtime.is_dev:  # 开发(演示)模式不弹系统窗口,返回固定的假应用;端到端测试可用 /api/dev/pick-app 改结果
        path, known = runtime.dev_fakes.pick_app(kind)
        return {"path": path, "known": known}
    path = await pick_app(kind)
    return {"path": path, "known": is_known_app(path, kind) if path else False}


@setup_router.post("/setup/pick-project-dir")
async def pick_project_dir_route():
    """系统目录选择窗口只返回用户选中的路径,取消返回 null,不修改设置。"""
    return {"path": await pick_project_dir()}


@setup_router.get("/setup/app-icon")
async def app_icon(which: Literal["diff", "editor"], runtime: RuntimeDep):
    """设置里选中的应用的图标(PNG)。没有设置、不是 .app 或找不到图标时返回 404,前端退化成通用图标。

    which 只是在两个**已保存的设置**里选一个(外部 diff 工具或代码编辑器),不是路径,
    只接受白名单里的两个值:要读哪个应用完全由已保存的设置决定,请求没法让后端去读别的文件。
    """
    settings = runtime.setup.settings()
    icon = await app_icon_png(settings.diff_tool if which == "diff" else settings.editor_app)
    if icon is None:
        return error_response("没有可显示的图标", 404)
    return Response(icon, media_type="image/png", headers={"Cache-Control": "no-cache"})


class PrepareWorkspaceInput(ApiModel):
    project_id: str | None = None


@setup_router.post("/setup/workspace/prepare")
async def prepare_workspace(runtime: RuntimeDep, body: PrepareWorkspaceInput | None = None):
    state: SetupState = await runtime.reprepare_workspace(body.project_id if body else None)
    return state.to_json()


@setup_router.post("/sync")
async def sync_now(runtime: RuntimeDep):
    return {"added": await runtime.sync_now()}


# ---------------------------------------------------------------- 开发调试(仅 dev 模式挂载)

dev_router = APIRouter(prefix="/api/dev")


@dev_router.post("/new-defect")
async def dev_new_defect(commands: CommandsDep):
    return (await commands.simulate_new_defect()).to_json()


@dev_router.post("/bulk")
async def dev_bulk(body: BulkInput, commands: CommandsDep):
    from fix_mate.dev_data import fake_defects

    await commands.add_defects(fake_defects(body.count))
    return OK


@dev_router.post("/accept-failure")
async def dev_accept_failure(body: FailStepInput, runtime: RuntimeDep):
    """让接受流程的某一步失败(只有 graph 引擎的开发模式支持)。step 为空表示恢复正常。"""
    runtime.dev_fakes.fail_step(body.step)
    return OK


@dev_router.post("/jenkins-delay")
async def dev_jenkins_delay(body: JenkinsDelayInput, runtime: RuntimeDep):
    """让假 Jenkins 打包慢一点(秒),用来看接受进行中的界面;不传 seconds 恢复默认。"""
    runtime.dev_fakes.set_jenkins_delay(body.seconds)
    return OK


@dev_router.post("/feishu-new-defect")
async def dev_feishu_new_defect(runtime: RuntimeDep):
    """假装飞书上来了一条新缺陷,等轮询器拉取(用来验证轮询这条路径)。"""
    return runtime.dev_fakes.feishu_new_defect().to_json()


@dev_router.post("/feishu-gone")
async def dev_feishu_gone(body: DevFeishuGoneInput, runtime: RuntimeDep):
    """假装这条缺陷在飞书里已不在你的待处理里(被别人解决、改派等),等轮询器发现并自动跳过。"""
    runtime.dev_fakes.feishu_gone(body.id, body.reason)
    return OK


@dev_router.post("/feishu-edit")
async def dev_feishu_edit(body: DevFeishuEditInput, runtime: RuntimeDep):
    """假装有人在飞书上改了这条缺陷的标题、描述或优先级,等轮询器同步。"""
    runtime.dev_fakes.feishu_edit(body.id, title=body.title, description=body.description, priority=body.priority)
    return OK


@dev_router.post("/feishu-comment")
async def dev_feishu_comment(body: DevFeishuCommentInput, runtime: RuntimeDep):
    """假装有人在飞书这条缺陷下评论了。"""
    runtime.dev_fakes.feishu_comment(body.id, body.author, body.text)
    return OK


@dev_router.post("/feishu-media")
async def dev_feishu_media(body: DevFeishuMediaInput, runtime: RuntimeDep):
    """假装这条缺陷在飞书里有图片和视频:AI 下次处理它时读到,界面显示一行说明。"""
    runtime.dev_fakes.feishu_media(body.id, body.images, body.videos)
    return OK


@dev_router.post("/feishu-reopen")
async def dev_feishu_reopen(body: DevTargetInput, runtime: RuntimeDep):
    """假装一个已接受的缺陷在飞书上被重新打开了,等轮询器发现并自动重新排队。"""
    if not body.id:
        raise DomainError("请指定要重新打开的缺陷")
    runtime.dev_fakes.feishu_reopen(body.id)
    return OK


@dev_router.post("/next-day")
async def dev_next_day(runtime: RuntimeDep):
    """模拟过了一天:时钟拨到明天,今天的额度清零,因额度用完留在队列里的缺陷继续处理。"""
    await runtime.next_day()
    return OK


@dev_router.post("/fail")
async def dev_fail(dev: DevDep, body: DevTargetInput | None = None):
    """让正在处理的缺陷出错,转给你。"""
    await dev.fail(body.id if body else None)
    return OK


@dev_router.post("/not-code")
async def dev_not_code(dev: DevDep, body: DevTargetInput | None = None):
    """让 AI 判断正在处理的缺陷不是改代码能解决的:转给你确认。"""
    await dev.not_code(body.id if body else None)
    return OK


class DevMainMovesInput(BaseModel):
    id: str | None = None
    kind: str = "conflict"


@dev_router.post("/main-moves")
async def dev_main_moves(dev: DevDep, body: DevMainMovesInput | None = None):
    """假装同事在远端 main 上推了新提交(conflict 冲突 / related 相关但不冲突 / unrelated 无关),用来调试接受前阶段。"""
    body = body or DevMainMovesInput()
    await dev.main_moves(body.id, body.kind)
    return OK


@dev_router.post("/adjust-on-recheck")
async def dev_adjust_on_recheck(dev: DevDep, body: DevTargetInput | None = None):
    """接受前 AI 核对这个缺陷的方案时,调整一次方案。"""
    dev.adjust_on_recheck(body.id if body else None)
    return OK


@dev_router.post("/needs-info")
async def dev_needs_info(dev: DevDep, body: DevTargetInput | None = None):
    """让 AI 判断正在处理的缺陷信息不足:@ 创建人等回复(或转给你)。"""
    await dev.needs_info(body.id if body else None)
    return OK


@dev_router.post("/reply")
async def dev_reply(body: DevReplyInput, dev: DevDep):
    """假装创建人在评论区回复了。enough 为假表示信息仍然不够。"""
    await dev.reply(body.enough, body.id)
    return OK


@dev_router.post("/timeout")
async def dev_timeout(dev: DevDep, body: DevTargetInput | None = None):
    """假装等满了 3 天没人回复。"""
    await dev.timeout(body.id if body else None)
    return OK


@dev_router.post("/pick-app")
async def dev_pick_app(body: DevPickAppInput, runtime: RuntimeDep):
    """设定之后「选择应用」返回的结果(path 为 null 表示用户取消),一直有效直到重置。用来测未知应用的提示。"""
    runtime.dev_fakes.pick_result = (body.path, body.known and body.path is not None)
    return OK


@dev_router.post("/reset")
async def dev_reset(commands: CommandsDep, runtime: RuntimeDep):
    await commands.reset()
    runtime.dev_fakes.pick_result = None
    runtime.dev_fakes.set_jenkins_delay(None)
    runtime.dev_fakes.forget_comments()  # 假飞书里旧的回复不能带到重新灌入的演示数据里
    runtime.dev_fakes.forget_feishu_changes()  # 模拟的「已不在、被改、重新打开」也清掉
    return OK


def error_response(message: str, status: int) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status)
