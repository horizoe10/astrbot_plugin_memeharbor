"""Chat features for fun: captions, quote cards, picture edits, favorites,
the guessing game and monthly or yearly chat reports."""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import random
import time
import uuid

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain, Reply

from . import studio
from .library import INBOX_TAGS, SIMILAR_DISTANCE, analyze, tags_from

GAME_SECONDS = 60
GAME_MODES = {"局部": "局部", "模糊": "马赛克", "马赛克": "马赛克", "描述": "描述"}
CAPTION_USAGE = "用法：配字 熊猫头 今天不想上班（先写图的标签或编号，再写文字）；也可以引用一张图发「配字 文字」"


def month_start(moment):
    local = time.localtime(moment)
    return time.mktime((local.tm_year, local.tm_mon, 1, 0, 0, 0, 0, 0, -1))


class FunMixin:
    # ---------- shared helpers ----------

    async def send_made(self, event, data, suffix):
        """Send a picture the plugin just made (not stored in the library)."""
        path = self.library.cache / f"made-{uuid.uuid4().hex}{suffix}"
        await asyncio.to_thread(path.write_bytes, data)
        await event.send(event.chain_result([Image.fromFileSystem(str(path))]))

    def check_collect(self, event):
        if self.config.get("collect_admin_only", False) and not self.admin(event):
            raise ValueError("目前只有管理员可以往图库里加图")

    # ---------- 配字 ----------

    async def caption_command(self, event, args):
        if not args:
            raise ValueError(CAPTION_USAGE)
        self.censor(args)
        images = []
        if self.media.has_media(event):
            images, _ = await self.media.load(event)
        if images:
            source, box, style, text = images[0], None, "white", args
        else:
            key, _, text = args.partition(" ")
            if not text.strip():
                raise ValueError(CAPTION_USAGE)
            templates = await asyncio.to_thread(self.library.templates)
            item = await self.caption_base(event, key, templates)
            template = templates.get(item["id"]) or {}
            source = await asyncio.to_thread(self.library.path, item)
            box, style = template.get("box"), template.get("style", "white")
        data, suffix = await asyncio.to_thread(
            studio.caption, source, text.strip()[:80], box, style
        )
        await self.send_made(event, data, suffix)

    async def caption_base(self, event, key, templates):
        """The picture to write on: by id, else a template (or any picture) with the tag."""
        if key.lstrip("#").isdigit():
            return await self.fetch(event, key)
        items = await self.search(key, event=event, partial=True)
        pool = [i for i in items if i["id"] in templates] or items
        if not pool:
            raise ValueError(
                f"没有「{key}」的图，换个词，或在网页图库里把图设为配字模板"
            )
        return random.choice(pool[:30])

    # ---------- 入典 ----------

    async def quote_command(self, event, args):
        reply = next(
            (s for s in event.get_messages() or [] if isinstance(s, Reply)), None
        )
        if reply is None:
            raise ValueError(
                "请引用一条群友的文字消息，再发「入典」；样式可选：语录、气泡、报纸"
            )
        style = studio.QUOTE_STYLES.get(args.strip() or "语录")
        if style is None:
            raise ValueError("样式可选：语录、气泡、报纸")
        text = (reply.message_str or "").strip() or "".join(
            getattr(s, "text", "") for s in reply.chain or [] if isinstance(s, Plain)
        ).strip()
        if not text:
            raise ValueError("引用的消息里没有文字，入典需要一句话")
        self.check_collect(event)
        self.censor(text)
        name = str(reply.sender_nickname or reply.sender_id or "群友")
        avatar = await self.avatar_of(event, reply.sender_id)
        data = await asyncio.to_thread(
            studio.quote_card,
            text,
            name,
            avatar,
            style,
            time.strftime("%Y 年 %m 月 %d 日"),
        )
        tags = ["群语录"]
        try:
            tags += tags_from([name.strip("-#").replace("|", "")[:32]])
        except ValueError:
            pass
        review = bool(self.config.get("review_mode", False)) and not self.admin(event)
        async with self.mutation:
            item, _ = await asyncio.to_thread(
                self.library.add,
                data,
                tags,
                self.owner(event),
                self.scope(event),
                True,
                review,
            )
        await self.send_made(event, data, ".png")
        await self.say(
            event,
            f"📜 已提交入典（#{item['id']}），管理员审核通过后就能搜到"
            if review
            else f"📜 已入典 #{item['id']}，发「搜图 群语录」随时翻出来",
        )

    async def avatar_of(self, event, user_id):
        """A QQ avatar for OneBot chats; other platforms get a drawn initial."""
        if event.get_platform_name() != "aiocqhttp" or not str(user_id).isdigit():
            return None
        try:
            return await self.media.read(
                f"https://q1.qlogo.cn/g?b=qq&nk={user_id}&s=640"
            )
        except Exception:
            return None

    # ---------- 改图 ----------

    async def edit_command(self, event, args):
        words = args.split()
        if not words:
            raise ValueError(
                "用法：引用一张图发「改图 倒放」；可用："
                + "、".join(studio.EDITS)
                + "；两张图发「改图 闪图」，也可以写编号：改图 镜像 12"
            )
        operation, ids = words[0], words[1:7]
        sources = []
        for image_id in ids:
            item = await self.fetch(event, image_id)
            sources.append(await asyncio.to_thread(self.library.path, item))
        if not sources:
            sources, _ = await self.media.load(event)
            if not sources:
                raise ValueError(
                    "请引用或附上一张图，或在后面写图片编号，例如「改图 倒放 12」"
                )
        if operation == "闪图":
            data, suffix = await asyncio.to_thread(studio.flash, sources)
        else:
            data, suffix = await asyncio.to_thread(studio.edit, sources[0], operation)
        await self.send_made(event, data, suffix)

    # ---------- favorites ----------

    async def favorite_ids(self, event):
        return await asyncio.to_thread(self.library.favorite_ids, self.owner(event))

    async def favorite_last(self, event, session):
        ids = session["last"]
        await asyncio.to_thread(self.library.favorite, self.owner(event), ids)
        await asyncio.to_thread(self.library.feedback, self.scope(event), ids, 1)
        await self.say(
            event, "⭐ 收藏好了。发「我的收藏」翻看，说「来张我的猫」会先从收藏里挑"
        )

    async def favorite_picture(self, event):
        """Favorite a quoted or attached picture that is already in the library."""
        images, _ = await self.media.load(event)
        if not images:
            raise ValueError("没读到图片，请引用一张图再发「收藏」")
        digest = hashlib.sha256(images[0]).hexdigest()
        visible = self.visible(event)
        found = [i for i in await self.search(event=event) if i["digest"] == digest]
        if not found:
            facts = await asyncio.to_thread(analyze, images[0])
            near = await asyncio.to_thread(
                self.library.nearest, facts["phash"], visible, 1
            )
            found = [near[0][1]] if near and near[0][0] <= SIMILAR_DISTANCE else []
        if not found:
            raise ValueError("这张还不在图库里，先「收集」它再收藏")
        await asyncio.to_thread(
            self.library.favorite, self.owner(event), [found[0]["id"]]
        )
        await self.say(event, f"⭐ 收藏好了（#{found[0]['id']}）")

    async def show_favorites(self, event, query):
        favorites = await self.favorite_ids(event)
        if not favorites:
            raise ValueError("还没有收藏。机器人发图后 2 分钟内说「收藏」就能收进来")
        matched = {i["id"] for i in await self.search(query, event=event, partial=True)}
        ids = [i for i in favorites if i in matched]
        if not ids:
            raise ValueError(f"收藏里没有「{query}」的图")
        title = "我的收藏" + (f"「{query}」" if query else "")
        await self.show_page(event, ids=ids, title=title)

    async def quick_favorite(self, event, word):
        """「我的猫」: this member's favorites with the tag, else None."""
        if not word.startswith("我的") or len(word) <= 2:
            return None
        favorites = set(await self.favorite_ids(event))
        tag = self.trigger_target(word[2:])
        items = [i for i in await self.tagged(tag, event) if i["id"] in favorites]
        return (tag, items) if items else None

    # ---------- guessing game ----------

    async def start_game(self, event, args):
        scope = self.scope(event)
        if self.games.get(scope):
            raise ValueError("上一局还没结束，直接说出你的答案吧")
        mode = GAME_MODES.get(args.strip() or "局部")
        if mode is None:
            raise ValueError("玩法可选：猜图（看局部）、猜图 模糊、猜图 描述")
        items = [
            i
            for i in await self.search(event=event)
            if [t for t in i["tags"] if t not in INBOX_TAGS]
            and (mode != "描述" or i["caption"])
        ]
        if not items:
            raise ValueError(
                "图库里还没有可以猜的图"
                + ("（描述玩法需要先用 AI 识图）" if mode == "描述" else "")
            )
        # Prefer pictures the group rarely sees, so the game revives old ones.
        items.sort(key=lambda i: (i["sent"], random.random()))
        item = random.choice(items[: max(5, len(items) // 3)])
        tags = [t for t in item["tags"] if t not in INBOX_TAGS]
        aliases = await asyncio.to_thread(self.library.aliases)
        answers = {self.fold(t) for t in tags} | {
            self.fold(a) for a, t in aliases.items() if t in tags
        }
        token = uuid.uuid4().hex
        self.games[scope] = {
            "item": item,
            "tags": tags,
            "answers": answers,
            "level": 0,
            "mode": mode,
            "token": token,
        }
        await self.send_game_hint(event, self.games[scope], first=True)
        self.spawn(self.game_timeout(event, scope, token))

    async def send_game_hint(self, event, game, first=False):
        item = game["item"]
        intro = (
            f"🧩 猜猜这是哪张表情？{GAME_SECONDS} 秒内直接说出它的标签就算猜对；"
            "说「提示」看更多，「不猜了」公布答案"
            if first
            else f"🔍 提示 {game['level']}："
        )
        if game["mode"] == "描述":
            hint = (
                item["caption"] if first else f"有个标签以「{game['tags'][0][0]}」开头"
            )
            await self.say(event, f"{intro}\n{hint}")
            return
        path = await asyncio.to_thread(self.library.path, item)
        data = await asyncio.to_thread(
            studio.crop_challenge, path, game["level"], game["mode"], game["token"]
        )
        cache = self.library.cache / f"game-{uuid.uuid4().hex}.png"
        await asyncio.to_thread(cache.write_bytes, data)
        await event.send(
            event.chain_result([Plain(intro), Image.fromFileSystem(str(cache))])
        )

    async def game_timeout(self, event, scope, token):
        await asyncio.sleep(GAME_SECONDS)
        game = self.games.get(scope)
        if game and game["token"] == token:
            await self.reveal(event, scope, None)

    async def game_turn(self, event, text):
        """Handle a message during a game; True when it was a guess, hint or give-up."""
        scope = self.scope(event)
        game = self.games.get(scope)
        if not game or not text:
            return False
        if text == "提示":
            if game["level"] >= 2:
                await self.say(event, "提示已经用完了，再想想，或者说「不猜了」")
            else:
                game["level"] += 1
                await self.send_game_hint(event, game)
            return True
        if text in {"不猜了", "公布答案", "揭晓答案"}:
            await self.reveal(event, scope, None)
            return True
        guess = self.fold(text)
        if guess in game["answers"] or any(
            len(answer) >= 2 and answer in guess for answer in game["answers"]
        ):
            await self.reveal(event, scope, event)
            return True
        return False

    async def reveal(self, event, scope, winner):
        game = self.games.pop(scope, None)
        if game is None:
            return
        item = game["item"]
        if winner is None:
            await self.say(event, f"⏰ 公布答案：{'、'.join(game['tags'])}")
        else:
            name = winner.get_sender_name() or "这位群友"
            await asyncio.to_thread(
                self.library.record_game_win, scope, self.owner(winner), item["id"]
            )
            await self.remember_member(winner)
            await self.say(
                event,
                f"🎉 {name} 猜对了！标签：{'、'.join(game['tags'])}\n"
                f"它还缺什么标签？{GAME_SECONDS} 秒内发「补标签 词语」帮它补上",
            )
            self.remember(
                self.tag_windows,
                scope,
                {"id": item["id"], "expires": time.monotonic() + GAME_SECONDS},
            )
        try:
            await self.send_images(event, [item], explicit=True, kind="game")
        except ValueError:
            pass

    async def add_game_tags(self, event, words):
        scope = self.scope(event)
        window = self.tag_windows.get(scope)
        if not window or window["expires"] < time.monotonic():
            raise ValueError("现在没有可以补标签的图，先「猜图」吧")
        labels = [t for t in tags_from(words)[:3] if t not in INBOX_TAGS]
        if not labels:
            raise ValueError("用法：补标签 可爱 无语（最多 3 个）")
        self.censor(" ".join(labels))
        image_id = window["id"]
        async with self.mutation:
            await self.chat_logged(
                event,
                "tags",
                f"猜图后给图片 #{image_id} 补上" + "".join(f"「{w}」" for w in labels),
                [image_id],
                lambda: self.library.update_tags([image_id], "add", labels),
            )
        await self.say(event, f"✅ 已补上：{'、'.join(labels)}，谢谢！")

    # ---------- reports ----------

    async def report_command(self, event, yearly):
        now = time.time()
        if yearly:
            since = time.mktime((time.localtime(now).tm_year, 1, 1, 0, 0, 0, 0, 0, -1))
            title, period = "本群斗图年报", time.strftime("%Y 年", time.localtime(now))
        else:
            since = month_start(now)
            title, period = (
                "本群斗图月报",
                time.strftime("%Y 年 %m 月", time.localtime(now)),
            )
        path = await self.render_report(self.scope(event), since, now, title, period)
        if path is None:
            raise ValueError("这段时间群里还没有斗图记录")
        await event.send(event.chain_result([Image.fromFileSystem(str(path))]))

    async def render_report(self, scope, since, until, title, period):
        data = await asyncio.to_thread(self.library.chat_report, scope, since, until)
        if not data["sends"] and not data["collected"] and not data["searches"]:
            return None
        pictures = []
        for item in data["pictures"]:
            try:
                pictures.append(
                    (await asyncio.to_thread(self.library.path, item), item["sends"])
                )
            except ValueError:
                pictures.append((None, item["sends"]))
        stamp = f"{period} · {time.strftime('%m-%d', time.localtime(since))} 至 {time.strftime('%m-%d', time.localtime(until - 1))}"
        image = await asyncio.to_thread(
            studio.report_card, title, stamp, data, pictures
        )
        path = self.library.cache / f"report-{uuid.uuid4().hex}.jpg"
        await asyncio.to_thread(path.write_bytes, image)
        return path

    def report_group(self, scope, umo):
        if ":group:" not in scope:
            return False
        chosen = {str(v) for v in self.config.get("report_groups", []) or []}
        return not chosen or bool(chosen & {scope.rpartition(":")[2], umo})

    async def report_loop(self):
        """On the 1st after 10:00, post last month's report to the chosen groups."""
        while True:
            try:
                local = time.localtime()
                if (
                    self.config.get("report_auto", False)
                    and local.tm_mday == 1
                    and local.tm_hour >= 10
                ):
                    await self.post_monthly_reports()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("MemeHarbor monthly report failed", exc_info=True)
            await asyncio.sleep(1800)

    async def post_monthly_reports(self):
        until = month_start(time.time())
        since = month_start(until - 86400)
        local = time.localtime(since)
        period = f"{local.tm_year}-{local.tm_mon:02d}"
        days = calendar.monthrange(local.tm_year, local.tm_mon)[1]
        for scope, umo in await asyncio.to_thread(self.library.chats):
            if not self.report_group(scope, umo):
                continue
            if await asyncio.to_thread(self.library.report_sent, scope, period):
                continue
            await asyncio.to_thread(self.library.mark_report_sent, scope, period)
            path = await self.render_report(
                scope,
                since,
                until,
                "上月斗图月报",
                f"{local.tm_year} 年 {local.tm_mon} 月（{days} 天）",
            )
            if path is None:
                continue
            try:
                await self.context.send_message(
                    umo,
                    MessageChain(
                        chain=[
                            Plain("📊 上个月的斗图月报来啦"),
                            Image.fromFileSystem(str(path)),
                        ]
                    ),
                )
            except Exception:
                logger.warning(
                    "MemeHarbor could not post a monthly report to %s", scope
                )
