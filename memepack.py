"""MemePack: a shareable theme pack of pictures with their tags.

A .memepack.zip holds manifest.json and an images/ folder. The manifest names
the pack and lists each picture's tags, description, recognized text and
caption template, plus the aliases, tag dimensions and counter pairs between
those tags. Who collected what and chat history never leave the library.
Packs can be exported from the web page, imported by upload, or subscribed to
by URL so a published pack keeps updating.
"""

from __future__ import annotations

import json
import time
import uuid
import zipfile

import aiohttp

from .library import INBOX_TAGS, BlockedError, tags_from

FORMAT = "memepack"
MAX_PACK_BYTES = 100 * 1048576
MAX_PACK_IMAGES = 2000


def is_memepack(manifest):
    return isinstance(manifest, dict) and manifest.get("format") == FORMAT


def is_pack_archive(path):
    """True for a .memepack.zip; plain picture ZIPs and backups return False."""
    try:
        with zipfile.ZipFile(path) as archive:
            read_manifest(archive)
        return True
    except (KeyError, ValueError, zipfile.BadZipFile):
        return False


def export_pack(library, pack_id, author=""):
    """Write a pack's active pictures into a .memepack.zip; returns its path."""
    pack = library.pack(int(pack_id))
    members = library.pack_members([pack["name"]]).get(pack["name"].casefold(), set())
    items = [item for item in library.search() if item["id"] in members]
    if not items:
        raise ValueError("这个图包里还没有图片")
    tags = {tag for item in items for tag in item["tags"] if tag not in INBOX_TAGS}
    templates = library.templates()
    entries = []
    for item in items:
        path = library.path(item)
        entries.append(
            {
                "file": f"images/{item['digest']}{path.suffix}",
                "tags": [tag for tag in item["tags"] if tag not in INBOX_TAGS],
                "caption": item["caption"],
                "ocr": item["ocr"],
                "template": templates.get(item["id"]),
            }
        )
    manifest = {
        "format": FORMAT,
        "version": 1,
        "name": pack["name"],
        "description": pack["description"],
        "author": author,
        "created": time.time(),
        "images": entries,
        "aliases": {a: t for a, t in library.aliases().items() if t in tags},
        "dimensions": {t: d for t, d in library.dimensions().items() if t in tags},
        "counters": [
            [tag, counter]
            for tag, answers in library.counters().items()
            for counter in answers
            if tag in tags and counter in tags
        ],
    }
    target = library.cache / f"memepack-{uuid.uuid4().hex}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for item, entry in zip(items, entries):
            archive.write(library.path(item), entry["file"])
    return target


def read_manifest(archive):
    info = archive.getinfo("manifest.json")
    if info.file_size > 5 * 1048576:
        raise ValueError("图包索引过大")
    manifest = json.loads(archive.read(info))
    if not is_memepack(manifest) or not isinstance(manifest.get("images"), list):
        raise ValueError("这不是表情港湾图包（.memepack.zip）")
    if len(manifest["images"]) > MAX_PACK_IMAGES:
        raise ValueError(f"一个图包最多 {MAX_PACK_IMAGES} 张图")
    return manifest


def import_pack(library, path, owner="pack", review=False, source=""):
    """Add a pack's pictures, tags and tag relations; returns a report.

    review=True puts new pictures into 待审核 instead of making them searchable
    at once. Pictures already in the library only gain the pack's tags.
    """
    report = dict(imported=0, added=0, duplicates=0, skipped=0, failed=0, errors=[])
    ids = []
    with zipfile.ZipFile(path) as archive:
        manifest = read_manifest(archive)
        name = str(manifest.get("name") or "未命名图包")
        for entry in manifest["images"]:
            try:
                info = archive.getinfo(str(entry["file"]))
                data = library.read_archive_image(archive, info)
                tags = tags_from(entry.get("tags") or [])
                item, duplicate = library.add(
                    data, tags or ["待整理"], owner, "pack:" + name, False, review
                )
            except BlockedError:
                report["skipped"] += 1
                continue
            except (
                KeyError,
                TypeError,
                ValueError,
                OSError,
                zipfile.BadZipFile,
            ) as exc:
                report["failed"] += 1
                if len(report["errors"]) < 5:
                    report["errors"].append(str(exc))
                continue
            report["imported"] += 1
            report["duplicates" if duplicate else "added"] += 1
            ids.append(item["id"])
            if not duplicate and (entry.get("caption") or entry.get("ocr")):
                library.annotate(
                    item["id"], str(entry.get("caption", "")), str(entry.get("ocr", ""))
                )
            template = entry.get("template")
            if isinstance(template, dict) and item["id"] not in library.templates():
                try:
                    library.set_template(
                        item["id"], template.get("box"), template.get("style", "white")
                    )
                except ValueError:
                    pass
    relate(library, manifest)
    pack = next(
        (p for p in library.packs() if p["name"].casefold() == name.casefold()), None
    )
    if pack is None:
        pack = library.save_pack(
            name, str(manifest.get("description") or ""), "", source=source or "import"
        )
    library.pack_add(pack["id"], ids)
    report["pack"] = pack["name"]
    return report


def relate(library, manifest):
    """Bring over aliases, dimensions and counter pairs without overriding local ones."""
    aliases = manifest.get("aliases") or {}
    existing_aliases = library.aliases()
    for alias, tag in aliases.items() if isinstance(aliases, dict) else ():
        if str(alias).casefold() not in existing_aliases:
            try:
                library.set_alias(alias, tag)
            except ValueError:
                pass
    known = library.dimensions()
    dimensions = manifest.get("dimensions") or {}
    for tag, dimension in dimensions.items() if isinstance(dimensions, dict) else ():
        if tag not in known:
            try:
                library.set_dimension([str(tag)], str(dimension))
            except ValueError:
                pass
    table = library.counters()
    for pair in manifest.get("counters") or []:
        if isinstance(pair, list) and len(pair) == 2:
            tag, counter = (str(v) for v in pair)
            if counter not in table.get(tag, []):
                try:
                    library.set_counters(tag, table.get(tag, []) + [counter])
                    table = library.counters()
                except ValueError:
                    pass


async def download(url, target, etag="", limit=MAX_PACK_BYTES, timeout=180):
    """Fetch a published pack into target.

    Returns the server's ETag ("" when it sends none), or None when the server
    answers that the pack has not changed since etag.
    """
    headers = {"If-None-Match": etag} if etag else {}
    async with aiohttp.ClientSession(
        trust_env=True, timeout=aiohttp.ClientTimeout(total=timeout)
    ) as session:
        async with session.get(url, headers=headers) as response:
            if response.status == 304:
                return None
            response.raise_for_status()
            if response.content_length and response.content_length > limit:
                raise ValueError("图包超过 100 MB")
            size = 0
            with open(target, "wb") as stream:
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("图包超过 100 MB")
                    stream.write(chunk)
            return response.headers.get("ETag", "")
