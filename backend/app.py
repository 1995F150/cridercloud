"""Private single-owner cloud. All writes stay on the local filesystem."""
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

ASSETS = Path(__file__).resolve().parent.parent / "frontend"
ID = re.compile(r"[a-f0-9]{32}")
CHUNK = 1024 * 1024
OVERHEAD = 64 * 1024
MAX_ACTIVE = 4

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def error(status, detail):
    raise HTTPException(status, detail)

def filename(value):
    if not value or value in (".", "..") or len(value.encode()) > 255 or re.search(r"[/\\\x00-\x1f\x7f]", value):
        error(400, "Invalid file or folder name")
    return value

def identifier(value):
    if not ID.fullmatch(value):
        error(404, "File or folder not found")
    return value

class Named(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str

class Folder(Named):
    parent: str | None = None

def create_app(root, password, quota=10_000_000_000, limit=1_000_000_000, reserve=12_000_000_000):
    if len(password) < 20 or not 0 < limit <= quota or reserve < 0:
        raise RuntimeError("Invalid CriderCloud settings")
    root = Path(root).resolve()
    blobs = root / "objects"
    blobs.mkdir(mode=0o700, parents=True, exist_ok=True)
    security = HTTPBasic()

    def authorize(credentials: HTTPBasicCredentials = Depends(security)):
        valid_user = secrets.compare_digest(credentials.username.encode(), b"owner")
        valid_password = secrets.compare_digest(credentials.password.encode(), password.encode())
        if not (valid_user and valid_password):
            error(401, "Unauthorized")
    def browser_write(request: Request):
        if request.headers.get("X-CriderCloud") != "upload":
            error(403, "Missing write header")

    @contextmanager
    def database(write=False):
        with closing(sqlite3.connect(root / "metadata.sqlite3", timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def sync_objects():
        fd = os.open(blobs, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @asynccontextmanager
    async def lifespan(_):
        with (root / "writer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with database() as db:
                db.execute("PRAGMA journal_mode=WAL")
            with database(True) as db:
                db.execute("CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL)")
                columns = {row[1] for row in db.execute("PRAGMA table_info(files)")}
                for key, definition in {
                    "parent":"TEXT", "kind":"TEXT NOT NULL DEFAULT 'file'",
                    "modified":"TEXT", "deleted":"TEXT", "trash_root":"TEXT",
                }.items():
                    if key not in columns:
                        db.execute(f"ALTER TABLE files ADD COLUMN {key} {definition}")
                db.execute("UPDATE files SET modified=? WHERE modified IS NULL",(now(),))
                db.execute("CREATE INDEX IF NOT EXISTS files_parent ON files(parent,deleted,name)")
                db.execute("CREATE INDEX IF NOT EXISTS files_trash ON files(trash_root)")
                db.execute("CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, bytes INTEGER, disk_bytes INTEGER)")
                for row in db.execute("SELECT id FROM reservations"):
                    token = row["id"]
                    if ID.fullmatch(token):
                        (blobs / (token+".part")).unlink(missing_ok=True)
                        if not db.execute("SELECT 1 FROM files WHERE id=?",(token,)).fetchone():
                            (blobs / token).unlink(missing_ok=True)
                db.execute("DELETE FROM reservations")
                for part in blobs.glob("*.purge"):
                    token = part.stem
                    if not ID.fullmatch(token):
                        continue
                    if db.execute("SELECT 1 FROM files WHERE id=?",(token,)).fetchone():
                        part.replace(blobs / token)
                    else:
                        part.unlink()
                sync_objects()
            yield

    app = FastAPI(dependencies=[Depends(authorize)], lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request, call_next):
        if request.method == "PATCH" or (request.method == "POST" and request.url.path == "/api/folders"):
            payload=bytearray()
            async for chunk in request.stream():
                if len(payload)+len(chunk)>4096:
                    return JSONResponse({"detail":"Metadata request too large"},status_code=413)
                payload.extend(chunk)
            request._body=bytes(payload)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if response.status_code == 401:
            response.headers["WWW-Authenticate"] = 'Basic realm="CriderCloud"'
        return response

    def parent_ok(db, parent):
        if parent is not None and not db.execute(
            "SELECT 1 FROM files WHERE id=? AND kind='folder' AND deleted IS NULL",(identifier(parent),)
        ).fetchone():
            error(404, "Folder not found")

    def active(db, ident):
        row = db.execute("SELECT * FROM files WHERE id=? AND deleted IS NULL",(identifier(ident),)).fetchone()
        if not row:
            error(404, "File or folder not found")
        return row

    def stats(db):
        used,trash = db.execute("SELECT coalesce(sum(size),0),coalesce(sum(size) FILTER(WHERE deleted IS NOT NULL),0) FROM files").fetchone()
        reserved = db.execute("SELECT coalesce(sum(bytes),0) FROM reservations").fetchone()[0]
        return {"used":used,"trash":trash,"reserved":reserved,"remaining":max(0,quota-used-reserved),"total":quota,"max_file":limit}

    @app.get("/")
    def home():
        return FileResponse(ASSETS/"index.html", media_type="text/html")

    @app.get("/assets/app.js")
    def script():
        return FileResponse(ASSETS/"app.js",media_type="text/javascript")

    @app.get("/assets/style.css")
    def stylesheet():
        return FileResponse(ASSETS/"style.css",media_type="text/css")

    @app.get("/api/storage")
    def storage():
        with database() as db:
            return stats(db)

    @app.get("/api/files")
    def listing(parent: str | None = None, q: str = "", trash: bool = False):
        if len(q)>255:
            error(400,"Search too long")
        with database() as db:
            if trash:
                clause,args="deleted IS NOT NULL AND id=trash_root",()
            elif q:
                clause,args="deleted IS NULL AND instr(lower(name), lower(?))>0",(q,)
            else:
                parent_ok(db,parent)
                clause,args="parent IS ? AND deleted IS NULL",(parent,)
            return [dict(row) for row in db.execute(
                f"SELECT * FROM files WHERE {clause} ORDER BY kind DESC,name COLLATE NOCASE,id",args)]

    @app.post("/api/folders",status_code=201,dependencies=[Depends(browser_write)])
    def mkdir(folder: Folder):
        name = filename(folder.name)
        ident = uuid.uuid4().hex
        with database(True) as db:
            parent_ok(db,folder.parent)
            db.execute("INSERT INTO files(id,name,size,parent,kind,modified) VALUES(?,?,0,?,'folder',?)",
                       (ident,name,folder.parent,now()))
        return {"id":ident,"name":name,"kind":"folder","size":0}

    @app.post("/api/files",status_code=201,dependencies=[Depends(browser_write)])
    async def upload(request: Request, parent: str | None = None, name: str | None = None):
        multipart = request.headers.get("content-type","").split(";")[0].lower()=="multipart/form-data"
        raw_length = request.headers.get("content-length","")
        if not re.fullmatch(r"[0-9]{1,12}",raw_length):
            error(411,"Content-Length is required")
        length = int(raw_length)
        if length > limit + (OVERHEAD if multipart else 0):
            error(413,"File too large")
        if not multipart:
            name=filename(name if name is not None else "")
        charge = min(length,limit) if multipart else length
        disk_charge = length + charge if multipart else length
        ident=uuid.uuid4().hex
        temporary=blobs/(ident+".part")
        target=blobs/ident
        with database(True) as db:
            parent_ok(db,parent)
            active_uploads,reserved_disk=db.execute("SELECT count(*),coalesce(sum(disk_bytes),0) FROM reservations").fetchone()
            if active_uploads>=MAX_ACTIVE:
                error(429,"Too many concurrent uploads")
            if charge > stats(db)["remaining"]:
                error(413,"Storage quota exceeded")
            if shutil.disk_usage(root).free - reserved_disk - disk_charge < reserve:
                error(507,"Server free-space reserve would be crossed")
            db.execute("INSERT INTO reservations VALUES(?,?,?)",(ident,charge,disk_charge))
        try:
            size=0
            with temporary.open("xb") as output:
                async def consume(chunks):
                    nonlocal size
                    async for chunk in chunks:
                        size+=len(chunk)
                        if size>limit or size>charge:
                            error(413,"File too large")
                        output.write(chunk)
                if multipart:
                    async def bounded_body():
                        received=0
                        async for chunk in request.stream():
                            received+=len(chunk)
                            if received>length:
                                raise MultiPartException("Upload length mismatch")
                            yield chunk
                        if received!=length:
                            raise MultiPartException("Upload length mismatch")
                    try:
                        form=await MultiPartParser(request.headers,bounded_body(),max_files=1,
                                                   max_fields=0,max_part_size=OVERHEAD).parse()
                    except MultiPartException:
                        error(400,"Invalid multipart upload")
                    try:
                        file=form.get("file")
                        if not isinstance(file,UploadFile):
                            error(400,"Expected one file")
                        name=filename(file.filename or "file")
                        async def chunks():
                            while chunk := await file.read(CHUNK):
                                yield chunk
                        await consume(chunks())
                    finally:
                        await form.close()
                else:
                    await consume(request.stream())
                    if size!=length:
                        error(400,"Upload length mismatch")
                output.flush()
                os.fsync(output.fileno())
            with database(True) as db:
                parent_ok(db,parent)
                temporary.replace(target)
                sync_objects()
                db.execute("INSERT INTO files(id,name,size,parent,kind,modified) VALUES(?,?,?,?,'file',?)",
                           (ident,name,size,parent,now()))
                db.execute("DELETE FROM reservations WHERE id=?",(ident,))
        except BaseException:
            temporary.unlink(missing_ok=True)
            with database(True) as db:
                if not db.execute("SELECT 1 FROM files WHERE id=?",(ident,)).fetchone():
                    target.unlink(missing_ok=True)
                db.execute("DELETE FROM reservations WHERE id=?",(ident,))
            raise
        return {"id":ident,"name":name,"size":size}

    @app.get("/api/files/{ident}")
    def download(ident: str):
        with database() as db:
            row=active(db,ident)
            if row["kind"]!="file" or not (blobs/ident).is_file():
                error(404,"File not found")
            return FileResponse(blobs/ident,filename=row["name"],media_type="application/octet-stream")

    @app.patch("/api/files/{ident}",dependencies=[Depends(browser_write)])
    def rename(ident: str,item: Named):
        name=filename(item.name)
        with database(True) as db:
            active(db,ident)
            db.execute("UPDATE files SET name=?,modified=? WHERE id=?",(name,now(),ident))
        return {"id":ident,"name":name}

    @app.delete("/api/files/{ident}",dependencies=[Depends(browser_write)])
    def trash_item(ident: str):
        with database(True) as db:
            active(db,ident)
            db.execute("""WITH RECURSIVE descendants(id) AS (
                SELECT ? UNION ALL SELECT f.id FROM files f JOIN descendants d ON f.parent=d.id
                WHERE f.deleted IS NULL
            ) UPDATE files SET deleted=?,trash_root=? WHERE id IN (SELECT id FROM descendants)""",
                (ident,now(),ident))
        return {"id":ident}

    @app.post("/api/trash/{ident}/restore",dependencies=[Depends(browser_write)])
    def restore(ident: str):
        with database(True) as db:
            row=db.execute("SELECT * FROM files WHERE id=? AND trash_root=id",(identifier(ident),)).fetchone()
            if not row:
                error(404,"Trash item not found")
            if row["parent"] and not db.execute("SELECT 1 FROM files WHERE id=? AND deleted IS NULL",(row["parent"],)).fetchone():
                db.execute("UPDATE files SET parent=NULL WHERE id=?",(ident,))
            db.execute("UPDATE files SET deleted=NULL,trash_root=NULL WHERE trash_root=?",(ident,))
        return {"id":ident}

    @app.delete("/api/trash/{ident}",dependencies=[Depends(browser_write)])
    def purge(ident: str):
        moved=[]
        try:
            with database(True) as db:
                if not db.execute("SELECT 1 FROM files WHERE trash_root=id AND id=?",(identifier(ident),)).fetchone():
                    error(404,"Trash item not found")
                for row in db.execute("SELECT id FROM files WHERE trash_root=? AND kind='file'",(ident,)):
                    token=identifier(row["id"])
                    source,dest=blobs/token,blobs/(token+".purge")
                    if source.exists():
                        source.replace(dest)
                        moved.append((source,dest))
                sync_objects()
                db.execute("DELETE FROM files WHERE trash_root=?",(ident,))
        except BaseException:
            for source,dest in moved:
                dest.replace(source)
            raise
        for _,dest in moved:
            dest.unlink(missing_ok=True)
        sync_objects()
        return {"id":ident}

    return app

def configured():
    os.umask(0o077)
    password_file=os.environ.get("CRIDERCLOUD_PASSWORD_FILE")
    password=Path(password_file).read_text().rstrip("\r\n") if password_file else os.environ["CRIDERCLOUD_PASSWORD"]
    return create_app(
        os.environ.get("CRIDERCLOUD_DATA_DIR","/var/lib/cridercloud"),password,
        int(os.environ.get("CRIDERCLOUD_QUOTA_BYTES","10000000000")),
        int(os.environ.get("CRIDERCLOUD_MAX_FILE_BYTES","1000000000")),
        int(os.environ.get("CRIDERCLOUD_FREE_RESERVE_BYTES","12000000000")),
    )

# Keep uvicorn backend.app:app for the original standalone configuration.
if "CRIDERCLOUD_PASSWORD" in os.environ:
    app=configured()
