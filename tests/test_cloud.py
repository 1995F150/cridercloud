import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app

KEY=b"k"*32
AUTH=("owner","fixture-password-long-enough")
WRITE={"X-CriderCloud":"upload"}
class CloudTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.app=create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=0,key=KEY,legacy_basic=True)
        self.client=TestClient(self.app)
    def put(self,target, name,data,**params):
        return target.post("/api/files",params={"name":name,**params},content=data,auth=AUTH,headers=WRITE)

    def test_auth_required_for_every_route_and_write_header(self):
        with self.client as c:
            for path in ("/api/storage","/api/files"):
                self.assertEqual(c.get(path).status_code,401)
            self.assertEqual(c.get("/api/files",auth=("owner","wrong")).status_code,401)
            self.assertEqual(c.get("/",auth=AUTH).status_code,200)
            self.assertEqual(c.post("/api/files?name=bad",content=b"x",auth=AUTH).status_code,403)

    def test_persistence_folder_search_rename_and_bin(self):
        with self.client as c:
            folder=c.post("/api/folders",json={"name":"Project"},auth=AUTH,headers=WRITE).json()["id"]
            result=self.put(c,"Notes.txt",b"actual bytes",parent=folder)
            self.assertEqual(result.status_code,201)
            item=result.json()["id"]
            self.assertNotIn(b"actual bytes",(self.root/"objects"/item).read_bytes())
            self.assertEqual(c.patch("/api/files/"+item,json={"name":"Updated.txt"},auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files?q=updated",auth=AUTH).json()[0]["id"],item)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).content,b"actual bytes")
            self.assertEqual(c.delete("/api/files/"+folder,auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).status_code,404)
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["trash"],12)
        with TestClient(create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=0,key=KEY,legacy_basic=True)) as c:
            self.assertEqual(c.get("/api/files?trash=true",auth=AUTH).json()[0]["id"],folder)
            self.assertEqual(c.post(f"/api/trash/{folder}/restore",auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).content,b"actual bytes")
            c.delete("/api/files/"+folder,auth=AUTH,headers=WRITE).raise_for_status()
            c.delete("/api/trash/"+folder,auth=AUTH,headers=WRITE).raise_for_status()
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["used"],0)
            self.assertFalse((self.root/"objects"/item).exists())

    def test_backend_limits_recycle_charged_and_traversal(self):
        with self.client as c:
            for name in ("../elsewhere","..","a/b","a\\b"):
                self.assertEqual(self.put(c,name,b"x").status_code,400)
            self.assertEqual(c.get("/api/files/invalid",auth=AUTH).status_code,404)
            self.assertEqual(self.put(c,"oversize",b"x"*801).status_code,413)
            item=self.put(c,"fits",b"x"*800).json()["id"]
            c.delete("/api/files/"+item,auth=AUTH,headers=WRITE).raise_for_status()
            self.assertEqual(self.put(c,"no-room",b"x"*401).status_code,413)
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["remaining"],400)

    def test_original_metadata_and_multipart(self):
        token="a"*32
        with closing(sqlite3.connect(self.root/"metadata.sqlite3")) as db, db:
            db.execute("CREATE TABLE files(id TEXT PRIMARY KEY,name TEXT NOT NULL,size INTEGER NOT NULL)")
            db.execute("INSERT INTO files VALUES(?,?,?)",(token,"old.txt",3))
            db.commit()
        (self.root/"objects"/token).write_bytes(b"old")
        with self.client as c:
            self.assertEqual(c.get("/api/files/"+token,auth=AUTH).content,b"old")
            r=c.post("/api/files",files={"file":("new.txt",b"legacy request")},auth=AUTH,headers=WRITE)
            self.assertEqual(r.status_code,201,r.text)

    def test_concurrent_reservation_prevents_quota_overshoot(self):
        async def exercise():
            ready=asyncio.Event()
            proceed=asyncio.Event()
            async def first_body():
                ready.set()
                await proceed.wait()
                yield b"a"*700
            async with self.app.router.lifespan_context(self.app):
                transport=httpx.ASGITransport(app=self.app)
                async with httpx.AsyncClient(transport=transport,base_url="http://test") as c:
                    first=asyncio.create_task(c.post("/api/files?name=first",content=first_body(),auth=AUTH,
                                                   headers={**WRITE,"Content-Length":"700"}))
                    try:
                        await asyncio.wait_for(ready.wait(),2)
                        self.assertEqual((await c.get("/api/storage",auth=AUTH)).json()["reserved"],700)
                        second=await c.post("/api/files?name=second",content=b"b"*700,auth=AUTH,headers=WRITE)
                        self.assertEqual(second.status_code,413)
                    finally:
                        proceed.set()
                        accepted=await first
                    self.assertEqual(accepted.status_code,201)
                    usage=(await c.get("/api/storage",auth=AUTH)).json()
                    self.assertEqual((usage["used"],usage["reserved"]),(700,0))
        asyncio.run(exercise())

    def test_disk_headroom(self):
        app=create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=10**18,key=KEY,legacy_basic=True)
        with TestClient(app) as c:
            self.assertEqual(self.put(c,"not-enough-space",b"x").status_code,507)

    def test_invite_isolation_and_persistent_login(self):
        password="A sufficiently long test password"
        owner_app=create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=0,key=KEY)
        with TestClient(owner_app,base_url="https://test") as owner:
            self.assertEqual(owner.get("/api/files",auth=AUTH).status_code,401)
            self.assertEqual(owner.post("/api/auth/login",json=dict(zip(("username","password"),AUTH)),headers=WRITE).status_code,200)
            item=owner.post("/api/files?name=family.jpg",content=b"p"*800,headers=WRITE).json()["id"]
            folder=owner.post("/api/folders",json={"name":"private"},headers=WRITE).json()["id"]
            invite=owner.post("/api/invites",headers=WRITE).json()["token"]
            signup={"username":"guest1","password":password,"invite":invite}
            owner_cookie=owner.cookies.get("cridercloud_session")
            owner.cookies.clear()
            self.assertEqual(owner.post("/api/auth/signup",json=signup,headers=WRITE).status_code,200)
            self.assertEqual(owner.post("/api/auth/signup",json={**signup,"username":"guest2"},headers=WRITE).status_code,403)
            self.assertEqual(owner.get("/api/invites").status_code,403)
            self.assertEqual(owner.get("/api/files?q=family").json(),[])
            self.assertEqual(owner.get("/api/files/"+item).status_code,404)
            self.assertEqual(owner.get("/api/files/"+item+"/preview").status_code,404)
            self.assertEqual(owner.get("/api/files/"+item+"/text").status_code,404)
            self.assertEqual(owner.patch("/api/files/"+item,json={"name":"stolen"},headers=WRITE).status_code,404)
            self.assertEqual(owner.post("/api/files",params={"name":"family.jpg","edit":item},
                                        content=b"x",headers=WRITE).status_code,404)
            self.assertEqual(owner.post("/api/files?name=x&parent="+folder,content=b"x",headers=WRITE).status_code,404)
            self.assertEqual(owner.get("/api/storage").json()["remaining"],1200)
            self.assertEqual(owner.post("/api/files?name=guest.txt",content=b"g"*800,headers=WRITE).status_code,201)
            self.assertEqual(owner.post("/api/auth/logout",headers=WRITE).status_code,200)
            self.assertEqual(owner.get("/api/files").status_code,401)
            owner.cookies.set("cridercloud_session",owner_cookie)
            pending=owner.post("/api/invites",headers=WRITE).json()["token"]
            invite_id=owner.get("/api/invites").json()[0]["id"]
            self.assertEqual(owner.delete("/api/invites/"+invite_id,headers=WRITE).status_code,200)
            self.assertEqual(owner.post("/api/auth/signup",json={**signup,"invite":pending},headers=WRITE).status_code,403)
        with TestClient(owner_app,base_url="https://test") as guest:
            self.assertEqual(guest.post("/api/auth/login",json={"username":"guest1","password":password},headers=WRITE).status_code,200)
            self.assertEqual([row["name"] for row in guest.get("/api/files").json()],["guest.txt"])

    def test_encryption_integrity(self):
        from io import BytesIO
        from cryptography.exceptions import InvalidTag
        from backend.crypto import EncryptedWriter, plaintext
        stream=BytesIO()
        token="c"*32
        writer=EncryptedWriter(stream,KEY,token)
        content=b"photo" * 250000
        writer.write(content)
        writer.finish()
        data=stream.getvalue()
        self.assertEqual(b"".join(plaintext(BytesIO(data),KEY,token,len(content))),content)
        tampered=bytearray(data)
        tampered[-1]^=1
        with self.assertRaises(InvalidTag):
            b"".join(plaintext(BytesIO(tampered),KEY,token,len(content)))
        wrong_key=create_app(self.root,AUTH[1],key=b"x"*32)
        with self.client:
            pass
        with self.assertRaisesRegex(RuntimeError,"does not match"):
            with TestClient(wrong_key):
                pass

    def test_editor_retains_prior_version_and_rejects_stale_writes(self):
        with self.client as c:
            original = self.put(c,"notes.txt",b"before").json()["id"]
            self.assertEqual(self.put(c,"notes.txt",b"\xff",edit=original).status_code,400)
            result = self.put(c,"notes.txt",b"after",edit=original)
            self.assertEqual(result.status_code,201,result.text)
            current = result.json()["id"]
            self.assertEqual(c.get("/api/files/"+original,auth=AUTH).content,b"before")
            self.assertEqual(c.get("/api/files/"+current,auth=AUTH).content,b"after")
            self.assertEqual(self.put(c,"notes.txt",b"stale",edit=original).status_code,409)
            rows = c.get("/api/files",auth=AUTH).json()
            self.assertTrue(any(row["name"].startswith("notes.txt.previous-") for row in rows))
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["used"],11)

    def test_preview_auth_types_and_encrypted_range(self):
        app=create_app(self.root,AUTH[1],key=KEY,legacy_basic=True,reserve=0)
        with TestClient(app) as c:
            media=b"\x00\x00\x00\x18ftypmp42"+b"a"*(1024*1024)+b"tail"
            ident=self.put(c,"clip.mp4",media).json()["id"]
            url="/api/files/"+ident+"/preview"
            self.assertEqual(c.get(url).status_code,401)
            opened=c.get(url,auth=AUTH)
            self.assertEqual(opened.headers["content-type"],"video/mp4")
            self.assertEqual(opened.content,media)
            for header,expected in (("bytes=-4",b"tail"),
                                    ("bytes=1048570-1048580",media[1048570:1048581])):
                result=c.get(url,auth=AUTH,headers={"Range":header})
                self.assertEqual(result.status_code,206)
                self.assertEqual(result.content,expected)
            self.assertEqual(c.get(url,auth=AUTH,headers={"Range":"bytes=99999999-"}).status_code,416)
            for name,data in (("fake.png",b"<html>"),("vector.svg",b"<svg/>")):
                invalid=self.put(c,name,data).json()["id"]
                self.assertEqual(c.get("/api/files/"+invalid+"/preview",auth=AUTH).status_code,415)
            pdf=self.put(c,"document.pdf",b"%PDF-1.4\n").json()["id"]
            inline=c.get("/api/files/"+pdf+"/preview",auth=AUTH)
            self.assertEqual(inline.headers["x-frame-options"],"SAMEORIGIN")
            self.assertEqual(inline.headers["content-type"],"application/pdf")

    def test_text_preview_inert_content_and_sensitive_names(self):
        with self.client as c:
            code=b"<script>document.body.setAttribute('executed','yes')</script>"
            ident=self.put(c,"example.html",code).json()["id"]
            url="/api/files/"+ident+"/text"
            self.assertEqual(c.get(url).status_code,401)
            result=c.get(url,auth=AUTH)
            self.assertEqual(result.headers["content-type"],"application/json")
            self.assertEqual(result.json()["text"],code.decode())
            self.assertTrue(result.json()["editable"])
            self.assertEqual(c.get("/api/files/"+ident+"/preview",auth=AUTH).status_code,415)
            for name,content in ((".env",b"TOKEN=synthetic"),("report.txt",b"a\x00b"),("blob",b"\xff\x00")):
                invalid=self.put(c,name,content).json()["id"]
                self.assertEqual(c.get("/api/files/"+invalid+"/text",auth=AUTH).status_code,415)
                self.assertEqual(c.get("/api/files/"+invalid,auth=AUTH).content,content)

    def test_text_preview_pages_and_encoding(self):
        app=create_app(self.root,AUTH[1],key=KEY,legacy_basic=True,reserve=0)
        with TestClient(app) as c:
            text="a"*32767+"éEND\n"
            for name,body,encoding in (
                ("README",text.encode(),"utf-8"),
                ("settings.cfg",b"\xff\xfe"+("x"*17000+"😀\n").encode("utf-16-le"),"utf-16-le"),
            ):
                ident=self.put(c,name,body).json()["id"]
                url="/api/files/"+ident+"/text"
                first=c.get(url,auth=AUTH).json()
                self.assertEqual(first["encoding"],encoding)
                second=c.get(url,auth=AUTH,params={"offset":first["next_offset"]}).json()
                expected=body.decode("utf-16" if encoding=="utf-16-le" else encoding)
                self.assertEqual(first["text"]+second["text"],expected)
                self.assertIsNone(second["next_offset"])
                self.assertEqual(c.get(url,auth=AUTH,params={"offset":-1}).status_code,416)
                if encoding=="utf-16-le":
                    self.assertFalse(first["editable"])
                    self.assertEqual(self.put(c,name,b"replacement",edit=ident).status_code,415)

    def test_synthetic_backup_restoration(self):
        import shutil
        with self.client as c:
            ident=self.put(c,"backup-test.txt",b"synthetic file").json()["id"]
            c.get("/api/files/"+ident,auth=AUTH).raise_for_status()
        with TemporaryDirectory() as directory:
            restored=Path(directory)
            with closing(sqlite3.connect(self.root/"metadata.sqlite3")) as original, closing(
                    sqlite3.connect(restored/"metadata.sqlite3")) as snapshot:
                original.backup(snapshot)
            shutil.copytree(self.root/"objects",restored/"objects")
            self.assertNotEqual((restored/"objects"/ident).read_bytes(),b"synthetic file")
            app=create_app(restored,AUTH[1],key=KEY,legacy_basic=True,reserve=0)
            with TestClient(app) as c:
                self.assertEqual(c.get("/api/files/"+ident).status_code,401)
                self.assertEqual(c.get("/api/files/"+ident,auth=AUTH).content,b"synthetic file")
