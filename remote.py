"""Use the MemeHarbor library of another AstrBot instance through its OpenAPI.

The main instance's catalog (tags, aliases, hashes) is mirrored into a local
Library, so chat lookups never wait on the network. Originals are downloaded
the first time they are sent or previewed and checked against their SHA-256
digest. Changes are made on the main instance, then the mirror is refreshed.
Send history stays in the mirror: repeats and feedback concern only this
instance's own chats.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .library import HASH_VERSION, Library

PLUGIN = "astrbot_plugin_memeharbor"


class RemoteError(ValueError):
    """A remote library problem, shown in chat like other ValueErrors."""


def error_message(data):
    """The message of an AstrBot error envelope, or "" for any other body."""
    try:
        payload = json.loads(data)
    except ValueError:
        return ""
    if not isinstance(payload, dict) or payload.get("status") != "error":
        return ""
    message = str(payload.get("message") or "")
    if message == "未找到该路由":
        return "对方实例没有开放远程图库，请把对方的表情港湾升级到 2.2.0 或更新版本"
    return message or "远程图库返回了错误"


class RemoteLibrary(Library):
    def __init__(self, root, max_bytes, url, api_key):
        super().__init__(root, max_bytes)
        self.base = f"{url.rstrip('/')}/api/v1/plugins/extensions/{PLUGIN}/"
        self.api_key = api_key
        self.signature = ""
        self._sync_lock = threading.Lock()
        # The main instance is reached directly; the proxy AstrBot may set for
        # model providers usually cannot reach a LAN address.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def fetch(self, path, body=None, timeout=30):
        """Response bytes from the main instance; failures become RemoteError."""
        try:
            request = urllib.request.Request(
                self.base + path,
                data=None if body is None else json.dumps(body).encode(),
                headers={"X-API-Key": self.api_key, "Content-Type": "application/json"},
            )
        except ValueError as exc:
            raise RemoteError(
                "远程图库地址无效，请填写完整地址，例如 http://192.168.1.5:6185"
            ) from exc
        try:
            with self._opener.open(request, timeout=timeout) as response:
                data = response.read()
                kind = response.headers.get_content_type()
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise RemoteError("远程图库的 API Key 无效或已过期") from exc
            if exc.code == 403:
                raise RemoteError("远程图库的 API Key 需要勾选「plugin」权限") from exc
            raise RemoteError(
                error_message(exc.read()) or f"远程图库返回了错误（HTTP {exc.code}）"
            ) from exc
        except OSError as exc:
            # URLError and timeouts are OSErrors too.
            raise RemoteError("暂时连不上远程图库，请稍后再试") from exc
        message = error_message(data) if kind == "application/json" else ""
        if message:
            raise RemoteError(message)
        return data

    def call(self, method, *args):
        """Run one Library method on the main instance."""
        body = {"method": method, "args": list(args)}
        return json.loads(self.fetch("remote/call", body))["result"]

    def change(self, method, *args):
        result = self.call(method, *args)
        try:
            self.sync()
        except RemoteError:
            # The change is already saved there; the regular sync catches up.
            pass
        return result

    def sync(self):
        """Refresh the mirror from the main instance; False when nothing changed."""
        with self._sync_lock:
            query = urllib.parse.urlencode({"known": self.signature})
            catalog = json.loads(self.fetch("remote/catalog?" + query, timeout=60))
            if catalog.get("unchanged"):
                return False
            if catalog.get("hash_version") != HASH_VERSION:
                raise RemoteError("两边的表情港湾版本不一致，请升级到同一版本")
            self.replace(catalog["images"], catalog["aliases"], catalog)
            self.signature = catalog["signature"]
            return True

    def replace(self, images, aliases, curated):
        rows = [
            (
                item["id"],
                item["filename"],
                item["digest"],
                json.dumps(item["tags"], ensure_ascii=False),
                item["created"],
                item["owner"],
                item["origin"],
                item["caption"],
                item["ocr"],
                item["deleted"],
                item["sent"],
                item["phash"],
                json.dumps(item["scopes"], ensure_ascii=False),
                item["width"],
                item["height"],
                item["frames"],
                item["review"],
                item.get("ai_checked", 0),
                json.dumps(item.get("ai_tags", []), ensure_ascii=False),
                item.get("shared", 0),
            )
            for item in images
        ]
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM images")
            connection.executemany(
                "INSERT INTO images(id,filename,digest,tags,created,owner,origin,caption,ocr,deleted,sent,phash,phash_checked,scopes,width,height,frames,review,ai_checked,ai_tags,shared) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?)",
                rows,
            )
            connection.execute("DELETE FROM aliases")
            connection.executemany(
                "INSERT INTO aliases(alias, tag) VALUES(?,?)", aliases.items()
            )
            self.write_curation(connection, curated)
        self.invalidate()
        # Drop downloaded originals the main instance no longer has. Names
        # starting with "." are downloads still in progress.
        keep = {item["filename"] for item in images}
        for path in self.resources.iterdir():
            if (
                path.is_file()
                and not path.name.startswith(".")
                and path.name not in keep
            ):
                path.unlink(missing_ok=True)

    def path(self, item):
        """The local original, downloaded from the main instance on first use."""
        try:
            return super().path(item)
        except ValueError:
            target = (self.resources / item["filename"]).resolve()
            if target.parent != self.resources.resolve():
                raise
        data = self.fetch(f"file/{int(item['id'])}", timeout=60)
        if hashlib.sha256(data).hexdigest() != item["digest"]:
            raise RemoteError("远程图库刚有改动，原图和目录对不上，请稍后再试")
        temporary = self.resources / f".{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_bytes(data)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    # ---------- changes run on the main instance ----------

    def add(
        self, data, tags, owner="", origin="", restore_duplicate=True, review=False
    ):
        item, duplicate = self.change(
            "add",
            base64.b64encode(data).decode(),
            tags,
            owner,
            origin,
            restore_duplicate,
            review,
        )
        return item, duplicate

    def update_tags(self, ids, action, labels):
        return self.change("update_tags", ids, action, labels)

    def rename_tag(self, old, new):
        return self.change("rename_tag", old, new)

    def recycle(self, ids, restore=False):
        return self.change("recycle", ids, restore)

    def annotate(self, image_id, caption, ocr):
        return self.change("annotate", image_id, caption, ocr)

    def save_ai(self, image_id, caption, ocr, tags):
        return self.change("save_ai", image_id, caption, ocr, tags)

    def flag_review(self, ids):
        return self.change("flag_review", ids)

    def block(self, ids, reason=""):
        return self.change("block", ids, reason)

    def set_shared(self, ids, shared=True):
        return self.change("set_shared", ids, shared)

    def undo(self, operation_id):
        return self.change("undo", operation_id)

    def mark_sent(self, image_id):
        try:
            self.call("mark_sent", image_id)
        except RemoteError:
            # Only the send counter is lost; the picture was already delivered.
            pass

    # ---------- the undo log lives on the main instance ----------

    def snapshot(self, ids):
        return self.call("snapshot", ids)

    def tagged_ids(self, tags):
        return self.call("tagged_ids", tags)

    def log_operation(self, actor, action, summary, before, after):
        return self.call("log_operation", actor, action, summary, before, after)

    def operations(self, limit=20):
        return self.call("operations", limit)
