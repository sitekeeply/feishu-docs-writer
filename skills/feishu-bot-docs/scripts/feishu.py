"""Read, publish, inspect or delete one Feishu document as the configured app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import build_opener, HTTPRedirectHandler, Request

from blocks import compile_body
from reader import document_source, render, valid_id

HOME = Path.home() / ".config" / "feishu-bot-docs"
CONFIG = HOME / "account.json"
SERVICE = "codex.feishu-bot-docs"
API = "https://open.feishu.cn/open-apis"
TOKEN = "https://accounts.feishu.cn/oauth/v3/token"
SCOPES = "docx:document docs:permission.member:create drive:drive.metadata:readonly"
READ_SCOPE = "docx:document:readonly"
WIKI_SCOPE = "wiki:wiki:readonly"
META_SCOPE = "drive:drive.metadata:readonly"
DELETE_SCOPE = "space:document:delete"


def save(path, value):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=HOME, delete=False, encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(f.name, path)


def member_type(value):
    if re.fullmatch(r"ou_[a-zA-Z0-9_-]+", value):
        return "openid"
    if re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", value):
        return "email"
    raise ValueError("请提供一名管理员的飞书邮箱或本应用下的用户 Open ID（ou_ 开头）")


def configure():
    if not sys.stdin.isatty():
        raise ValueError("请在本机交互式终端运行 setup")
    existing = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    app = existing.get("app_id") or input("企业自建应用 App ID > ").strip()
    print("企业自建应用", app)
    if not re.fullmatch(r"cli_[a-zA-Z0-9_-]+", app):
        raise ValueError("需要 cli_ 开头的 App ID")
    admin = existing.get("admin", "")
    if admin:
        print("默认管理员", admin)
    else:
        admin = input("默认管理员的飞书 Open ID 或邮箱 > ").strip()
    member_type(admin)
    print("请在钥匙串的密码提示中输入 App Secret，按提示重复输入。", flush=True)
    command = ["/usr/bin/security", "add-generic-password", "-U",
               "-a", app, "-s", SERVICE, "-w"]
    if subprocess.run(command).returncode:
        raise ValueError("钥匙串写入失败")
    save(CONFIG, {"app_id": app, "admin": admin})
    print("账户已保存。正在核对应用身份和权限。")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, body=None, token=None, *, method=None):
    headers = {}
    raw = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        raw = json.dumps(body, ensure_ascii=False).encode()
    req = Request(url, data=raw, headers=headers, method=method)
    try:
        response = build_opener(NoRedirect()).open(req, timeout=35)
    except HTTPError as exc:
        response = exc
    with response:
        status = response.status
        try:
            result = json.load(response)
        except (ValueError, UnicodeError):
            raise ValueError(f"飞书 HTTP {status}，未收到有效 JSON") from None
    if status != 200 or result.get("code") != 0:
        code = result.get("code")
        hint = {20068: "请确认当前操作所需的应用权限已开通并生效",
                99991672: "应用缺少所需接口权限，请核对应用身份权限和版本",
                1770002: "找不到文档，请核对文档 ID 和文档是否仍存在",
                1770032: "飞书拒绝访问，请确认机器人有阅读权限及文档未被限制",
                1061003: "未找到文件，不能据此认定已删除",
                1061004: "当前身份无权操作原文档或所在目录",
                1061007: "飞书报告文件已被删除，不重复操作",
                1062501: "当前身份无权操作云空间节点",
                1063001: "请检查管理员标识与文档类型",
                1063002: "请检查文档权限和企业对外分享策略",
                1063004: "当前应用无文档分享权限",
                1063003: "请检查管理员可见性和企业共享策略"}.get(code, "")
        raise ValueError(f"{urlparse(url).path} 请求失败，HTTP {status}，飞书错误码 {code} {hint}")
    return result


def login(app, scopes=SCOPES, *, quiet=False):
    secret = subprocess.run(["/usr/bin/security", "find-generic-password",
                             "-a", app, "-s", SERVICE, "-w"], capture_output=True)
    if secret.returncode or not secret.stdout.strip():
        raise ValueError("未能读取钥匙串，请检查钥匙串授权或重新运行 setup")
    result = request(TOKEN, {"grant_type": "client_credentials", "client_id": app,
                             "client_secret": secret.stdout.decode().strip(), "scope": scopes})
    missing = set(scopes.split()) - set(result.get("scope", "").split())
    if missing:
        raise ValueError("缺少应用权限 " + ", ".join(sorted(missing)))
    token = result["access_token"]
    bot = request(API + "/bot/v3/info", token=token)["bot"]
    if bot.get("activate_status") != 2 or not bot.get("open_id"):
        raise ValueError("请确认应用已启用机器人能力并已发布启用")
    if not quiet:
        print(f"机器人 {bot['app_name']}（{app}），已核对所需应用权限", file=sys.stderr)
    return token, bot["open_id"]


def metadata(token, doc):
    result = request(API + "/drive/v1/metas/batch_query?user_id_type=open_id",
                     {"request_docs": [{"doc_token": doc, "doc_type": "docx"}],
                      "with_url": True}, token)["data"]
    meta = next((m for m in result.get("metas", []) if m["doc_token"] == doc), {})
    if not meta.get("owner_id"):
        failures = result.get("failed_list", [])
        code = failures[0].get("code") if failures else "未知"
        raise ValueError(f"无法读取文档所有者（{code}）。请核对访问权限，不自动重建")
    return meta


def verify(token, expected, doc):
    meta = metadata(token, doc)
    if not expected or meta.get("owner_id") != expected:
        raise ValueError("文档所有者和当前步骤所需身份不符，停止操作")
    link = meta.get("url", "")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+\.feishu\.cn/docx/" + re.escape(doc), link):
        link = "https://www.feishu.cn/docx/" + doc
    return link


def share(token, doc, admin):
    kind = member_type(admin)
    data = request(API + f"/drive/v1/permissions/{doc}/members?type=docx&need_notification=false",
                   {"member_type": kind, "member_id": admin,
                    "type": "user", "perm": "full_access"}, token)["data"]["member"]
    actual = data.get("member_id", "")
    returned = data.get("member_type")
    match = (returned == kind and actual == admin)
    if kind == "email":
        # The single-member endpoint may normalize a submitted email to an Open ID.
        match = ((returned == "email" and actual.casefold() == admin.casefold())
                 or (returned == "openid" and actual.startswith("ou_")))
    if not match or data.get("perm") != "full_access" or data.get("type") not in (None, "", "user"):
        raise ValueError("已提交授权，但回执未能确认管理员身份或可管理权限，请检查原文档")


def link_permissions(token, doc, public, *, update):
    url = API + f"/drive/v2/permissions/{doc}/public?type=docx"
    settings = {"link_share_entity": "closed"}
    if public:
        settings = {"external_access_entity": "open", "link_share_entity": "anyone_readable",
                    "copy_entity": "anyone_can_view", "security_entity": "anyone_can_edit",
                    "comment_entity": "anyone_can_edit",
                    "manage_collaborator_entity": "collaborator_full_access"}
    if update:
        request(url, settings, token, method="PATCH")
    # The PATCH response can omit unchanged fields. Read the effective settings.
    for delay in (0, 0.5, 1.5):
        if delay:
            time.sleep(delay)
        current = request(url, token=token)["data"]["permission_public"]
        if all(current.get(k) == v for k, v in settings.items()):
            return
        if not update:
            break
    mismatch = [f"{k}={current.get(k, '未知')}" for k, v in settings.items() if current.get(k) != v]
    raise ValueError("链接权限与预期不符，请检查企业分享策略和原文档设置。" + "，".join(mismatch))


def document_blocks(token, doc, revision=None):
    """Read all blocks including tables. Do not infer visual layout from permissions."""
    query = {"page_size": 500}
    if revision is not None:
        query["document_revision_id"] = revision
    seen = set()
    while True:
        data = request(API + f"/docx/v1/documents/{doc}/blocks?" + urlencode(query),
                       token=token)["data"]
        yield from data["items"]
        if not data.get("has_more"):
            break
        page = data.get("page_token") or data.get("next_page_token")
        if not page or page in seen:
            raise ValueError("无法确认文档分页完整")
        seen.add(page)
        query["page_token"] = page


def layout(blocks):
    widths, headings, code = [], 0, 0
    for block in blocks:
        kind = block["block_type"]
        if kind == 31:
            widths.append(block["table"]["property"].get("column_width", []))
        elif kind == 14:
            code += 1
        elif 3 <= kind <= 11:
            headings += 1
    print(f"标题块 {headings}，代码块 {code}，表格列宽（像素）{widths}")


def read_document(app, source, fmt="markdown"):
    """Read the requested file as the bot, without ownership, sharing or admin checks."""
    kind, doc = document_source(source)
    scopes = READ_SCOPE if kind == "docx" else READ_SCOPE + " " + WIKI_SCOPE
    token, _ = login(app, scopes, quiet=True)
    if kind == "wiki":
        query = urlencode({"token": doc})
        node = request(API + "/wiki/v2/spaces/get_node?" + query, token=token)["data"]["node"]
        if node.get("obj_type") != "docx":
            raise ValueError("知识库节点不是新版飞书文档，暂不读取表格、文件或旧版文档")
        doc = valid_id(node["obj_token"])
    info = request(API + "/docx/v1/documents/" + doc, token=token)["data"]["document"]
    if info.get("document_id") != doc or not isinstance(info.get("revision_id"), int):
        raise ValueError("无法核实文档 ID 或版本")
    blocks = list(document_blocks(token, doc, info["revision_id"]))
    if fmt == "json":
        return json.dumps({"document": info, "blocks": blocks}, ensure_ascii=False, indent=2)
    return render(info, blocks, markdown=(fmt == "markdown"))


def inspect_doc(token, bot, source, admin):
    kind, doc = document_source(source)
    if kind != "docx":
        raise ValueError("请用 read 读取知识库，inspect 需要新版文档链接或 ID")
    actual = metadata(token, doc)["owner_id"]
    role = "机器人" if actual == bot else ("配置的管理员" if actual == admin else "其他用户")
    print("当前所有者", role, verify(token, actual, doc))
    layout(document_blocks(token, doc))
    data = request(API + f"/drive/v2/permissions/{doc}/public?type=docx", token=token)
    current = data["data"]["permission_public"]
    for key in ("external_access_entity", "link_share_entity", "copy_entity",
                "security_entity", "comment_entity", "manage_collaborator_entity"):
        print(key, current.get(key, "未知"))


def delete_document(app, source, *, confirm_id=None, expected_title=None):
    """Preview by default. Mutate exactly one explicitly identified Docx, at most once."""
    kind, doc = document_source(source)
    if kind != "docx":
        raise ValueError("只支持单篇新版文档 ID 或 /docx/ 链接，不删除知识库节点或文件夹")
    apply = confirm_id is not None
    if apply and confirm_id != doc:
        raise ValueError("待删除文档 ID 与确认 ID 不一致，未提交删除")
    scope = META_SCOPE + " " + DELETE_SCOPE if apply else META_SCOPE
    token, bot = login(app, scope, quiet=True)
    try:
        meta = metadata(token, doc)
    except (ValueError, OSError) as exc:
        raise ValueError(f"未提交删除，无法核对目标。{exc}") from None
    if meta.get("doc_token") != doc or meta.get("doc_type") != "docx":
        raise ValueError("目标 ID 或类型不符，未提交删除")
    title = meta.get("title")
    if not isinstance(title, str) or (expected_title is not None and expected_title != title):
        raise ValueError("目标标题缺失或已变化，未提交删除，请重新核对原链接")
    role = "机器人" if meta["owner_id"] == bot else "其他账号"
    print("目标文档", json.dumps(title, ensure_ascii=False), doc, "所有者", role, flush=True)
    if not apply:
        print("仅预览，未提交删除")
        return
    try:
        result = request(API + f"/drive/v1/files/{doc}?type=docx", token=token, method="DELETE")
    except (ValueError, OSError) as exc:
        raise ValueError(f"未收到删除成功回执，先查原链接或回收站，勿盲目重试。{exc}") from None
    if (result.get("data") or {}).get("task_id"):
        raise ValueError("飞书仅受理了异步任务，请查询原文档状态，不要重复删除")
    print("飞书已返回删除成功回执", doc, flush=True)
    try:
        after = metadata(token, doc)
    except (ValueError, OSError):
        print("删除后未读到原文档元数据。回收站状态须单独核实")
    else:
        if after.get("doc_token") == doc:
            raise ValueError("已收到删除回执，但仍能读到原文档。请核对回收站，不要重复删除")


def publish(token, bot, admin, title, batches, resume, public=True):
    member_type(admin)
    if not bot or admin == bot:
        raise ValueError("管理员必须是机器人以外的一名成员")
    fingerprint = hashlib.sha256(json.dumps(
        ["bot-owner-v2", bot, admin, title, public, batches], sort_keys=True).encode()).hexdigest()
    if resume is not None:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", resume):
            raise ValueError("恢复参数必须是文档 ID")
        doc = resume
        state = json.loads((HOME / (doc + ".json")).read_text())
        if state.get("fingerprint") != fingerprint or state.get("owner") != bot or state.get("admin") != admin:
            raise ValueError("不恢复旧版任务或身份、正文、标题、分享范围不一致的任务")
    else:
        print("正在创建文档。若结果不明，先核实，勿重复创建。", flush=True)
        doc = request(API + "/docx/v1/documents", {"title": title}, token)["data"]["document"]["document_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", doc):
            raise ValueError("未收到有效的文档 ID")
        print("文档 ID", doc, flush=True)
        state = {"fingerprint": fingerprint, "owner": bot, "admin": admin, "next": 0,
                 "key": str(uuid.uuid4()), "shared": False, "public": public}
        save(HOME / (doc + ".json"), state)
    journal = HOME / (doc + ".json")
    link = verify(token, bot, doc)
    print("已确认机器人为原文档所有者", link, flush=True)
    for i in range(state["next"], len(batches)):
        payload = batches[i]
        query = urlencode({"client_token": state["key"]})
        data = request(API + f"/docx/v1/documents/{doc}/blocks/{doc}/descendant?" + query,
                       payload, token)["data"]
        confirmed = {r["temporary_block_id"] for r in data["block_id_relations"] if r.get("block_id")}
        if confirmed != {b["block_id"] for b in payload["descendants"]}:
            raise ValueError("未确认所有正文块写入成功，停止共享")
        state.update(next=i + 1, key=str(uuid.uuid4()))
        save(journal, state)
        if i + 1 < len(batches):
            time.sleep(0.4)
    layout(document_blocks(token, doc))
    verify(token, bot, doc)
    if not state["shared"]:
        if state.get("admin_attempted"):
            raise ValueError("管理员授权结果未知，请先核对协作者，避免重复授权")
        state["admin_attempted"] = True
        save(journal, state)
        share(token, doc, admin)
        state["shared"] = True
        save(journal, state)
    print("已记录配置账户的可管理权限回执", flush=True)
    verify(token, bot, doc)
    # A prior PATCH may have succeeded even if the client timed out.
    apply_settings = not state.get("link_attempted")
    state["link_attempted"] = True
    save(journal, state)
    link_permissions(token, doc, public, update=apply_settings)
    state["link_verified"] = True
    save(journal, state)
    print("链接设置为互联网可读、可复制，实际访客访问需另验" if public else "链接分享已关闭")
    print("已核验机器人所有权", verify(token, bot, doc))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("setup", help="配置机器人及默认管理员并检查")
    sub.add_parser("check", help="只检查身份与权限，不创建文档")
    read = sub.add_parser("read", help="只读获取文档内容，支持文档链接、ID 及知识库文档链接")
    read.add_argument("document", help="docx 链接、文档 ID 或 wiki 链接")
    read.add_argument("--format", choices=("markdown", "text", "json"), default="markdown",
                      help="默认 Markdown，可选纯文本或含原始文档块的 JSON")
    inspect = sub.add_parser("inspect", help="只读核验所有者、排版及分享设置")
    inspect.add_argument("document", help="文档 ID 或 docx 链接")
    delete = sub.add_parser("delete", help="删除单篇新版文档，默认仅预览目标", allow_abbrev=False)
    delete.add_argument("document", help="单篇文档 ID 或 /docx/ 链接")
    operation = delete.add_mutually_exclusive_group()
    operation.add_argument("--dry-run", action="store_true", help="只核对标题、ID 和所有者（默认）")
    operation.add_argument("--confirm-id", metavar="DOCUMENT_ID", help="与指定目标 ID 完全一致时执行单篇删除")
    delete.add_argument("--expect-title", help="已知标题时精确比对，不符则不删除")
    create = sub.add_parser("create", help="创建文档或恢复同一任务，默认开启互联网链接分享",
                            description="默认允许互联网上获得链接的人阅读和复制。"
                                        "仅供协作者访问时请用 --private。")
    create.add_argument("--title", required=True)
    create.add_argument("--resume", metavar="DOCUMENT_ID", help="按原文档 ID 恢复同一任务，不另建文档")
    create.add_argument("--private", action="store_true", help="关闭链接分享，仅授权配置的管理员")
    create.add_argument("--dry-run", action="store_true", help="离线检查文稿")
    create.add_argument("file", help="UTF-8 Markdown 文件，或 - 从标准输入读取")
    args = parser.parse_args()
    if args.action == "create":
        title = args.title.strip()
        if not 1 <= len(title) <= 800 or len(title.splitlines()) != 1:
            raise ValueError("标题应为 1 至 800 字的单行纯文本")
        body = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8-sig")
        batches = compile_body(body)
        if args.dry_run:
            print("机器人为作者及所有者，配置账户为可管理协作者")
            print("离线文稿检查通过，批次", len(batches), "块数", sum(len(b["descendants"]) for b in batches))
            layout(block for batch in batches for block in batch["descendants"])
            return
    if args.action == "setup":
        configure()
    if not CONFIG.is_file():
        raise ValueError("请在 Mac 终端用当前脚本运行 setup，先配置飞书应用")
    config = json.loads(CONFIG.read_text())
    app = config["app_id"]
    if args.action == "delete":
        delete_document(app, args.document, confirm_id=args.confirm_id, expected_title=args.expect_title)
        return
    if args.action == "read":
        print(read_document(app, args.document, args.format))
        return
    token, bot = login(app)
    admin = config.get("admin", "")
    if args.action == "inspect":
        inspect_doc(token, bot, args.document, admin)
        return
    member_type(admin)
    if bot == admin:
        raise ValueError("管理员必须是机器人以外的一名成员")
    if args.action == "create":
        publish(token, bot, admin, title, batches, args.resume, public=not args.private)
    else:
        print("机器人为作者和所有者，配置账户为唯一管理员")
        login(app, READ_SCOPE, quiet=True)
        print("新版文档只读权限已核对")
        try:
            login(app, READ_SCOPE + " " + WIKI_SCOPE, quiet=True)
        except (ValueError, OSError) as error:
            print("知识库只读权限未确认", error, file=sys.stderr)
        else:
            print("知识库只读权限已核对")
        try:
            login(app, META_SCOPE + " " + DELETE_SCOPE, quiet=True)
        except (ValueError, OSError) as error:
            print("单篇文档删除接口权限未确认", error, file=sys.stderr)
        else:
            print("单篇文档删除接口权限已核对，具体文档仍受其自身权限限制")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, EOFError) as error:
        print("未完成。", error, file=sys.stderr)
        sys.exit(1)
