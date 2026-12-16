"""Library features beyond the catalog itself.

Image packs, tag dimensions, counter tags (对线), caption templates, the block
list, pack subscriptions, AI recognition results, library health, quote search
and per-chat social records (members, favorites, guessing game, reports).
CurationMixin is mixed into Library and relies on its connect(), insights_db(),
_entries(), search(), get() and the other catalog methods.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time

DIMENSIONS = ("角色", "情绪", "动作", "场景", "梗")
CAPTION_STYLES = ("white", "black", "yellow")
# Common "answer this with that" pairs, added only where both tags exist.
STARTER_COUNTERS = (
    ("嘲讽", "无语"),
    ("嘲讽", "反弹"),
    ("挑衅", "不服"),
    ("挑衅", "反弹"),
    ("骂人", "反弹"),
    ("得意", "嘲讽"),
    ("问号", "解释"),
    ("疑惑", "解释"),
    ("生气", "摸摸"),
    ("生气", "冷静"),
    ("哭", "摸摸"),
    ("哭", "抱抱"),
    ("伤心", "抱抱"),
    ("夸", "害羞"),
    ("点赞", "害羞"),
    ("谢谢", "不客气"),
    ("道歉", "原谅"),
    ("催", "在做了"),
    ("震惊", "淡定"),
    ("晚安", "晚安"),
    ("早安", "早安"),
)
# A pack name is used as "@name" inside queries, so it cannot contain separators.
PACK_NAME = re.compile(r"^[^\s,，、;；|@#\-][^\s,，、;；|]{0,23}$")
HEAVY_BYTES = 2 * 1048576


class CurationMixin:
    CURATION_SCHEMA = """
        CREATE TABLE IF NOT EXISTS packs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            description TEXT NOT NULL DEFAULT '',
            query TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pack_items (
            pack_id INTEGER NOT NULL,
            image_id INTEGER NOT NULL,
            PRIMARY KEY (pack_id, image_id)
        );
        CREATE TABLE IF NOT EXISTS tag_dimensions (
            tag TEXT PRIMARY KEY,
            dimension TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS counters (
            tag TEXT NOT NULL,
            counter TEXT NOT NULL,
            PRIMARY KEY (tag, counter)
        );
        CREATE TABLE IF NOT EXISTS templates (
            image_id INTEGER PRIMARY KEY,
            box TEXT NOT NULL,
            style TEXT NOT NULL DEFAULT 'white'
        );
        CREATE TABLE IF NOT EXISTS blocked (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            digest TEXT NOT NULL,
            phash TEXT NOT NULL DEFAULT '',
            thumbnail BLOB,
            reason TEXT NOT NULL DEFAULT '',
            at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL DEFAULT '',
            inbox INTEGER NOT NULL DEFAULT 0,
            etag TEXT NOT NULL DEFAULT '',
            checked REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '',
            added INTEGER NOT NULL DEFAULT 0
        );
    """
    INSIGHTS_SCHEMA = """
        CREATE TABLE IF NOT EXISTS members (
            scope TEXT NOT NULL,
            user TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            at REAL NOT NULL,
            PRIMARY KEY (scope, user)
        );
        CREATE TABLE IF NOT EXISTS chats (
            scope TEXT PRIMARY KEY,
            umo TEXT NOT NULL,
            at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS favorites (
            user TEXT NOT NULL,
            image_id INTEGER NOT NULL,
            at REAL NOT NULL,
            PRIMARY KEY (user, image_id)
        );
        CREATE TABLE IF NOT EXISTS game_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at REAL NOT NULL,
            scope TEXT NOT NULL,
            user TEXT NOT NULL,
            image_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reports (
            scope TEXT NOT NULL,
            period TEXT NOT NULL,
            at REAL NOT NULL,
            PRIMARY KEY (scope, period)
        );
    """

    # ---------- image packs ----------

    def pack_members(self, names):
        """Pack name (casefolded) -> image ids: chosen images plus query matches."""
        wanted = {name.casefold() for name in names if name}
        if not wanted:
            return {}
        with self.connect() as connection:
            packs = [
                row
                for row in connection.execute("SELECT id, name, query FROM packs")
                if row["name"].casefold() in wanted
            ]
            items = connection.execute(
                "SELECT pack_id, image_id FROM pack_items"
            ).fetchall()
        members = {}
        for pack in packs:
            ids = {row["image_id"] for row in items if row["pack_id"] == pack["id"]}
            if pack["query"]:
                ids |= {item["id"] for item in self.search(pack["query"], partial=True)}
            members[pack["name"].casefold()] = ids
        return members

    def packs(self):
        with self.connect() as connection:
            rows = [
                dict(row)
                for row in connection.execute("SELECT * FROM packs ORDER BY name")
            ]
        members = self.pack_members(row["name"] for row in rows)
        active = {
            item["id"]: item
            for item, _, _ in self._entries()
            if not item["deleted"] and not item.get("review")
        }
        for row in rows:
            ids = [i for i in members.get(row["name"].casefold(), ()) if i in active]
            row["count"] = len(ids)
            row["cover"] = max(ids, key=lambda i: (active[i]["sent"], i), default=None)
        return rows

    def pack(self, key):
        """A pack by id or name."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM packs WHERE id=? OR name=?", (key, str(key))
            ).fetchone()
        if row is None:
            raise ValueError("没有找到这个图包")
        return dict(row)

    def save_pack(self, name, description="", query="", pack_id=None, source=""):
        name = re.sub(r"[\x00-\x1f]", "", str(name)).strip()
        if not PACK_NAME.match(name):
            raise ValueError(
                "图包名 1～24 个字，不能有空格、逗号或 |，也不能以 @ # - 开头"
            )
        query = str(query or "").strip()
        if len(query) > 200 or "@" in query:
            raise ValueError("图包的搜索条件最多 200 字，且不能再引用其他图包")
        description = str(description or "").strip()[:200]
        try:
            with self.connect() as connection:
                if pack_id:
                    cursor = connection.execute(
                        "UPDATE packs SET name=?, description=?, query=? WHERE id=?",
                        (name, description, query, int(pack_id)),
                    )
                    if not cursor.rowcount:
                        raise ValueError("没有找到这个图包")
                else:
                    cursor = connection.execute(
                        "INSERT INTO packs(name, description, query, source, created) VALUES(?,?,?,?,?)",
                        (name, description, query, source, time.time()),
                    )
                    pack_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"已经有叫「{name}」的图包了") from exc
        self.invalidate()
        return self.pack(int(pack_id))

    def delete_pack(self, pack_id):
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM pack_items WHERE pack_id=?", (int(pack_id),)
            )
            connection.execute("DELETE FROM packs WHERE id=?", (int(pack_id),))
        self.invalidate()

    def pack_add(self, pack_id, ids):
        self.pack(int(pack_id))
        with self.connect() as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO pack_items(pack_id, image_id) VALUES(?,?)",
                [(int(pack_id), int(i)) for i in ids],
            )
        self.invalidate()
        return len(ids)

    def pack_remove(self, pack_id, ids):
        with self.connect() as connection:
            connection.executemany(
                "DELETE FROM pack_items WHERE pack_id=? AND image_id=?",
                [(int(pack_id), int(i)) for i in ids],
            )
        self.invalidate()
        return len(ids)

    def image_packs(self, image_id):
        """Packs holding a picture; manual is False when only the pack's query matches."""
        with self.connect() as connection:
            packs = connection.execute(
                "SELECT id, name FROM packs ORDER BY name"
            ).fetchall()
            manual = {
                row[0]
                for row in connection.execute(
                    "SELECT pack_id FROM pack_items WHERE image_id=?", (int(image_id),)
                )
            }
        members = self.pack_members(row["name"] for row in packs)
        return [
            {"id": row["id"], "name": row["name"], "manual": row["id"] in manual}
            for row in packs
            if int(image_id) in members.get(row["name"].casefold(), ())
        ]

    # ---------- tag dimensions and counter tags ----------

    def dimensions(self):
        with self.connect() as connection:
            return dict(connection.execute("SELECT tag, dimension FROM tag_dimensions"))

    def set_dimension(self, tags, dimension):
        if dimension and dimension not in DIMENSIONS:
            raise ValueError("维度只能是：" + "、".join(DIMENSIONS))
        with self.connect() as connection:
            for tag in tags:
                if dimension:
                    connection.execute(
                        "INSERT OR REPLACE INTO tag_dimensions(tag, dimension) VALUES(?,?)",
                        (str(tag), dimension),
                    )
                else:
                    connection.execute(
                        "DELETE FROM tag_dimensions WHERE tag=?", (str(tag),)
                    )
        self.invalidate()
        return len(tags)

    def counters(self):
        """Tag -> tags that answer it, e.g. 嘲讽 -> [无语, 反弹]."""
        result = {}
        with self.connect() as connection:
            for tag, counter in connection.execute(
                "SELECT tag, counter FROM counters ORDER BY rowid"
            ):
                result.setdefault(tag, []).append(counter)
        return result

    def set_counters(self, tag, counters):
        tag = catalog.tags_from([str(tag)])
        if len(tag) != 1:
            raise ValueError("请选择一个标签")
        answers = self.canonical(catalog.tags_from(counters))
        with self.connect() as connection:
            connection.execute("DELETE FROM counters WHERE tag=?", (tag[0],))
            connection.executemany(
                "INSERT OR IGNORE INTO counters(tag, counter) VALUES(?,?)",
                [(tag[0], answer) for answer in answers],
            )
        self.invalidate()
        return answers

    def counter_tags(self, tags):
        table = self.counters()
        return list(dict.fromkeys(c for tag in tags for c in table.get(tag, [])))

    def add_starter_counters(self):
        """Add the common pairs whose tags (or aliases) both exist; returns how many."""
        existing = set(self.tag_counts())
        aliases = self.aliases()
        pairs = []
        for tag, counter in STARTER_COUNTERS:
            tag = aliases.get(tag.casefold(), tag)
            counter = aliases.get(counter.casefold(), counter)
            if tag in existing and counter in existing:
                pairs.append((tag, counter))
        with self.connect() as connection:
            before = connection.total_changes
            connection.executemany(
                "INSERT OR IGNORE INTO counters(tag, counter) VALUES(?,?)", pairs
            )
            added = connection.total_changes - before
        self.invalidate()
        return added

    def rename_curated(self, connection, old, new):
        """Carry a tag's dimension and counter pairs over when it is renamed."""
        if old == new:
            return
        connection.execute(
            "UPDATE OR IGNORE tag_dimensions SET tag=? WHERE tag=?", (new, old)
        )
        connection.execute("DELETE FROM tag_dimensions WHERE tag=?", (old,))
        connection.execute(
            "UPDATE OR IGNORE counters SET tag=? WHERE tag=?", (new, old)
        )
        connection.execute(
            "UPDATE OR IGNORE counters SET counter=? WHERE counter=?", (new, old)
        )
        connection.execute("DELETE FROM counters WHERE tag=? OR counter=?", (old, old))

    # ---------- caption templates ----------

    def templates(self):
        """Image id -> {"box": [x, y, w, h] as fractions, "style": name}."""
        with self.connect() as connection:
            return {
                row[0]: {"box": json.loads(row[1]), "style": row[2]}
                for row in connection.execute(
                    "SELECT image_id, box, style FROM templates"
                )
            }

    def set_template(self, image_id, box, style="white"):
        item = self.get(image_id)
        try:
            x, y, w, h = (float(v) for v in box)
        except (TypeError, ValueError) as exc:
            raise ValueError("文字框格式不对") from exc
        if (
            not (0 <= x < 1 and 0 <= y < 1 and 0.05 <= w and 0.05 <= h)
            or x + w > 1.001
            or y + h > 1.001
        ):
            raise ValueError("文字框要在图片范围内，且不能太小")
        if style not in CAPTION_STYLES:
            raise ValueError("未知的文字样式")
        with self.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO templates(image_id, box, style) VALUES(?,?,?)",
                (item["id"], json.dumps([x, y, w, h]), style),
            )
        self.invalidate()

    def remove_template(self, image_id):
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM templates WHERE image_id=?", (int(image_id),)
            )
        self.invalidate()

    # ---------- block list ----------

    def block(self, ids, reason=""):
        """Never collect these pictures (or near copies) again; they go to the trash."""
        items = [self.get(image_id, True) for image_id in ids]
        rows = []
        for item in items:
            try:
                thumbnail = self.thumbnail_data(item, 160)
            except (OSError, ValueError):
                thumbnail = None
            rows.append(
                (
                    item["digest"],
                    item["phash"],
                    thumbnail,
                    str(reason)[:100],
                    time.time(),
                )
            )
        with self.connect() as connection:
            connection.executemany(
                "INSERT INTO blocked(digest, phash, thumbnail, reason, at) VALUES(?,?,?,?,?)",
                rows,
            )
        active = [item["id"] for item in items if not item["deleted"]]
        if active:
            self.recycle(active)
        self.invalidate()
        return len(items)

    def unblock(self, block_id):
        with self.connect() as connection:
            connection.execute("DELETE FROM blocked WHERE id=?", (int(block_id),))
        self.invalidate()

    def blocked(self):
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT id, thumbnail, reason, at FROM blocked ORDER BY id DESC"
                )
            ]

    def is_blocked(self, digest, phash):
        with self.connect() as connection:
            rows = connection.execute("SELECT digest, phash FROM blocked").fetchall()
        size = catalog.HASH_BITS // 2
        mine = catalog.hash_parts(phash) if len(phash or "") == size else None
        for blocked_digest, blocked_hash in rows:
            if blocked_digest == digest:
                return True
            if (
                mine
                and len(blocked_hash) == size
                and catalog.hash_distance(mine, catalog.hash_parts(blocked_hash))
                <= catalog.SIMILAR_DISTANCE
            ):
                return True
        return False

    # ---------- shared pictures (per-group library mode) ----------

    def set_shared(self, ids, shared=True):
        with self.connect() as connection:
            connection.executemany(
                "UPDATE images SET shared=? WHERE id=?",
                [(int(bool(shared)), int(i)) for i in ids],
            )
        self.invalidate()
        return len(ids)

    # ---------- AI recognition ----------

    def ai_pending(self, limit=10):
        """Active pictures the AI has not described yet, inbox and newest first."""
        items = [
            item
            for item, _, _ in self._entries()
            if not item["deleted"] and not item.get("ai_checked")
        ]
        items.sort(key=lambda item: (not catalog.in_inbox(item), -item["id"]))
        return [self.copy(item) for item in items[:limit]]

    def ai_progress(self):
        active = [item for item, _, _ in self._entries() if not item["deleted"]]
        states = [item.get("ai_checked", 0) for item in active]
        return {
            "total": len(active),
            "done": states.count(1),
            "failed": states.count(2),
            "pending": states.count(0),
        }

    def save_ai(self, image_id, caption, ocr, tags):
        with self.connect() as connection:
            connection.execute(
                "UPDATE images SET caption=?, ocr=?, ai_tags=?, ai_checked=1 WHERE id=?",
                (
                    str(caption)[:1000],
                    str(ocr)[:3000],
                    json.dumps(list(tags)[:6], ensure_ascii=False),
                    int(image_id),
                ),
            )
        self.invalidate()

    def mark_ai_failed(self, image_id):
        with self.connect() as connection:
            connection.execute(
                "UPDATE images SET ai_checked=2 WHERE id=?", (int(image_id),)
            )
        self.invalidate()

    def retry_ai_failed(self):
        with self.connect() as connection:
            count = connection.execute(
                "UPDATE images SET ai_checked=0 WHERE ai_checked=2"
            ).rowcount
        self.invalidate()
        return count

    def flag_review(self, ids):
        """Send active pictures back to review, e.g. when the AI finds them unsafe."""
        with self.connect() as connection:
            changed = sum(
                connection.execute(
                    "UPDATE images SET review=1 WHERE id=? AND deleted IS NULL",
                    (int(image_id),),
                ).rowcount
                for image_id in ids
            )
        self.invalidate()
        return changed

    def search_text(self, phrase, visible=None, limit=60):
        """Pictures whose recognized text contains a line, tolerating OCR slips.

        An exact (punctuation-free) match ranks first; otherwise at least 60%
        of the line's character pairs must appear in the picture's text.
        """
        key = catalog.plain(str(phrase)).casefold()
        if len(key) < 2:
            raise ValueError("台词至少要两个字")
        pairs = {key[i : i + 2] for i in range(len(key) - 1)}
        ranked = []
        for item, _, text in self._entries():
            if item["deleted"] or item.get("review") or not text:
                continue
            if visible is not None and not visible(item):
                continue
            if key in text:
                score = 2 + len(key) / len(text)
            else:
                score = sum(pair in text for pair in pairs) / len(pairs)
                if score < 0.6:
                    continue
            ranked.append((score, item))
        ranked.sort(key=lambda entry: (-entry[0], -entry[1]["id"]))
        return [self.copy(item) for _, item in ranked[:limit]]

    # ---------- library health ----------

    def health(self, zombie_days=120):
        """Pictures worth a second look, by problem."""
        now = time.time()
        report = {
            "blurry": [],
            "screenshots": [],
            "zombies": [],
            "heavy": [],
            "stale": [],
        }
        for item, _, _ in self._entries():
            if item["deleted"] or item.get("review"):
                continue
            width, height = item["width"], item["height"]
            try:
                size = self.path(item).stat().st_size
            except (OSError, ValueError):
                size = 0
            entry = dict(self.copy(item), bytes=size)
            if width and height and (min(width, height) < 96 or width * height < 19600):
                report["blurry"].append(entry)
            if (width and height and height > 2.2 * width and height >= 1000) or len(
                item["ocr"]
            ) > 150:
                report["screenshots"].append(entry)
            if catalog.in_inbox(item):
                if item["created"] < now - 30 * 86400:
                    report["stale"].append(entry)
            elif not item["sent"] and item["created"] < now - zombie_days * 86400:
                report["zombies"].append(entry)
            if size > HEAVY_BYTES:
                report["heavy"].append(entry)
        report["heavy"].sort(key=lambda entry: -entry["bytes"])
        return report

    def slim(self, ids, limit=HEAVY_BYTES):
        """Replace large originals with a smaller copy; returns (changed, bytes saved).

        This cannot be undone: the file and its digest change.
        """
        changed = saved = 0
        for image_id in ids:
            item = self.get(image_id)
            original = self.path(item)
            before = original.stat().st_size
            if before <= limit:
                continue
            smaller = self.sendable(item, limit)
            data = smaller.read_bytes()
            if smaller == original or len(data) >= before:
                continue
            digest = hashlib.sha256(data).hexdigest()
            filename = digest + smaller.suffix
            facts = catalog.analyze(data)
            target = self.resources / filename
            with self.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if connection.execute(
                    "SELECT 1 FROM images WHERE digest=?", (digest,)
                ).fetchone():
                    continue
                target.write_bytes(data)
                connection.execute(
                    "UPDATE images SET filename=?, digest=?, phash=?, width=?, height=?, frames=? WHERE id=?",
                    (
                        filename,
                        digest,
                        facts["phash"],
                        facts["width"],
                        facts["height"],
                        facts["frames"],
                        item["id"],
                    ),
                )
            original.unlink(missing_ok=True)
            changed += 1
            saved += before - len(data)
        self.invalidate()
        return changed, saved

    # ---------- subscriptions to published packs ----------

    def subscriptions(self):
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute("SELECT * FROM subscriptions ORDER BY id")
            ]

    def add_subscription(self, url, inbox=False):
        url = str(url).strip()
        if not re.match(r"^https?://\S+$", url) or len(url) > 500:
            raise ValueError("请填写以 http:// 或 https:// 开头的图包地址")
        try:
            with self.connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO subscriptions(url, inbox) VALUES(?,?)",
                    (url, int(bool(inbox))),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("已经订阅过这个地址了") from exc
        return cursor.lastrowid

    def remove_subscription(self, subscription_id):
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM subscriptions WHERE id=?", (int(subscription_id),)
            )

    def update_subscription(self, subscription_id, **fields):
        allowed = {"name", "etag", "checked", "status", "added"}
        values = {k: v for k, v in fields.items() if k in allowed}
        if not values:
            return
        with self.connect() as connection:
            connection.execute(
                f"UPDATE subscriptions SET {', '.join(k + '=?' for k in values)} WHERE id=?",
                (*values.values(), int(subscription_id)),
            )

    # ---------- what a mirroring instance needs ----------

    def curation_catalog(self):
        with self.connect() as connection:
            return {
                "packs": [
                    dict(row) for row in connection.execute("SELECT * FROM packs")
                ],
                "pack_items": [
                    list(row)
                    for row in connection.execute(
                        "SELECT pack_id, image_id FROM pack_items"
                    )
                ],
                "dimensions": dict(
                    connection.execute("SELECT tag, dimension FROM tag_dimensions")
                ),
                "counters": [
                    list(row)
                    for row in connection.execute(
                        "SELECT tag, counter FROM counters ORDER BY rowid"
                    )
                ],
                "templates": [
                    list(row)
                    for row in connection.execute(
                        "SELECT image_id, box, style FROM templates"
                    )
                ],
            }

    @staticmethod
    def write_curation(connection, data):
        """Replace the curated tables with a main instance's copy."""
        for table in ("packs", "pack_items", "tag_dimensions", "counters", "templates"):
            connection.execute(f"DELETE FROM {table}")
        connection.executemany(
            "INSERT INTO packs(id, name, description, query, source, created) VALUES(?,?,?,?,?,?)",
            [
                (
                    p["id"],
                    p["name"],
                    p["description"],
                    p["query"],
                    p["source"],
                    p["created"],
                )
                for p in data.get("packs", [])
            ],
        )
        connection.executemany(
            "INSERT INTO pack_items(pack_id, image_id) VALUES(?,?)",
            data.get("pack_items", []),
        )
        connection.executemany(
            "INSERT INTO tag_dimensions(tag, dimension) VALUES(?,?)",
            data.get("dimensions", {}).items(),
        )
        connection.executemany(
            "INSERT INTO counters(tag, counter) VALUES(?,?)", data.get("counters", [])
        )
        connection.executemany(
            "INSERT INTO templates(image_id, box, style) VALUES(?,?,?)",
            data.get("templates", []),
        )

    # ---------- chat members, favorites, game and reports ----------

    def remember_member(self, scope, user, name="", umo=""):
        now = time.time()
        with self.insights_db() as connection:
            connection.execute(
                "INSERT INTO members(scope, user, name, at) VALUES(?,?,?,?) "
                "ON CONFLICT(scope, user) DO UPDATE SET "
                "name=COALESCE(NULLIF(excluded.name, ''), members.name), at=excluded.at",
                (scope, user, str(name)[:32], now),
            )
            if umo:
                connection.execute(
                    "INSERT OR REPLACE INTO chats(scope, umo, at) VALUES(?,?,?)",
                    (scope, umo, now),
                )

    def chats(self):
        with self.insights_db() as connection:
            return connection.execute("SELECT scope, umo FROM chats").fetchall()

    def favorite(self, user, ids):
        now = time.time()
        with self.insights_db() as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO favorites(user, image_id, at) VALUES(?,?,?)",
                [(user, int(i), now) for i in ids],
            )
        return len(ids)

    def unfavorite(self, user, ids):
        with self.insights_db() as connection:
            return sum(
                connection.execute(
                    "DELETE FROM favorites WHERE user=? AND image_id=?", (user, int(i))
                ).rowcount
                for i in ids
            )

    def favorite_ids(self, user):
        with self.insights_db() as connection:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT image_id FROM favorites WHERE user=? ORDER BY at DESC",
                    (user,),
                )
            ]

    def record_game_win(self, scope, user, image_id):
        with self.insights_db() as connection:
            connection.execute(
                "INSERT INTO game_log(at, scope, user, image_id) VALUES(?,?,?,?)",
                (time.time(), scope, user, int(image_id)),
            )

    def report_sent(self, scope, period):
        with self.insights_db() as connection:
            return bool(
                connection.execute(
                    "SELECT 1 FROM reports WHERE scope=? AND period=?", (scope, period)
                ).fetchone()
            )

    def mark_report_sent(self, scope, period):
        with self.insights_db() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO reports(scope, period, at) VALUES(?,?,?)",
                (scope, period, time.time()),
            )

    def chat_report(self, scope, since, until):
        """Everything a group did with pictures between two times."""
        window = (scope, since, until)
        with self.insights_db() as connection:
            sends = connection.execute(
                "SELECT image_id, user, query FROM send_log WHERE scope=? AND at>=? AND at<?",
                window,
            ).fetchall()
            searches = connection.execute(
                "SELECT query, results FROM search_log WHERE scope=? AND at>=? AND at<?",
                window,
            ).fetchall()
            wins = connection.execute(
                "SELECT user, COUNT(*) FROM game_log WHERE scope=? AND at>=? AND at<? GROUP BY user ORDER BY COUNT(*) DESC LIMIT 3",
                window,
            ).fetchall()
            names = dict(
                connection.execute(
                    "SELECT user, name FROM members WHERE scope=?", (scope,)
                )
            )

        def name(user):
            return names.get(user) or user.rpartition(":")[2][-6:] or "群友"

        def ranked(values, limit):
            counts = {}
            for value in values:
                if value:
                    counts[value] = counts.get(value, 0) + 1
            return sorted(counts.items(), key=lambda e: (-e[1], e[0]))[:limit]

        pictures = []
        for image_id, count in ranked([row[0] for row in sends], 12):
            try:
                pictures.append(dict(self.get(image_id), sends=count))
            except ValueError:
                continue
            if len(pictures) == 6:
                break
        collected = [
            item
            for item, _, _ in self._entries()
            if since <= item["created"] < until
            and (item["origin"] == scope or scope in item["scopes"])
        ]
        misses = [
            (query, count)
            for query, count in ranked(
                [q for q, results in searches if not results], 10
            )
            if not self.search(query)
        ][:5]
        return {
            "sends": len(sends),
            "searches": len(searches),
            "collected": len(collected),
            "pictures": pictures,
            "senders": [(name(u), n) for u, n in ranked([r[1] for r in sends], 3)],
            "collectors": [
                (name(u), n) for u, n in ranked([i["owner"] for i in collected], 3)
            ],
            "words": ranked([row[2] for row in sends], 5),
            "misses": misses,
            "winners": [(name(u), n) for u, n in wins],
        }


# Imported last: library.py builds Library on CurationMixin, so either module
# can be imported first.
from . import library as catalog  # noqa: E402
