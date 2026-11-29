"""Download manager: parallel, segmented, resumable transfers within each provider's limits.

- Files that support HTTP range requests are split into segments fetched over several connections
  and written in place; progress is checkpointed so an interrupted download resumes.
- Each provider has a concurrency cap (CDSE free tier: 4 parallel products), enforced per user.
- Manifests (aria2 / wget / Python) let users run the same transfer elsewhere (HPC, a laptop).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

import requests

from .auth import AuthManager

log = logging.getLogger(__name__)

PROVIDER_LIMITS = {"cdse": 4, "earthdata": 6, "planetary": 8, "eumetsat": 4, "bhoonidhi": 2, "usgs": 4, None: 4}
SEGMENT_MIN = 16 * 1024 * 1024  # files smaller than this are fetched in one stream
CHUNK = 1024 * 1024


@dataclass
class DownloadItem:
    href: str
    provider: Optional[str] = None
    granule_id: Optional[str] = None
    filename: Optional[str] = None
    checksum: Optional[str] = None  # "md5:..." or "sha256:..."
    bytes_total: Optional[int] = None
    bytes_done: int = 0
    status: str = "queued"  # queued, running, done, failed, cancelled
    error: Optional[str] = None
    path: Optional[str] = None
    speed_bps: float = 0.0


@dataclass
class Job:
    id: str
    user: str
    items: list[DownloadItem]
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    out_dir: str = ""

    def summary(self) -> dict:
        tot = sum(i.bytes_total or 0 for i in self.items)
        done = sum(i.bytes_done for i in self.items)
        return {"id": self.id, "status": self.status, "created_at": self.created_at, "finished_at": self.finished_at,
                "files": len(self.items), "files_done": sum(i.status == "done" for i in self.items),
                "files_failed": sum(i.status == "failed" for i in self.items), "bytes_total": tot or None,
                "bytes_done": done, "speed_bps": sum(i.speed_bps for i in self.items if i.status == "running"),
                "out_dir": self.out_dir, "items": [asdict(i) for i in self.items]}


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w.\-]+", "_", name).strip("._") or "download"
    return name[:180]


def filename_for(item: DownloadItem) -> str:
    if item.filename:
        return safe_name(item.filename)
    tail = item.href.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if tail in ("$value", "") and item.granule_id:
        tail = item.granule_id + ".zip"
    return safe_name(tail)


class Downloader:
    """Single-file transfer with range-segmented parallelism and resume."""

    def __init__(self, http: Optional[requests.Session] = None, connections: int = 4):
        self.http = http or requests.Session()
        self.connections = max(1, connections)

    def probe(self, url: str, headers: dict) -> tuple[str, Optional[int], bool]:
        """Follow redirects with a 1-byte range request: final URL, total size, ranges supported."""
        r = self.http.get(url, headers={**headers, "Range": "bytes=0-0"}, stream=True, allow_redirects=True, timeout=60)
        try:
            if r.status_code == 206:
                m = re.search(r"/(\d+)$", r.headers.get("Content-Range", ""))
                return r.url, int(m.group(1)) if m else None, True
            if r.status_code == 200:
                size = r.headers.get("Content-Length")
                return r.url, int(size) if size else None, False
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200] if not r.raw.closed else ''}")
        finally:
            r.close()

    def fetch(self, url: str, dest: Path, headers: dict, progress: Callable[[int], None],
              cancelled: Callable[[], bool], expected_size: Optional[int] = None) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        state_file = dest.with_suffix(dest.suffix + ".state.json")
        final_url, size, ranges = self.probe(url, headers)
        # a presigned redirect target (S3, Azure SAS) must not receive our Authorization header
        hdr = headers if final_url.split("/")[2] == url.split("/")[2] else {}
        size = size or expected_size
        if ranges and size and size >= SEGMENT_MIN and self.connections > 1:
            self._segmented(final_url, part, state_file, size, hdr, progress, cancelled)
        else:
            self._single(final_url, part, hdr, ranges, progress, cancelled)
        if cancelled():
            raise InterruptedError("cancelled")
        os.replace(part, dest)
        state_file.unlink(missing_ok=True)
        return dest

    def _single(self, url, part: Path, hdr, ranges, progress, cancelled):
        have = part.stat().st_size if part.exists() and ranges else 0
        h = {**hdr, **({"Range": f"bytes={have}-"} if have else {})}
        with self.http.get(url, headers=h, stream=True, timeout=120) as r:
            if r.status_code not in (200, 206):
                raise RuntimeError(f"HTTP {r.status_code}")
            if r.status_code == 200:
                have = 0
            progress(have)
            with open(part, "ab" if have else "wb") as fh:
                for chunk in r.iter_content(CHUNK):
                    if cancelled():
                        return
                    fh.write(chunk)
                    progress(len(chunk))

    def _segmented(self, url, part: Path, state_file: Path, size: int, hdr, progress, cancelled):
        n = min(self.connections, max(1, size // SEGMENT_MIN))
        bounds = [(i * size // n, (i + 1) * size // n - 1) for i in range(n)]
        state = {"size": size, "done": [0] * n}
        if state_file.exists() and part.exists():
            old = json.loads(state_file.read_text())
            if old.get("size") == size and len(old.get("done", [])) == n:
                state = old
        if not part.exists() or part.stat().st_size != size:
            with open(part, "wb") as fh:
                fh.truncate(size)
            state = {"size": size, "done": [0] * n}
        progress(sum(state["done"]))
        lock = threading.Lock()
        fd = os.open(part, os.O_RDWR)

        def seg(i):
            lo, hi = bounds[i]
            start = lo + state["done"][i]
            if start > hi:
                return
            with self.http.get(url, headers={**hdr, "Range": f"bytes={start}-{hi}"}, stream=True, timeout=120) as r:
                if r.status_code != 206:
                    raise RuntimeError(f"segment {i}: HTTP {r.status_code}")
                pos = start
                for chunk in r.iter_content(CHUNK):
                    if cancelled():
                        return
                    os.pwrite(fd, chunk, pos)
                    pos += len(chunk)
                    with lock:
                        state["done"][i] = pos - lo
                        progress(len(chunk))
                        state_file.write_text(json.dumps(state))

        try:
            with ThreadPoolExecutor(max_workers=n) as pool:
                for f in [pool.submit(seg, i) for i in range(n)]:
                    f.result()
        finally:
            os.close(fd)


def verify_checksum(path: Path, checksum: Optional[str]) -> bool:
    if not checksum or ":" not in checksum:
        return True
    algo, want = checksum.split(":", 1)
    if algo.lower() not in ("md5", "sha256", "sha1"):
        return True
    h = hashlib.new(algo.lower())
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest().lower() == want.lower()


class DownloadManager:
    def __init__(self, data_dir: Path, auth: AuthManager, out_dir: Optional[Path] = None,
                 connections_per_file: int = 4, max_files: int = 8, downloader: Optional[Downloader] = None):
        self.data_dir = Path(data_dir)
        self.out_dir = Path(out_dir or os.getenv("SATPLAT_DOWNLOAD_DIR", self.data_dir / "downloads"))
        self.auth = auth
        self.downloader = downloader or Downloader(connections=connections_per_file)
        self.pool = ThreadPoolExecutor(max_workers=max_files)
        self.jobs: dict[str, Job] = {}
        self._cancel: set[str] = set()
        self._sems: dict[tuple[str, Optional[str]], threading.Semaphore] = {}
        self._lock = threading.Lock()
        self._jobs_file = self.data_dir / "download_jobs.json"
        self._load()

    def _load(self):
        if self._jobs_file.exists():
            for j in json.loads(self._jobs_file.read_text()):
                items = [DownloadItem(**{**i, "status": "queued" if i["status"] == "running" else i["status"], "speed_bps": 0})
                         for i in j.pop("items")]
                job = Job(items=items, **{k: v for k, v in j.items() if k in Job.__dataclass_fields__})
                if job.status == "running":
                    job.status = "interrupted"  # restart with resume()
                self.jobs[job.id] = job

    def _persist(self):
        with self._lock:
            data = [{**asdict(j), "items": [asdict(i) for i in j.items]} for j in list(self.jobs.values())[-200:]]
        tmp = self._jobs_file.with_suffix(".tmp")
        self._jobs_file.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self._jobs_file)

    def _sem(self, user, provider):
        key = (user, provider)
        with self._lock:
            if key not in self._sems:
                self._sems[key] = threading.Semaphore(PROVIDER_LIMITS.get(provider, 4))
            return self._sems[key]

    def create(self, items: list[dict], user: str = "local", subdir: Optional[str] = None) -> Job:
        jid = uuid.uuid4().hex[:12]
        dl = []
        for raw in items:
            it = DownloadItem(**{k: v for k, v in raw.items() if k in DownloadItem.__dataclass_fields__})
            it.provider = it.provider or self.auth.provider_for_url(it.href)
            dl.append(it)
        seen: dict[str, int] = {}
        for it in dl:  # two products with the same file name must not overwrite each other
            name = filename_for(it)
            if name in seen:
                seen[name] += 1
                stem, dot, ext = name.rpartition(".")
                it.filename = f"{stem}_{seen[name]}.{ext}" if dot else f"{name}_{seen[name]}"
            else:
                seen[name] = 0
        out = self.out_dir / safe_name(subdir or time.strftime("%Y%m%d_%H%M%S") + "_" + jid)
        job = Job(id=jid, user=user, items=dl, out_dir=str(out))
        self.jobs[jid] = job
        self._start(job)
        return job

    def resume(self, jid: str) -> Job:
        job = self.jobs[jid]
        self._cancel.discard(jid)
        for it in job.items:
            if it.status in ("failed", "cancelled", "queued"):
                it.status, it.error = "queued", None
        self._start(job)
        return job

    def cancel(self, jid: str) -> None:
        self._cancel.add(jid)

    def _start(self, job: Job):
        job.status = "running"
        self._persist()
        futures = [self.pool.submit(self._run_item, job, it) for it in job.items if it.status == "queued"]

        def finish():
            for f in futures:
                f.exception()
            states = {i.status for i in job.items}
            job.status = "cancelled" if job.id in self._cancel else ("failed" if "failed" in states and "done" not in states
                                                                    else "partial" if "failed" in states else "done")
            job.finished_at = time.time()
            self._persist()

        threading.Thread(target=finish, daemon=True).start()

    def _run_item(self, job: Job, it: DownloadItem):
        cancelled = lambda: job.id in self._cancel  # noqa: E731
        with self._sem(job.user, it.provider):
            if cancelled():
                it.status = "cancelled"
                return
            it.status = "running"
            t0, last = time.time(), [time.time(), 0]

            def progress(n):
                it.bytes_done += n
                now = time.time()
                if now - last[0] > 1:
                    it.speed_bps = (it.bytes_done - last[1]) / (now - last[0])
                    last[0], last[1] = now, it.bytes_done

            try:
                href = self.auth.sign_planetary(it.href) if it.provider == "planetary" else it.href
                headers = self.auth.headers(it.provider, job.user)
                dest = Path(job.out_dir) / filename_for(it)
                if dest.exists() and (not it.bytes_total or dest.stat().st_size == it.bytes_total):
                    it.bytes_done = it.bytes_total = dest.stat().st_size  # already fetched (cache)
                else:
                    it.bytes_done = 0
                    self.downloader.fetch(href, dest, headers, progress, cancelled, it.bytes_total)
                    it.bytes_total = it.bytes_done = dest.stat().st_size
                if not verify_checksum(dest, it.checksum):
                    raise RuntimeError("checksum mismatch")
                it.path, it.status = str(dest), "done"
            except InterruptedError:
                it.status = "cancelled"
            except Exception as exc:
                it.status, it.error = "failed", f"{type(exc).__name__}: {str(exc)[:300]}"
            finally:
                it.speed_bps = 0
                log.info("download %s %s in %.1fs", it.status, it.href, time.time() - t0)


# ---------------------------------------------------------------- manifests
def manifest(items: list[dict], fmt: str, out_dir: str = "downloads") -> str:
    """Export a download list. Credentials are never embedded: each format reads them from the
    environment (EARTHDATA_TOKEN, CDSE_TOKEN) or ~/.netrc."""
    prov = AuthManager.provider_for_url
    if fmt == "aria2":
        lines = ["# aria2c -i this_file -x 8 -s 8 -j 4 -c --header=\"Authorization: Bearer $TOKEN\"",
                 "# Use one manifest per provider when providers need different tokens."]
        for it in items:
            name = filename_for(DownloadItem(href=it["href"], granule_id=it.get("granule_id"), filename=it.get("filename")))
            lines += [it["href"], f"  dir={out_dir}", f"  out={name}"]
            if it.get("checksum") and ":" in it["checksum"]:
                algo, val = it["checksum"].split(":", 1)
                lines.append(f"  checksum={algo.lower().replace('sha256', 'sha-256')}={val}")
        return "\n".join(lines) + "\n"
    if fmt == "wget":
        lines = ["#!/usr/bin/env bash", "# Requires EARTHDATA_TOKEN / CDSE_TOKEN for protected files.", "set -euo pipefail",
                 f"mkdir -p {shlex.quote(out_dir)}"]
        for it in items:
            p = it.get("provider") or prov(it["href"])
            var = {"earthdata": "EARTHDATA_TOKEN", "cdse": "CDSE_TOKEN"}.get(p)
            hdr = f' --header="Authorization: Bearer ${{{var}}}"' if var else ""
            name = filename_for(DownloadItem(href=it["href"], granule_id=it.get("granule_id"), filename=it.get("filename")))
            lines.append(f"wget -c{hdr} -O {shlex.quote(out_dir + '/' + name)} {shlex.quote(it['href'])}")
        return "\n".join(lines) + "\n"
    if fmt == "python":
        urls = json.dumps([it["href"] for it in items], indent=2)
        return f'''"""Parallel download script generated by EO Satellite Planner.
