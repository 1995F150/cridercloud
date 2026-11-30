"""Single-owner prototype. Run with uvicorn app:app on loopback.
Install fastapi uvicorn python-multipart. Set CRIDERCLOUD_PASSWORD and
CRIDERCLOUD_DATA_DIR. Use Tailscale Serve HTTPS, never Funnel.
"""
import os, secrets, sqlite3, uuid
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import HTMLResponse, FileResponse

password = os.environ["CRIDERCLOUD_PASSWORD"]
if len(password) < 20:
    raise RuntimeError("Use a password of at least 20 characters")
root = Path(os.environ.get("CRIDERCLOUD_DATA_DIR", "/var/lib/cridercloud")).resolve()
root.mkdir(mode=0o700, parents=True, exist_ok=True)
blobs = root / "objects"
blobs.mkdir(mode=0o700, exist_ok=True)
limit = int(os.environ.get("CRIDERCLOUD_MAX_FILE_BYTES", str(100 * 1024**2)))
def db():
    return sqlite3.connect(root / "metadata.sqlite3")
with db() as conn:
    conn.execute("CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL)")
security = HTTPBasic()
def authorize(c: HTTPBasicCredentials = Depends(security)):
    if not (secrets.compare_digest(c.username.encode(), b"owner") and secrets.compare_digest(c.password.encode(), password.encode())):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate":"Basic"})
app = FastAPI(dependencies=[Depends(authorize)], docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; form-action 'self'"
    return response

@app.get("/", response_class=HTMLResponse)
def home():
    return """<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>CriderCloud</title>
<style>body{font:16px system-ui;background:#101923;color:#eee;max-width:900px;margin:40px auto;padding:20px}h1{color:#86c86b}button,input{padding:12px}li{padding:14px;border-bottom:1px solid #445}a{color:#eac76b}</style>
<h1>CriderCloud</h1><p>Private storage · My files</p><input type="file" id="file"><button id="upload">Upload</button><p id="status"></p><ul id="files"></ul>
<script>
const statusBox=document.getElementById('status');
async function refresh(){const r=await fetch('/api/files');if(!r.ok)throw Error('List failed');const list=document.getElementById('files');list.replaceChildren();for(const f of await r.json()){const li=document.createElement('li');const a=document.createElement('a');a.href='/api/files/'+encodeURIComponent(f.id);a.textContent=f.name;li.append(a,document.createTextNode(' — '+f.size+' bytes'));list.append(li);}}
document.getElementById('upload').onclick=async()=>{try{const f=document.getElementById('file').files[0];if(!f)return;const data=new FormData();data.append('file',f);const r=await fetch('/api/files',{method:'POST',body:data,headers:{'X-CriderCloud':'upload'}});if(!r.ok)throw Error('Upload failed: '+r.status);statusBox.textContent='Uploaded';await refresh();}catch(e){statusBox.textContent=e.message;}};
refresh().catch(e=>statusBox.textContent=e.message);
</script></html>"""

@app.get("/api/files")
def listing():
    with db() as conn:
        return [{"id":i,"name":n,"size":s} for i,n,s in conn.execute("SELECT id,name,size FROM files ORDER BY name")]

@app.post("/api/files", status_code=201)
async def upload(request: Request, file: UploadFile = File(...)):
    if request.headers.get("X-CriderCloud") != "upload":
        raise HTTPException(403, "Missing upload header")
    name = (file.filename or "file").replace(chr(92), "/").split("/")[-1]
    if not name or len(name)>255 or any(ord(c)<32 or ord(c)==127 for c in name):
        raise HTTPException(400, "Invalid filename")
    ident = uuid.uuid4().hex
    target = blobs / ident
    size = 0
    try:
        with target.open("xb") as out:
            os.chmod(target, 0o600)
            while chunk := await file.read(1024*1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "File too large")
                out.write(chunk)
        with db() as conn:
            conn.execute("INSERT INTO files VALUES (?,?,?)", (ident,name,size))
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    return {"id":ident,"name":name,"size":size}

@app.get("/api/files/{ident}")
def download(ident: str):
    with db() as conn:
        row = conn.execute("SELECT name FROM files WHERE id=?", (ident,)).fetchone()
    if not row or not (blobs / ident).is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(blobs / ident, filename=row[0], media_type="application/octet-stream")
