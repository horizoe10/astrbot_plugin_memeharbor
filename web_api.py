"""Authenticated AstrBot Plugin Pages endpoints for the MemeHarbor web app."""

import asyncio
import base64
import hashlib
import re
import time
import uuid

from astrbot.api import logger
from astrbot.api.web import error_response, file_response, json_response, request

from . import memepack, studio
from .curation import DIMENSIONS
from .library import INBOX_TAGS, SORTS, BlockedError, in_inbox, tags_from
from .remote import RemoteLibrary

PLUGIN = "astrbot_plugin_memeharbor"
VIEWS = ("all", "inbox", "trash", "review")
MAX_BATCH = 10000
# Library methods an instance using this library remotely may run here.
REMOTE_CALLS = {
    "add",
    "update_tags",
    "rename_tag",
    "recycle",
    "annotate",
    "save_ai",
    "flag_review",
    "block",
    "set_shared",
    "undo",
    "mark_sent",
    "snapshot",
    "tagged_ids",
    "log_operation",
    "operations",
}


def data_url(data, mime="image/webp"):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def origin_label(origin):
    if not origin:
        return "早期图库"
    if origin == "web":
        return "网页导入"
    if origin == "batch_record":
        return "聊天记录导入"
    if ":" not in origin:
        return "早期导入"
    kind, _, chat = origin.rpartition(":")
    if len(chat) > 14:
        # QQ official group ids are long hashes; keep both ends readable.
        chat = f"{chat[:6]}…{chat[-4:]}"
    if kind.endswith(":group"):
        return f"群 {chat}"
    if kind.endswith(":private"):
        return "私聊"
    return origin


def light(item):
    """Card fields without image data; thumbnails are fetched separately."""
    return {
        "id": item["id"],
        "tags": item["tags"],
        "created": item["created"],
        "sent": item["sent"],
        "deleted": item["deleted"],
        "gif": item["filename"].lower().endswith(".gif"),
        "inbox": in_inbox(item),
        "review": bool(item.get("review")),
        "auto": item["owner"] == "auto",
        "origin": origin_label(item["origin"]),
        "width": item.get("width", 0),
        "height": item.get("height", 0),
        "frames": item.get("frames", 0),
        "shared": bool(item.get("shared")),
        "ai": item.get("ai_checked", 0),
    }


def quoted(tags):
    return "".join(f"「{t}」" for t in tags)


