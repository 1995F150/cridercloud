"""Private multi-account cloud with locally encrypted file objects."""
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import threading
from urllib.parse import quote
from time import time

from . import accounts, preview, textfiles
from .crypto import EncryptedWriter, encrypted_size, plaintext
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

ASSETS = Path(__file__).resolve().parent.parent / "frontend"
ID = re.compile(r"[a-f0-9]{32}")
CHUNK = 1024 * 1024
OVERHEAD = 64 * 1024
MAX_ACTIVE = 4
EDIT_LIMIT = 1024 * 1024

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

class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str
    password: str

class Signup(Login):
    invite: str

def create_app(root, password, quota=10_000_000_000, limit=1_000_000_000,
               reserve=12_000_000_000, *, key, total_cap=40_000_000_000, legacy_basic=False):
    if len(password) < 20 or not 0 < limit <= quota or reserve < 0 or len(key)!=32 or total_cap<quota:
        raise RuntimeError("Invalid CriderCloud settings")
    root = Path(root).resolve()
    blobs = root / "objects"
    blobs.mkdir(mode=0o700, parents=True, exist_ok=True)
    security = HTTPBasic(auto_error=False)
    password_slots = threading.BoundedSemaphore(2)
    auth_lock = threading.Lock()
    attempts = []

    def auth_budget():
        with auth_lock:
            cutoff = time()-60
            attempts[:] = [stamp for stamp in attempts if stamp > cutoff]
            if len(attempts)>=20:
                error(429,"Too many sign-in attempts. Try again in one minute.")
            attempts.append(time())
        if not password_slots.acquire(blocking=False):
            error(429,"Sign-in is busy. Try again shortly.")

    def authorize(request: Request, credentials: HTTPBasicCredentials | None = Depends(security)):
        token = request.cookies.get("cridercloud_session")
        if token:
            with database() as db:
                row = db.execute("SELECT username FROM sessions WHERE token_hash=? AND expires>?",
                                 (accounts.digest(token),int(time()))).fetchone()
            if row:
                return row["username"]
            error(401,"Sign in required")
        if legacy_basic and credentials and credentials.username=="owner" and secrets.compare_digest(
                credentials.password.encode(), password.encode()):
            return "owner"
        error(401,"Sign in required")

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
                for column, definition in {
                    "parent":"TEXT", "kind":"TEXT NOT NULL DEFAULT 'file'",
                    "modified":"TEXT", "deleted":"TEXT", "trash_root":"TEXT",
                    "owner":"TEXT NOT NULL DEFAULT 'owner'", "encrypted":"INTEGER NOT NULL DEFAULT 0",
                }.items():
                    if column not in columns:
                        db.execute(f"ALTER TABLE files ADD COLUMN {column} {definition}")
                db.execute("UPDATE files SET modified=? WHERE modified IS NULL",(now(),))
                db.execute("CREATE INDEX IF NOT EXISTS files_parent ON files(parent,deleted,name)")
                db.execute("CREATE INDEX IF NOT EXISTS files_trash ON files(trash_root)")
                db.execute("CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, bytes INTEGER, disk_bytes INTEGER)")
                if "owner" not in {row[1] for row in db.execute("PRAGMA table_info(reservations)")}:
                    db.execute("ALTER TABLE reservations ADD COLUMN owner TEXT NOT NULL DEFAULT 'owner'")
                db.execute("CREATE TABLE IF NOT EXISTS storage_identity (id INTEGER PRIMARY KEY CHECK(id=1), key_check TEXT NOT NULL)")
                key_check = hashlib.sha256(b"CriderCloud storage key v1"+key).hexdigest()
                db.execute("INSERT OR IGNORE INTO storage_identity VALUES(1,?)",(key_check,))
                if not secrets.compare_digest(db.execute("SELECT key_check FROM storage_identity WHERE id=1").fetchone()[0],key_check):
                    raise RuntimeError("Storage encryption key does not match this database")
                for statement in accounts.SCHEMA:
                    db.execute(statement)
                db.execute("CREATE INDEX IF NOT EXISTS files_owner_parent ON files(owner,parent,deleted)")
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
            with database() as db:
                legacy = db.execute("SELECT id,size FROM files WHERE kind='file' AND encrypted=0").fetchall()
            for row in legacy:
                token, size = identifier(row["id"]), row["size"]
                target = blobs / token
                temporary = blobs / (token+".encrypt")
                temporary.unlink(missing_ok=True)
                if target.stat().st_size == encrypted_size(size):
                    with target.open("rb") as stream:
                        for _ in plaintext(stream,key,token,size):
                            pass
                else:
                    if target.stat().st_size != size or shutil.disk_usage(root).free-encrypted_size(size)<reserve:
                        raise RuntimeError("Legacy object size mismatch or insufficient migration headroom")
                    original = hashlib.sha256()
                    with target.open("rb") as stream, temporary.open("xb") as destination:
                        writer = EncryptedWriter(destination,key,token)
                        while chunk := stream.read(CHUNK):
                            original.update(chunk)
                            writer.write(chunk)
                        writer.finish()
                        destination.flush()
                        os.fsync(destination.fileno())
                    verified = hashlib.sha256()
                    with temporary.open("rb") as stream:
                        for chunk in plaintext(stream,key,token,size):
                            verified.update(chunk)
                    if original.digest()!=verified.digest():
                        raise RuntimeError("Encrypted migration verification failed")
                    temporary.replace(target)
                    sync_objects()
                with database(True) as db:
                    db.execute("UPDATE files SET encrypted=1 WHERE id=?",(token,))
            yield

    app = FastAPI(lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request, call_next):
        if request.method == "PATCH" or (request.method == "POST" and request.url.path in {"/api/folders","/api/auth/login","/api/auth/signup"}):
            payload=bytearray()
            async for chunk in request.stream():
                if len(payload)+len(chunk)>4096:
                    return JSONResponse({"detail":"Metadata request too large"},status_code=413)
                payload.extend(chunk)
            request._body=bytes(payload)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Content-Security-Policy", (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "media-src 'self'; frame-src 'self'; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'"
        ))
        return response

    def parent_ok(db, parent, owner):
        if parent is not None and not db.execute(
            "SELECT 1 FROM files WHERE id=? AND owner=? AND kind='folder' AND deleted IS NULL",(identifier(parent),owner)
        ).fetchone():
            error(404, "Folder not found")

    def active(db, ident, owner):
        row = db.execute("SELECT * FROM files WHERE id=? AND owner=? AND deleted IS NULL",(identifier(ident),owner)).fetchone()
        if not row:
            error(404, "File or folder not found")
        return row

    def stats(db, owner):
        used,trash = db.execute("""SELECT coalesce(sum(size),0),
            coalesce(sum(size) FILTER(WHERE deleted IS NOT NULL),0) FROM files WHERE owner=?""",(owner,)).fetchone()
        reserved = db.execute("SELECT coalesce(sum(bytes),0) FROM reservations WHERE owner=?",(owner,)).fetchone()[0]
        charged = db.execute("""SELECT (SELECT coalesce(sum(size),0) FROM files)
            + (SELECT coalesce(sum(bytes),0) FROM reservations)""").fetchone()[0]
        return {"used":used,"trash":trash,"reserved":reserved,
                "remaining":max(0,min(quota-used-reserved,total_cap-charged)),"total":quota,"max_file":limit}

    def signed_in(user, token):
        response = JSONResponse({"username":user,"can_invite":user=="owner"})
        response.set_cookie("cridercloud_session",token,max_age=accounts.SESSION_AGE,
                            secure=True,httponly=True,samesite="strict")
        return response

    @app.get("/api/auth/me")
    def me(owner: str = Depends(authorize)):
        return {"username":owner,"can_invite":owner=="owner"}

    @app.post("/api/auth/login",dependencies=[Depends(browser_write)])
    def login(form: Login):
        auth_budget()
        try:
            try:
                user = accounts.username(form.username)
            except ValueError:
                error(401,"Invalid username or password")
            with database() as db:
                row = db.execute("SELECT * FROM accounts WHERE username=?",(user,)).fetchone()
            valid = (secrets.compare_digest(form.password.encode(),password.encode())
                     if user=="owner" else accounts.verify(row,form.password))
            if not valid:
                error(401,"Invalid username or password")
            with database(True) as db:
                return signed_in(user,accounts.session(db,user))
        finally:
            password_slots.release()

    @app.post("/api/auth/signup",dependencies=[Depends(browser_write)])
    def signup(form: Signup):
        digest = accounts.digest(form.invite)
        def available(db):
            return db.execute("""SELECT id FROM invites WHERE token_hash=? AND used_by IS NULL
                AND revoked=0 AND expires>?""",(digest,int(time()))).fetchone()
        with database() as db:
            if not available(db):
                error(403,"Invitation is invalid, expired, or already used")
        auth_budget()
        try:
            try:
                user = accounts.username(form.username)
                salt, hashed = accounts.fresh_password(form.password)
            except ValueError as exc:
                error(400,str(exc))
            with database(True) as db:
                if not available(db):
                    error(403,"Invitation is invalid, expired, or already used")
                if user=="owner" or db.execute("SELECT 1 FROM accounts WHERE username=?",(user,)).fetchone():
                    error(409,"Username is unavailable")
                db.execute("INSERT INTO accounts VALUES(?,?,?,?)",(user,salt,hashed,int(time())))
                db.execute("UPDATE invites SET used_by=? WHERE token_hash=?",(user,digest))
                return signed_in(user,accounts.session(db,user))
        finally:
            password_slots.release()

    @app.post("/api/auth/logout",dependencies=[Depends(browser_write)])
    def logout(request: Request):
        token = request.cookies.get("cridercloud_session")
        if token:
            with database(True) as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?",(accounts.digest(token),))
        response = JSONResponse({"signed_out":True})
        response.delete_cookie("cridercloud_session",secure=True,httponly=True,samesite="strict")
        return response

    def admin(owner: str = Depends(authorize)):
        if owner!="owner":
            error(403,"Owner access required")

    @app.get("/api/invites", dependencies=[Depends(admin)])
    def invitations():
        with database() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,expires,used_by,revoked FROM invites ORDER BY rowid DESC LIMIT 100")]

    @app.post("/api/invites",status_code=201,dependencies=[Depends(admin),Depends(browser_write)])
    def invite():
        token, ident = secrets.token_urlsafe(32),uuid.uuid4().hex
        with database(True) as db:
            expiry = int(time())+accounts.INVITE_AGE
            db.execute("INSERT INTO invites(id,token_hash,expires) VALUES(?,?,?)",
                       (ident,accounts.digest(token),expiry))
        return {"token":token,"expires":expiry}

    @app.delete("/api/invites/{ident}",dependencies=[Depends(admin),Depends(browser_write)])
    def revoke(ident: str):
        with database(True) as db:
            if not db.execute("UPDATE invites SET revoked=1 WHERE id=? AND used_by IS NULL",
                              (identifier(ident),)).rowcount:
                error(404,"Unused invitation not found")
        return {"revoked":True}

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
    def storage(owner: str = Depends(authorize)):
        with database() as db:
            return stats(db,owner)

    @app.get("/api/files")
    def listing(parent: str | None = None, q: str = "", trash: bool = False, owner: str = Depends(authorize)):
        if len(q)>255:
            error(400,"Search too long")
        with database() as db:
            if trash:
                clause,args="deleted IS NOT NULL AND id=trash_root",()
            elif q:
                clause,args="deleted IS NULL AND instr(lower(name), lower(?))>0",(q,)
            else:
                parent_ok(db,parent,owner)
                clause,args="parent IS ? AND deleted IS NULL",(parent,)
            rows = [dict(row) for row in db.execute(
                f"SELECT * FROM files WHERE owner=? AND {clause} ORDER BY kind DESC,name COLLATE NOCASE,id",(owner,*args))]
            for row in rows:
                row["text_candidate"] = row["kind"] == "file" and textfiles.eligible(row["name"])
            return rows

    @app.post("/api/folders",status_code=201,dependencies=[Depends(browser_write)])
    def mkdir(folder: Folder, owner: str = Depends(authorize)):
        name = filename(folder.name)
        ident = uuid.uuid4().hex
        with database(True) as db:
            parent_ok(db,folder.parent,owner)
            db.execute("INSERT INTO files(id,name,size,parent,kind,modified,owner) VALUES(?,?,0,?,'folder',?,?)",
                       (ident,name,folder.parent,now(),owner))
        return {"id":ident,"name":name,"kind":"folder","size":0}

    @app.post("/api/files",status_code=201,dependencies=[Depends(browser_write)])
    async def upload(request: Request, parent: str | None = None, name: str | None = None, edit: str | None = None, owner: str = Depends(authorize)):
        multipart = request.headers.get("content-type","").split(";")[0].lower()=="multipart/form-data"
        raw_length = request.headers.get("content-length","")
        if not re.fullmatch(r"[0-9]{1,12}",raw_length):
            error(411,"Content-Length is required")
        length = int(raw_length)
        if multipart and length > CHUNK:
            error(413,"Use raw uploads for files over 1 MB")
        if length > limit + (OVERHEAD if multipart else 0):
            error(413,"File too large")
        if not multipart:
            name=filename(name if name is not None else "")
        if edit is not None and (multipart or length > EDIT_LIMIT):
            error(413,"Editor saves are limited to 1 MiB of UTF-8 text")
        def edit_target(db):
            row = active(db,edit,owner)
            if row["name"] != name or row["parent"] != parent:
                error(409,"File changed. Reopen it before saving.")
            if row["kind"] != "file" or row["size"] > EDIT_LIMIT or not textfiles.eligible(name):
                error(409,"This file cannot be edited")
            return row
        charge = min(length,limit) if multipart else length
        disk_charge = encrypted_size(charge)
        ident=uuid.uuid4().hex
        temporary=blobs/(ident+".part")
        target=blobs/ident
        with database(True) as db:
            parent_ok(db,parent,owner)
            if edit is not None:
                original = edit_target(db)
                try:
                    with (blobs/edit).open("rb") as stream:
                        prior = b"".join(plaintext(stream,key,edit,original["size"]))
                    encoding,_ = textfiles.detect_encoding(prior,True)
                except (UnicodeError,ValueError):
                    error(415,"Only UTF-8 text can be edited")
                except FileNotFoundError:
                    error(404,"File not found")
                if encoding != "utf-8":
                    error(415,"Only UTF-8 text can be edited")
            active_uploads,reserved_disk=db.execute("SELECT count(*),coalesce(sum(disk_bytes),0) FROM reservations").fetchone()
            if active_uploads>=MAX_ACTIVE:
                error(429,"Too many concurrent uploads")
            if charge > stats(db,owner)["remaining"]:
                error(413,"Storage quota exceeded")
            if shutil.disk_usage(root).free - reserved_disk - disk_charge < reserve:
                error(507,"Server free-space reserve would be crossed")
            db.execute("INSERT INTO reservations(id,bytes,disk_bytes,owner) VALUES(?,?,?,?)",(ident,charge,disk_charge,owner))
        try:
            size=0
            with temporary.open("xb") as output:
                writer = EncryptedWriter(output,key,ident)
                async def consume(chunks):
                    nonlocal size
                    async for chunk in chunks:
                        size+=len(chunk)
                        if size>limit or size>charge:
                            error(413,"File too large")
                        writer.write(chunk)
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
                elif edit is not None:
                    body=bytearray()
                    async for chunk in request.stream():
                        if len(body)+len(chunk)>length:
                            error(400,"Upload length mismatch")
                        body.extend(chunk)
                    size=len(body)
                    if size!=length:
                        error(400,"Upload length mismatch")
                    try:
                        if "\x00" in body.decode("utf-8"):
                            error(400,"Editor accepts plain UTF-8 text only")
                    except UnicodeDecodeError:
                        error(400,"Editor accepts plain UTF-8 text only")
                    writer.write(body)
                else:
                    await consume(request.stream())
                    if size!=length:
                        error(400,"Upload length mismatch")
                writer.finish()
                output.flush()
                os.fsync(output.fileno())
            with database(True) as db:
                parent_ok(db,parent,owner)
                if edit is not None:
                    edit_target(db)
                    stamp=datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                    suffix=f".previous-{stamp}-{edit[:8]}"
                    version=name.encode()[:255-len(suffix)].decode("utf-8","ignore")+suffix
                    db.execute("UPDATE files SET name=? WHERE id=? AND owner=?",(version,edit,owner))
                temporary.replace(target)
                sync_objects()
                db.execute("INSERT INTO files(id,name,size,parent,kind,modified,owner,encrypted) VALUES(?,?,?,?,'file',?,?,1)",
                           (ident,name,size,parent,now(),owner))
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
    def download(ident: str, owner: str = Depends(authorize)):
        with database() as db:
            row=active(db,ident,owner)
            if row["kind"]!="file" or not (blobs/ident).is_file():
                error(404,"File not found")
            def contents():
                with (blobs/ident).open("rb") as stream:
                    yield from plaintext(stream,key,ident,row["size"])
            return StreamingResponse(contents(),media_type="application/octet-stream",headers={
                "Content-Length":str(row["size"]),
                "Content-Disposition":"attachment; filename*=UTF-8''"+quote(row["name"],safe=""),
            })

    @app.get("/api/files/{ident}/text")
    def text_view(ident: str, offset: int | None = None, owner: str = Depends(authorize)):
        with database() as db:
            row = active(db,ident,owner)
        if row["kind"] != "file":
            error(404,"File not found")
        if not textfiles.eligible(row["name"]):
            error(415,"Text preview unavailable. Use Download if you need the file.")
        size = row["size"]
        try:
            with (blobs/ident).open("rb") as stream:
                header = next(plaintext(stream,key,ident,size,end=min(size,textfiles.SAMPLE)),b"")
                encoding,bom = textfiles.detect_encoding(header,len(header)==size)
                start = bom if offset is None else offset
                if not bom <= start <= size or (encoding.startswith("utf-16") and (start-bom)%2):
                    error(416,"Invalid text page offset")
                stop = min(size,start+textfiles.PAGE)
                stream.seek(0)
                raw = b"".join(plaintext(stream,key,ident,size,start=start,end=stop)) if start<stop else b""
            text,consumed = textfiles.decode(raw,encoding,stop==size)
            next_offset = start+consumed
        except FileNotFoundError:
            error(404,"File not found")
        except (UnicodeError,ValueError):
            error(415,"This file is not supported plain text. Use Download to open it locally.")
        if stop<size:
            newline = text.rfind("\n")
            if newline >= 0 and newline >= len(text)//2:
                text = text[:newline+1]
                next_offset = start+len(text.encode(encoding))
        lines = text.splitlines(keepends=True)
        if len(lines)>500:
            text = "".join(lines[:500])
            next_offset = start+len(text.encode(encoding))
        return {"text":text,"next_offset":next_offset if next_offset<size else None,"encoding":encoding,
                "size":size,"modified":row["modified"],"editable":encoding=="utf-8" and size<=EDIT_LIMIT}

    @app.get("/api/files/{ident}/preview")
    def view(ident: str, request: Request, owner: str = Depends(authorize)):
        with database() as db:
            row = active(db,ident,owner)
        if row["kind"] != "file":
            error(404,"File not found")
        kind = preview.TYPES.get(Path(row["name"]).suffix.lower())
        if not kind or not row["size"]:
            error(415,"Preview unavailable")
        try:
            with (blobs/ident).open("rb") as stream:
                header = next(plaintext(stream,key,ident,row["size"],end=min(row["size"],32)))
        except FileNotFoundError:
            error(404,"File not found")
        if not preview.matches(kind,header):
            error(415,"Unsupported preview content")
        requested = request.headers.get("range")
        try:
            start,end = preview.byte_range(requested,row["size"])
        except ValueError:
            raise HTTPException(416,"Range unavailable",headers={"Content-Range":f"bytes */{row['size']}"}) from None
        def contents():
            with (blobs/ident).open("rb") as stream:
                yield from plaintext(stream,key,ident,row["size"],start=start,end=end if requested else None)
        headers = {"Content-Length":str(end-start),"Accept-Ranges":"bytes",
                   "Content-Disposition":"inline; filename*=UTF-8''"+quote(row["name"],safe=""),
                   "Content-Security-Policy":"default-src 'none'; frame-ancestors 'self'",
                   "X-Frame-Options":"SAMEORIGIN"}
        if requested:
            headers["Content-Range"] = f"bytes {start}-{end-1}/{row['size']}"
        return StreamingResponse(contents(),media_type=kind,status_code=206 if requested else 200,headers=headers)

    @app.patch("/api/files/{ident}",dependencies=[Depends(browser_write)])
    def rename(ident: str,item: Named,owner: str = Depends(authorize)):
        name=filename(item.name)
        with database(True) as db:
            active(db,ident,owner)
            db.execute("UPDATE files SET name=?,modified=? WHERE id=?",(name,now(),ident))
        return {"id":ident,"name":name}

    @app.delete("/api/files/{ident}",dependencies=[Depends(browser_write)])
    def trash_item(ident: str,owner: str = Depends(authorize)):
        with database(True) as db:
            active(db,ident,owner)
            db.execute("""WITH RECURSIVE descendants(id) AS (
                SELECT ? UNION ALL SELECT f.id FROM files f JOIN descendants d ON f.parent=d.id
                WHERE f.deleted IS NULL AND f.owner=?
            ) UPDATE files SET deleted=?,trash_root=? WHERE id IN (SELECT id FROM descendants)""",
                (ident,owner,now(),ident))
        return {"id":ident}

    @app.post("/api/trash/{ident}/restore",dependencies=[Depends(browser_write)])
    def restore(ident: str,owner: str = Depends(authorize)):
        with database(True) as db:
            row=db.execute("SELECT * FROM files WHERE id=? AND owner=? AND trash_root=id",(identifier(ident),owner)).fetchone()
            if not row:
                error(404,"Trash item not found")
            if row["parent"] and not db.execute("SELECT 1 FROM files WHERE id=? AND owner=? AND deleted IS NULL",(row["parent"],owner)).fetchone():
                db.execute("UPDATE files SET parent=NULL WHERE id=?",(ident,))
            db.execute("UPDATE files SET deleted=NULL,trash_root=NULL WHERE trash_root=? AND owner=?",(ident,owner))
        return {"id":ident}

    @app.delete("/api/trash/{ident}",dependencies=[Depends(browser_write)])
    def purge(ident: str,owner: str = Depends(authorize)):
        moved=[]
        try:
            with database(True) as db:
                if not db.execute("SELECT 1 FROM files WHERE trash_root=id AND id=? AND owner=?",(identifier(ident),owner)).fetchone():
                    error(404,"Trash item not found")
                for row in db.execute("SELECT id FROM files WHERE trash_root=? AND owner=? AND kind='file'",(ident,owner)):
                    token=identifier(row["id"])
                    source,dest=blobs/token,blobs/(token+".purge")
                    if source.exists():
                        source.replace(dest)
                        moved.append((source,dest))
                sync_objects()
                db.execute("DELETE FROM files WHERE trash_root=? AND owner=?",(ident,owner))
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
        key=Path(os.environ["CRIDERCLOUD_KEY_FILE"]).read_bytes(),
        total_cap=int(os.environ.get("CRIDERCLOUD_TOTAL_BYTES","40000000000")),
    )

# Keep uvicorn backend.app:app for the original standalone configuration.
if "CRIDERCLOUD_PASSWORD" in os.environ:
    app=configured()