Set EARTHDATA_TOKEN and/or CDSE_TOKEN in the environment for protected files."""
import os, concurrent.futures as cf, requests
URLS = {urls}
OUT = {out_dir!r}
TOKENS = {{"earthdata": os.getenv("EARTHDATA_TOKEN"), "dataspace.copernicus.eu": os.getenv("CDSE_TOKEN")}}

def headers(url):
    if "dataspace.copernicus.eu" in url and TOKENS["dataspace.copernicus.eu"]:
        return {{"Authorization": "Bearer " + TOKENS["dataspace.copernicus.eu"]}}
    if any(h in url for h in ("earthdata", "asf.alaska.edu", "nsidc", "podaac", "lpdaac")) and TOKENS["earthdata"]:
        return {{"Authorization": "Bearer " + TOKENS["earthdata"]}}
    return {{}}

def get(url):
    name = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    dest = os.path.join(OUT, name)
    have = os.path.getsize(dest) if os.path.exists(dest) else 0
    h = {{**headers(url), **({{"Range": f"bytes={{have}}-"}} if have else {{}})}}
    with requests.get(url, headers=h, stream=True, timeout=120) as r:
        if r.status_code == 416:
            return dest
        r.raise_for_status()
        with open(dest, "ab" if r.status_code == 206 else "wb") as fh:
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
    return dest

os.makedirs(OUT, exist_ok=True)
with cf.ThreadPoolExecutor(4) as pool:
    for path in pool.map(get, URLS):
        print("done", path)
'''
    raise ValueError("format must be aria2, wget or python")