class GalleryAPI:
    def register_gallery(self, context):
        for endpoint, handler, methods in (
            ("home", self.web_home, ["GET"]),
            ("analyze", self.web_analyze, ["POST"]),
            ("list", self.web_list, ["GET"]),
            ("thumbs", self.web_thumbs, ["GET"]),
            ("image/<image_id>", self.gallery_image, ["GET"]),
            ("recommend/<image_id>", self.web_recommend, ["GET"]),
            ("clusters", self.web_clusters, ["GET"]),
            ("tags", self.gallery_tags, ["GET"]),
            ("tag_health", self.web_tag_health, ["GET"]),
            ("insights", self.web_insights, ["GET"]),
            ("scopes", self.web_scopes, ["GET"]),
            ("preview", self.web_preview, ["GET"]),
            ("similar", self.gallery_similar, ["GET"]),
            ("operations", self.web_operations, ["GET"]),
            ("action", self.gallery_action, ["POST"]),
            ("upload", self.gallery_upload, ["POST"]),
            ("export", self.gallery_export, ["GET"]),
            ("file/<image_id>", self.gallery_file, ["GET"]),
            ("packs", self.web_packs, ["GET"]),
            ("pack_action", self.web_pack_action, ["POST"]),
            ("pack_export/<pack_id>", self.web_pack_export, ["GET"]),
            ("collect_url", self.web_collect_url, ["POST"]),
            ("caption_preview", self.web_caption_preview, ["POST"]),
            ("health", self.web_health, ["GET"]),
            ("ai", self.web_ai, ["POST"]),
            ("remote/catalog", self.remote_catalog, ["GET"]),
            ("remote/call", self.remote_call, ["POST"]),
        ):
            context.register_web_api(
                f"/{PLUGIN}/{endpoint}", handler, methods, "MemeHarbor gallery"
            )

    def check_login(self):
        if not request.username:
            raise ValueError("请通过已登录的 AstrBot 管理面板打开图库")
        if isinstance(self.library, RemoteLibrary):
            raise ValueError("本实例正在使用远程图库，请到主实例的网页图库整理图片")

    async def respond(self, build, status=400):
        """Run a blocking builder off the event loop with the shared error shape."""
        try:
            self.check_login()
            return json_response(await asyncio.to_thread(build))
        except (ValueError, TypeError, KeyError) as exc:
            return error_response(str(exc), status_code=status)
        except OSError:
            return error_response("读取图库文件失败", status_code=500)

    def card(self, item):
        public = light(item)
        public["caption"], public["ocr"] = item["caption"], item["ocr"]
        public["ai_tags"] = item.get("ai_tags") or []
        try:
            public["thumbnail"] = data_url(self.library.thumbnail_data(item))
        except (OSError, ValueError):
            public["thumbnail"] = None
        return public

    def select(self, query, view, sort="new"):
        if view not in VIEWS:
            raise ValueError("未知的图库视图")
        if sort not in SORTS:
            raise ValueError("未知的排序方式")
        if len(query) > 200:
            raise ValueError("搜索条件请控制在 200 字以内")
        items = self.library.search(
            query,
            view == "trash",
            bool(self.config.get("case_sensitive", False)),
            sort,
            None,
            bool(self.config.get("partial_match", True)),
            view == "review",
        )
        return [item for item in items if in_inbox(item)] if view == "inbox" else items

    def counts(self):
        stats = self.library.stats()
        return {
            "all": stats["total"],
            "inbox": stats["inbox"],
            "trash": stats["deleted"],
            "review": stats["review"],
        }

    # ---------- overview ----------

    async def web_home(self):
        def build():
            with self.library.connect() as connection:
                pending = connection.execute(
                    "SELECT COUNT(*) FROM images WHERE phash_checked=0"
                ).fetchone()[0]
            stats = self.library.stats()
            insights = self.library.insights(30)
            health = self.library.tag_health(30)
            return {
                "stats": {k: v for k, v in stats.items() if k != "top_sent"},
                "analysis_pending": pending,
                "similar_groups": None
                if pending
                else len(self.library.similar_groups()),
                "searches": insights["searches"],
                "top_searches": insights["top"][:8],
                "misses": [m for m in insights["misses"] if not m["now"]][:6],
                "recent": [
                    {"origin": origin_label(o), "count": n}
                    for o, n in self.library.recent_collections(7)[:6]
                ],
                "health": {
                    "duplicates": len(health["duplicates"]),
                    "singletons": len(health["singletons"]),
                    "example": health["duplicates"][0]
                    if health["duplicates"]
                    else None,
                },
                "operations": self.library.operations(5),
                "ai_enabled": bool(self.config.get("ai_enabled", False)),
                "ai_batch": bool(self.config.get("ai_batch", False)),
                "ai": self.library.ai_progress(),
                "packs": len(self.library.packs()),
                "library_scope": self.config.get("library_scope", "shared"),
                "review_mode": bool(self.config.get("review_mode", False)),
                "last_backup": self.library.last_backup(self.backups),
                "backup_days": self.number("auto_backup_days", 7, 0, 60),
            }

        return await self.respond(build)

    async def web_analyze(self):
        # Older images are analysed in small batches; the page calls this until done.
        return await self.respond(lambda: {"pending": self.library.fill_phashes(40)})

    # ---------- browsing ----------

    async def web_list(self):
        query = str(request.query.get("q", ""))
        view = str(request.query.get("view", "all"))
        sort = str(request.query.get("sort", "new"))
        offset = max(0, request.query.get("offset", 0, type=int) or 0)
        limit = min(300, max(1, request.query.get("limit", 120, type=int) or 120))

        def build():
            items = self.select(query, view, sort)
            return {
                "items": [light(i) for i in items[offset : offset + limit]],
                "total": len(items),
                "offset": offset,
                "counts": self.counts(),
            }

        return await self.respond(build)

    async def web_thumbs(self):
        raw = str(request.query.get("ids", ""))

        def build():
            ids = [int(i) for i in raw.split(",") if i.strip().isdigit()][:80]
            thumbs = {}
            for image_id in ids:
                try:
                    item = self.library.get(image_id, True)
                    thumbs[str(image_id)] = data_url(self.library.thumbnail_data(item))
                except (OSError, ValueError):
                    thumbs[str(image_id)] = None
            return {"thumbs": thumbs}

        return await self.respond(build)

    async def gallery_image(self, image_id):
        def build():
            item = self.library.get(image_id, True)
            data, mime, meta = self.library.original_data(item)
            return dict(
                self.card(item),
                preview=data_url(data, mime),
                owner=item["owner"],
                template=self.library.templates().get(item["id"]),
                packs=self.library.image_packs(item["id"]),
                **meta,
            )

        return await self.respond(build, status=404)

    async def web_recommend(self, image_id):
        return await self.respond(
            lambda: {"tags": self.library.recommendations(image_id)}, status=404
        )

    async def web_clusters(self):
        def build():
            clusters = self.library.inbox_clusters()
            return {
                "clusters": [[light(i) for i in group] for group in clusters[:30]],
                "total": len(clusters),
            }

        return await self.respond(build)

    # ---------- tags ----------

    async def gallery_tags(self):
        def build():
            return {
                "tags": self.library.tag_overview(30),
                "inbox_tags": list(INBOX_TAGS),
                "aliases": self.library.aliases(),
                "dimensions": self.library.dimensions(),
                "dimension_names": list(DIMENSIONS),
                "counters": self.library.counters(),
            }

        return await self.respond(build)

    async def web_tag_health(self):
        return await self.respond(lambda: self.library.tag_health(30))

    # ---------- what groups look for ----------

    async def web_insights(self):
        days = request.query.get("days", 30, type=int) or 30
        days = min(max(days, 1), 180)

        def build():
            data = self.library.insights(days)
            data["top_sent"] = [
                dict(light(i), sends=i["sends"], swaps=i["swaps"], likes=i["likes"])
                for i in self.library.top_sent(days, 24)
            ]
            return data

        return await self.respond(build)

    def known_scopes(self):
        found = {}
        for item in self.library.search() + self.library.search(deleted=True):
            for origin in [item["origin"], *item["scopes"]]:
                if ":group:" in origin:
                    found[origin] = origin_label(origin)
        with self.library.insights_db() as connection:
            for (scope,) in connection.execute("SELECT DISTINCT scope FROM search_log"):
                if ":group:" in scope:
                    found[scope] = origin_label(scope)
        return found

    async def web_scopes(self):
        def build():
            return {
                "mode": self.config.get("library_scope", "shared"),
                "scopes": [
                    {"scope": scope, "label": label}
                    for scope, label in sorted(
                        self.known_scopes().items(), key=lambda e: e[1]
                    )
                ],
            }

        return await self.respond(build)

    async def web_preview(self):
        """Show what a group would get for a query, using the chat's own rules."""
        query = str(request.query.get("q", "")).strip()
        scope = str(request.query.get("scope", ""))
        mode = str(request.query.get("mode", "search"))

        def build():
            if not query:
                raise ValueError("请输入要预览的内容")
            if len(query) > 200:
                raise ValueError("搜索条件请控制在 200 字以内")
            visible = self.visible_scope(scope) if scope else None
            case = bool(self.config.get("case_sensitive", False))
            if mode == "quick":
                # Quick replies need an exact tag (or alias), also inside "来张猫".
                command_word, args = self.split(query)
                _, natural, _ = self.natural_words(query)
                words = [command_word] if command_word and not args else []
                words += [w for w in natural if w not in words]
                items = []
                for word in words:
                    tag = self.trigger_target(word)
                    items = [
                        i
                        for i in self.library.search(tag, False, case, "new", visible)
                        if self.fold(tag) in [self.fold(t) for t in i["tags"]]
                    ]
                    if items:
                        break
                command = query
            else:
                boost = None
                if scope:
                    boost = {
                        k: v["sends"] + 2 * v["likes"] - v["swaps"]
                        for k, v in self.library.send_stats(scope).items()
                    }
                items = self.library.search(
                    query,
                    False,
                    case,
                    "best",
                    visible,
                    bool(self.config.get("partial_match", True)),
                    False,
                    boost,
                )
                command = "搜图 " + query
            recent = (
                self.library.sent_recently(
                    scope, self.number("repeat_hours", 6, 0, 168)
                )
                if scope
                else {}
            )
            cards = [dict(light(i), recent=i["digest"] in recent) for i in items[:60]]
            return {
                "items": cards,
                "total": len(items),
                "command": command,
                "mode": mode,
                "scope_mode": self.config.get("library_scope", "shared"),
                "recent": sum(c["recent"] for c in cards),
            }

        return await self.respond(build)

    async def gallery_similar(self):
        def build():
            remaining = self.library.fill_phashes(60)
            groups = self.library.similar_groups()
            return {
                "pending": remaining,
                "total_groups": len(groups),
                "groups": [[self.card(item) for item in g] for g in groups[:40]],
            }

        return await self.respond(build)

    async def web_operations(self):
        return await self.respond(lambda: {"operations": self.library.operations(30)})

    # ---------- changes ----------

    def logged(self, action, summary, ids, change):
        """Apply a change and record before/after states so it can be undone."""
        before = self.library.snapshot(ids)
        result = change()
        after = self.library.snapshot(ids)
        operation = self.library.log_operation(
            "web:" + str(request.username), action, summary, before, after
        )
        return result, operation

    async def gallery_action(self):
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = body.get("action")
            selection = body.get("select")
            if isinstance(selection, dict):
                # "Select every result" is resolved here, across all pages.
                items = await asyncio.to_thread(
                    self.select,
                    str(selection.get("q", "")),
                    str(selection.get("view", "all")),
                )
                ids = [item["id"] for item in items]
            else:
                ids = body.get("ids", [])
            if (
                not isinstance(ids, list)
                or len(ids) > MAX_BATCH
                or any(type(i) is not int or i < 1 for i in ids)
            ):
                raise ValueError(f"图片编号格式错误，单次最多 {MAX_BATCH} 张")
            ids = list(dict.fromkeys(ids))
            if action == "describe":
                if len(ids) != 1:
                    raise ValueError("一次请选择一张图片识别")
                item = await asyncio.to_thread(self.library.get, ids[0])
                return json_response(await self.describe_image(item))
            async with self.mutation:
                result = await asyncio.to_thread(self.apply_action, action, ids, body)
            return json_response(result)
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)

    def apply_action(self, action, ids, body):
        library = self.library
        if action in {"add", "remove", "replace"}:
            if not ids:
                raise ValueError("请先选择图片")
            labels = tags_from(body.get("tags", ""))
            if action != "replace" and not labels:
                raise ValueError("请先输入标签")
            summary = {
                "add": f"为 {len(ids)} 张图片添加{quoted(labels)}",
                "remove": f"从 {len(ids)} 张图片移除{quoted(labels)}",
                "replace": f"修改了 {len(ids)} 张图片的标签"
                if len(ids) > 1
                else f"修改了图片 #{ids[0]} 的标签",
            }[action]
            _, operation = self.logged(
                "tags", summary, ids, lambda: library.update_tags(ids, action, labels)
            )
            return {
                "message": f"已更新 {len(ids)} 张图片",
                "count": len(ids),
                "undo": operation,
            }
        if action == "finish":
            if not ids:
                raise ValueError("请先选择图片")
            labels = [t for t in tags_from(body.get("tags", "")) if t not in INBOX_TAGS]
            if not labels:
                raise ValueError("请先输入标签")
            count, operation = self.logged(
                "finish",
                f"整理了 {len(ids)} 张图片，标签{quoted(labels)}",
                ids,
                lambda: library.finish(ids, labels),
            )
            return {
                "message": f"已为这 {count} 张图打上标签",
                "count": count,
                "undo": operation,
            }
        if action in {"delete", "restore"}:
            if not ids:
                raise ValueError("请先选择图片")
            restore = action == "restore"
            summary = f"{'恢复' if restore else '把'} {len(ids)} 张图片{'' if restore else '移入回收站'}"
            _, operation = self.logged(
                action, summary, ids, lambda: library.recycle(ids, restore)
            )
            return {
                "message": f"已{'恢复' if restore else '移入回收站'} {len(ids)} 张图片",
                "count": len(ids),
                "undo": operation,
            }
        if action == "rename":
            old, new = body.get("old", ""), body.get("new", "")
            if (
                not isinstance(old, str)
                or not old
                or not isinstance(new, str)
                or not new
            ):
                raise ValueError("请填写原标签和新标签")
            affected = library.tagged_ids([old])
            count, operation = self.logged(
                "rename",
                f"把「{old}」改为「{new}」",
                affected,
                lambda: library.rename_tag(old, new),
            )
            return {
                "message": f"已把 {count} 张图片的「{old}」改为「{new}」",
                "count": count,
                "undo": operation,
            }
        if action == "merge_tags":
            sources = [str(t) for t in body.get("sources", []) if str(t).strip()]
            target = str(body.get("target", "")).strip()
            if not sources or not target:
                raise ValueError("请选择要合并的标签和目标标签")
            affected = library.tagged_ids(sources)
            count, operation = self.logged(
                "merge_tags",
                f"把{quoted(sources)}合并到「{target}」",
                affected,
                lambda: library.merge_tags(sources, target),
            )
            return {
                "message": f"已合并，{count} 张图片的标签有变化",
                "count": count,
                "undo": operation,
            }
        if action == "merge_all":
            keeps = body.get("keeps") or {}
            if not isinstance(keeps, dict):
                raise ValueError("请求格式无效")
            groups = library.similar_groups()
            if not groups:
                raise ValueError("没有需要合并的相似图片")
            members = [item["id"] for group in groups for item in group]
            (done, moved, skipped), operation = self.logged(
                "merge",
                f"合并全部 {len(groups)} 组相似图片",
                members,
                lambda: library.merge_groups(groups, keeps),
            )
            message = f"已合并 {done} 组相似图片，{moved} 张移入回收站"
            if skipped:
                message += f"；{skipped} 组合并后标签超过 24 个，已跳过"
            return {"message": message, "count": moved, "undo": operation}
        if action == "merge":
            keep = body.get("keep")
            if type(keep) is not int or keep not in ids:
                raise ValueError("请选择要保留的图片")
            count, operation = self.logged(
                "merge",
                f"合并 {len(ids)} 张相似图片到 #{keep}",
                ids,
                lambda: library.merge(keep, ids),
            )
            return {
                "message": f"已合并 {count} 张相似图片到 #{keep}，其余移入回收站",
                "count": count,
                "undo": operation,
            }
        if action in {"approve", "reject"}:
            if not ids:
                raise ValueError("请先选择图片")
            approve = action == "approve"
            count, operation = self.logged(
                "review",
                f"{'通过' if approve else '拒绝'}了 {len(ids)} 张投稿",
                ids,
                lambda: library.set_review(ids, approve),
            )
            return {
                "message": f"已通过 {count} 张投稿，群里现在能搜到了"
                if approve
                else f"已拒绝 {count} 张投稿，图片移入回收站",
                "count": count,
                "undo": operation,
            }
        if action == "dismiss":
            library.dismiss_similar(ids)
            return {"message": "已标记为不相似，不再提示"}
        if action == "alias_set":
            alias, tag = library.set_alias(body.get("alias", ""), body.get("tag", ""))
            return {"message": f"已设置：发「{alias}」等于找「{tag}」"}
        if action == "alias_remove":
            library.remove_alias(body.get("alias", ""))
            return {"message": "已删除别名"}
        if action == "undo":
            result = library.undo(body.get("operation"))
            message = f"已撤销：{result['summary']}"
            if result["conflicts"]:
                message += f"（{result['conflicts']} 张之后又被改过，已保留现状）"
            return {"message": message, **result}
        if action == "dimension_set":
            tags = [str(t) for t in body.get("tags") or [] if str(t).strip()]
            dimension = str(body.get("dimension") or "")
            if not tags:
                raise ValueError("请先选择标签")
            count = library.set_dimension(tags, dimension)
            if dimension:
                return {"message": f"已把 {count} 个标签归到「{dimension}」"}
            return {"message": f"已清除 {count} 个标签的维度"}
        if action == "counters_set":
            answers = library.set_counters(
                body.get("tag", ""), body.get("counters") or []
            )
            if answers:
                return {
                    "message": f"「{body.get('tag')}」的对线标签：{'、'.join(answers)}"
                }
            return {"message": f"已清除「{body.get('tag')}」的对线标签"}
        if action == "counters_starter":
            added = library.add_starter_counters()
            if not added:
                return {
                    "message": "常用的对线组合需要两边的标签都在图库里，现在没有可以添加的"
                }
            return {"message": f"已添加 {added} 组常用对线标签"}
        if action in {"block", "flag", "share", "unshare"}:
            if not ids:
                raise ValueError("请先选择图片")
            change, summary, message = {
                "block": (
                    lambda: library.block(ids, str(body.get("reason", ""))),
                    f"拉黑 {len(ids)} 张图片",
                    f"已拉黑 {len(ids)} 张，图片移入回收站，以后不会再被收录",
                ),
                "flag": (
                    lambda: library.flag_review(ids),
                    f"把 {len(ids)} 张图片移回待审核",
                    f"已把 {len(ids)} 张移回待审核，群里暂时搜不到",
                ),
                "share": (
                    lambda: library.set_shared(ids, True),
                    f"共享 {len(ids)} 张图片",
                    f"已共享 {len(ids)} 张，分群图库时每个群都能搜到",
                ),
                "unshare": (
                    lambda: library.set_shared(ids, False),
                    f"取消共享 {len(ids)} 张图片",
                    f"已取消共享 {len(ids)} 张",
                ),
            }[action]
            _, operation = self.logged(action, summary, ids, change)
            return {"message": message, "count": len(ids), "undo": operation}
        if action == "unblock":
            library.unblock(body.get("block_id"))
            return {"message": "已移出黑名单，以后可以再收这张图"}
        if action == "slim":
            if not ids:
                raise ValueError("请先选择图片")
            changed, saved = library.slim(ids)
            return {
                "message": f"已压缩 {changed} 张，省下 {saved / 1048576:.1f} MB"
                if changed
                else "这些图已经不大，或压缩后也小不了多少，没有改动",
                "count": changed,
            }
        if action == "template_set":
            if len(ids) != 1:
                raise ValueError("请选择一张图片")
            library.set_template(
                ids[0], body.get("box"), str(body.get("style", "white"))
            )
            return {"message": "已设为配字模板，群里发「配字 标签 文字」就会用它"}
        if action == "template_remove":
            if len(ids) != 1:
                raise ValueError("请选择一张图片")
            library.remove_template(ids[0])
            return {"message": "已取消配字模板"}
        raise ValueError("未知操作")

    async def gallery_upload(self):
        temporary = None
        try:
            self.check_login()
            files = await request.files()
            upload = files.get("file")
            if upload is None:
                raise ValueError("请选择图片、普通图片 ZIP 或本插件备份")
            is_zip = str(upload.filename or "").lower().endswith(".zip")
            limit = memepack.MAX_PACK_BYTES if is_zip else self.library.max_bytes
            data = await upload.read(limit + 1)
            if len(data) > limit:
                raise ValueError(f"上传文件不能超过 {limit // 1048576} MB")
            async with self.mutation:
                if is_zip:
                    temporary = self.library.cache / f"import-{uuid.uuid4().hex}.zip"
                    await asyncio.to_thread(temporary.write_bytes, data)
                    if await asyncio.to_thread(memepack.is_pack_archive, temporary):
                        report = await asyncio.to_thread(
                            memepack.import_pack,
                            self.library,
                            temporary,
                            "web:" + request.username,
                            False,
                            "upload",
                        )
                    else:
                        report = await asyncio.to_thread(
                            self.library.import_upload_archive,
                            temporary,
                            "web:" + request.username,
                        )
                    head = (
                        f"已导入图包「{report['pack']}」："
                        if "pack" in report
                        else "已"
                    )
                    return json_response(
                        {
                            "message": f"{head}处理 {report['imported']} 张图片，新增 {report['added']} 张，重复合并 {report['duplicates']} 张，跳过 {report['skipped']} 个文件，失败 {report['failed']} 张",
                            **report,
                        }
                    )
                try:
                    item, duplicate = await asyncio.to_thread(
                        self.library.add,
                        data,
                        ["待整理"],
                        "web:" + request.username,
                        "web",
                    )
                except BlockedError as exc:
                    raise ValueError(
                        "这张图在黑名单里，可以在「体检」里移出黑名单"
                    ) from exc
                return json_response(
                    {
                        "message": f"图片 {item['id']} {'已在图库中，已合并' if duplicate else '已导入'}",
                        "id": item["id"],
                        "imported": 1,
                        "added": int(not duplicate),
                        "duplicates": int(duplicate),
                        "skipped": 0,
                        "failed": 0,
                        "errors": [],
                    }
                )
        except Exception as exc:
            return error_response(
                str(exc)
                if isinstance(exc, ValueError)
                else "导入失败，请确认文件完整且是支持的图片、普通图片 ZIP 或本插件备份",
                status_code=400,
            )
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    async def gallery_export(self):
        try:
            self.check_login()
            async with self.mutation:
                path = await asyncio.to_thread(self.library.export)
            return file_response(
                path, filename="memeharbor-backup.zip", content_type="application/zip"
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

    async def gallery_file(self, image_id):
        try:
            self.check_login()
            item = await asyncio.to_thread(self.library.get, image_id, True)
            return file_response(
                self.library.path(item),
                filename=f"image-{item['id']}" + self.library.path(item).suffix,
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=404)

    # ---------- image packs and subscriptions ----------

    async def web_packs(self):
        def build():
            return {
                "packs": self.library.packs(),
                "subscriptions": self.library.subscriptions(),
            }

        return await self.respond(build)

    async def web_pack_action(self):
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = body.get("action")
            if action == "check":
                subscription = next(
                    (
                        s
                        for s in await asyncio.to_thread(self.library.subscriptions)
                        if s["id"] == body.get("id")
                    ),
                    None,
                )
                if subscription is None:
                    raise ValueError("没有找到这个订阅")
                return json_response(
                    {"message": await self.refresh_subscription(subscription)}
                )
            selection = body.get("select")
            if isinstance(selection, dict):
                # "Select every result" in the library adds all matches to a pack.
                items = await asyncio.to_thread(
                    self.select,
                    str(selection.get("q", "")),
                    str(selection.get("view", "all")),
                )
                body["ids"] = [item["id"] for item in items]
            async with self.mutation:
                result = await asyncio.to_thread(self.apply_pack_action, action, body)
            return json_response(result)
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)

    def apply_pack_action(self, action, body):
        library = self.library
        ids = body.get("ids") or []
        if not isinstance(ids, list) or any(type(i) is not int for i in ids):
            raise ValueError("图片编号格式错误")
        if action in {"create", "update"}:
            pack = library.save_pack(
                body.get("name", ""),
                body.get("description", ""),
                body.get("query", ""),
                body.get("id") if action == "update" else None,
            )
            if ids:
                library.pack_add(pack["id"], ids)
            verb = "创建" if action == "create" else "保存"
            return {"message": f"已{verb}图包「{pack['name']}」", "pack": pack}
        if action == "delete":
            pack = library.pack(int(body.get("id")))
            library.delete_pack(pack["id"])
            return {"message": f"已删除图包「{pack['name']}」，图片本身不受影响"}
        if action in {"add", "remove"}:
            pack = library.pack(int(body.get("id")))
            if not ids:
                raise ValueError("请先选择图片")
            if action == "add":
                library.pack_add(pack["id"], ids)
                return {"message": f"已把 {len(ids)} 张加入「{pack['name']}」"}
            library.pack_remove(pack["id"], ids)
            return {
                "message": f"已从「{pack['name']}」移出 {len(ids)} 张；符合图包搜索条件的图仍会算在包里"
            }
        if action == "subscribe":
            library.add_subscription(body.get("url", ""), bool(body.get("review")))
            return {"message": "已订阅，点「检查更新」马上导入，之后每天自动检查一次"}
        if action == "unsubscribe":
            library.remove_subscription(body.get("id"))
            return {"message": "已取消订阅，已经导入的图片保留"}
        raise ValueError("未知操作")

    async def web_pack_export(self, pack_id):
        try:
            self.check_login()
            pack = await asyncio.to_thread(self.library.pack, int(pack_id))
            async with self.mutation:
                path = await asyncio.to_thread(
                    memepack.export_pack,
                    self.library,
                    pack["id"],
                    str(request.username),
                )
            safe = re.sub(r'[\\/:*?"<>|]', "_", pack["name"])
            return file_response(
                path, filename=f"{safe}.memepack.zip", content_type="application/zip"
            )
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)

    async def refresh_subscription(self, subscription):
        """Download a subscribed pack and import it when it changed; returns a summary."""
        target = self.library.cache / f"subscription-{uuid.uuid4().hex}.zip"
        known = subscription["etag"]
        try:
            etag = await memepack.download(
                subscription["url"],
                target,
                "" if known.startswith("sha256:") else known,
            )
            if etag == "":
                # No ETag from the server: compare the file itself.
                data = await asyncio.to_thread(target.read_bytes)
                etag = "sha256:" + hashlib.sha256(data).hexdigest()
            if etag is None or etag == known:
                status = "没有更新"
            else:
                async with self.mutation:
                    report = await asyncio.to_thread(
                        memepack.import_pack,
                        self.library,
                        target,
                        "subscription",
                        bool(subscription["inbox"]),
                        subscription["url"],
                    )
                status = f"新增 {report['added']} 张，已有 {report['duplicates']} 张"
                await asyncio.to_thread(
                    self.library.update_subscription,
                    subscription["id"],
                    name=report["pack"],
                    etag=etag,
                    added=subscription["added"] + report["added"],
                )
        except Exception as exc:
            status = str(exc) if isinstance(exc, ValueError) else "下载或导入失败"
            await asyncio.to_thread(
                self.library.update_subscription,
                subscription["id"],
                checked=time.time(),
                status=status,
            )
            raise ValueError(status) from exc
        finally:
            target.unlink(missing_ok=True)
        await asyncio.to_thread(
            self.library.update_subscription,
            subscription["id"],
            checked=time.time(),
            status=status,
        )
        return status

    async def subscription_loop(self):
        """Check every subscribed pack once a day."""
        while True:
            try:
                for subscription in await asyncio.to_thread(self.library.subscriptions):
                    if time.time() - subscription["checked"] < 86400:
                        continue
                    try:
                        await self.refresh_subscription(subscription)
                    except ValueError as exc:
                        logger.warning(
                            "MemeHarbor pack subscription %s: %s",
                            subscription["url"],
                            exc,
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("MemeHarbor pack subscriptions failed", exc_info=True)
            await asyncio.sleep(3600)

    # ---------- quick collect, captions, health and AI ----------

    async def web_collect_url(self):
        """Add one picture by URL or base64 data; used by the page and the userscript."""
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            url = str(body.get("url") or "").strip()
            encoded = str(body.get("data") or "")
            if url:
                if not re.match(r"^https?://", url):
                    raise ValueError("只支持 http:// 或 https:// 开头的图片地址")
                data = await self.media.read(url)
            elif encoded:
                data = await self.media.read(
                    encoded
                    if encoded.startswith("data:image/")
                    else "base64://" + encoded
                )
            else:
                raise ValueError("请提供图片地址或图片数据")
            labels = self.library.canonical(tags_from(body.get("tags") or "")) or [
                "待整理"
            ]
            async with self.mutation:
                try:
                    item, duplicate = await asyncio.to_thread(
                        self.library.add,
                        data,
                        labels,
                        "web:" + str(request.username),
                        "web",
                    )
                except BlockedError as exc:
                    raise ValueError("这张图在黑名单里") from exc
            return json_response(
                {
                    "message": f"图片 {item['id']} 已在图库中，已补上标签"
                    if duplicate
                    else f"已收进图库：#{item['id']}（{'、'.join(labels)}）",
                    "id": item["id"],
                    "duplicate": duplicate,
                }
            )
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)
        except Exception:
            return error_response("下载图片失败，请检查地址", status_code=400)

    async def web_caption_preview(self):
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            text = str(body.get("text") or "").strip()[:80] or "配字预览"

            def build():
                item = self.library.get(body.get("id"), True)
                data, suffix = studio.caption(
                    self.library.path(item),
                    text,
                    body.get("box"),
                    str(body.get("style") or "white"),
                )
                mime = "image/gif" if suffix == ".gif" else "image/png"
                return {"preview": data_url(data, mime)}

            return json_response(await asyncio.to_thread(build))
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)

    async def web_health(self):
        def build():
            report = self.library.health()
            return {
                "groups": {
                    name: [dict(light(e), bytes=e["bytes"]) for e in entries[:300]]
                    for name, entries in report.items()
                },
                "counts": {name: len(entries) for name, entries in report.items()},
                "blocked": [
                    {
                        "id": row["id"],
                        "reason": row["reason"],
                        "at": row["at"],
                        "thumbnail": data_url(row["thumbnail"])
                        if row["thumbnail"]
                        else None,
                    }
                    for row in self.library.blocked()
                ],
                "ai": self.library.ai_progress(),
            }

        return await self.respond(build)

    async def web_ai(self):
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = body.get("action")
            if action == "retry":
                count = await asyncio.to_thread(self.library.retry_ai_failed)
                return json_response(
                    {"message": f"已把 {count} 张识别失败的图放回队列"}
                )
            if (
                not self.config.get("ai_enabled", False)
                or not str(self.config.get("ai_provider_id", "")).strip()
            ):
                raise ValueError("请先在插件配置中开启 AI，并选择 AI 使用的模型")
            if action == "batch":
                limit = min(20, max(1, int(body.get("count") or 10)))
                result = await self.run_ai_batch(limit)
                message = f"识别了 {result['done']} 张"
                if result["failed"]:
                    message += f"，{result['failed']} 张失败（模型需要支持看图）"
                return json_response(dict(result, message=message))
            if action == "classify":
                count = await self.classify_tags()
                return json_response({"message": f"AI 把 {count} 个标签分好了维度"})
            raise ValueError("未知操作")
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)

    # ---------- other instances using this library ----------

    async def remote_catalog(self):
        known = str(request.query.get("known", ""))
        return await self.respond(lambda: self.library.catalog(known))

    async def remote_call(self):
        try:
            self.check_login()
            body = await request.json(default={})
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            method, args = body.get("method"), body.get("args")
            if method not in REMOTE_CALLS or not isinstance(args, list):
                raise ValueError("不支持的远程图库操作，请确认两边的表情港湾版本一致")
            if method == "add" and args:
                # Pictures travel as base64 inside the JSON body.
                args[0] = base64.b64decode(args[0], validate=True)
            async with self.mutation:
                result = await asyncio.to_thread(getattr(self.library, method), *args)
            return json_response({"result": result})
        except (ValueError, TypeError) as exc:
            return error_response(str(exc), status_code=400)
